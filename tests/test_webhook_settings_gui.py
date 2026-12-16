"""Settings -> Logging and webhooks: the Format choice, Send test, and the
reminder, on the Settings page and in a target's own settings."""
import time
from tkinter import ttk

from pingerplot import gui_settings, monitor as monmod

HOOK = "https://hooks.example.com/services/T000/B000/XXSECRETXX"


def _widgets(top, cls):
    out, todo = [], [top]
    while todo:
        w = todo.pop()
        todo.extend(w.winfo_children())
        if isinstance(w, cls):
            out.append(w)
    return out


def _texts(top):
    return [str(w.cget("text")) for w in _widgets(top, ttk.Label)]


def _send_test(app, page):
    (button,) = [b for b in _widgets(page, ttk.Button) if str(b.cget("text")) == "Send test"]
    button.invoke()
    end = time.monotonic() + 5
    while time.monotonic() < end:
        app.root.update()
        said = [t for t in _texts(page) if t.startswith(("Delivered", "Not delivered"))]
        if said:
            return said[0]
        time.sleep(0.02)
    raise AssertionError("the page never said how the test went")


class _Resp:
    status = 204

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_send_test_posts_in_the_chosen_format_and_says_where(app, monkeypatch):
    sent = []
    monkeypatch.setattr(monmod.urllib.request, "urlopen",
                        lambda req, timeout=None: sent.append(req) or _Resp())
    app.nav.select("settings", notify=True)
    page = app.settings_page
    app.defaults["webhook_url"].set(HOOK)
    (box,) = [c for c in _widgets(page, ttk.Combobox) if "Slack" in c.cget("values")]
    box.set("Slack")
    box.event_generate("<<ComboboxSelected>>")
    assert app.defaults["webhook_format"].get() == "slack"
    assert _send_test(app, page) == "Delivered to hooks.example.com."
    (req,) = sent
    assert b"*PingerPlot test message*" in req.data
    assert not any("XXSECRETXX" in t for t in _texts(page))


def test_a_failed_test_is_said_on_the_page_without_the_secret(app, monkeypatch):
    def refused(req, timeout=None):
        raise OSError(f"refused by {req.full_url}")
    monkeypatch.setattr(monmod.urllib.request, "urlopen", refused)
    app.nav.select("settings", notify=True)
    app.defaults["webhook_url"].set(HOOK)
    said = _send_test(app, app.settings_page)
    assert said.startswith("Not delivered to hooks.example.com: refused by")
    assert "XXSECRETXX" not in said


def test_the_box_follows_a_loaded_format_and_the_options_carry_both(app):
    app.nav.select("settings", notify=True)
    (box,) = [c for c in _widgets(app.settings_page, ttk.Combobox) if "Slack" in c.cget("values")]
    assert box.get() == "Generic JSON"
    app.defaults.load_options({"webhook_format": "teams", "webhook_remind_min": 15})
    assert box.get() == "Microsoft Teams"
    opts = app.defaults.to_options()
    assert opts["webhook_format"] == "teams" and opts["webhook_remind_min"] == 15
    saved = {}
    app.defaults.save_settings(saved)
    assert saved["webhook_format"] == "teams" and saved["webhook_remind_min"] == "15"


def test_a_format_a_settings_file_made_up_is_sent_as_generic_json(app):
    app.defaults.load_settings({"webhook_format": "telex"})
    assert app.defaults.to_options()["webhook_format"] == "json"


def test_a_targets_own_settings_show_its_format(app, monkeypatch):
    monkeypatch.setattr(monmod.Monitor, "_run", lambda self, gen: None)
    opts = app.defaults.to_options()
    opts.update(webhook_url=HOOK, webhook_format="discord", webhook_remind_min=30)
    app._start("192.0.2.1", opts)
    dialog = gui_settings.EditTargetDialog(app, "192.0.2.1")
    try:
        assert dialog.ov["webhook_format"].get() == "discord"
        (box,) = [c for c in _widgets(dialog, ttk.Combobox) if "Slack" in c.cget("values")]
        assert box.get() == "Discord"
        assert dialog.ov.to_options()["webhook_remind_min"] == 30
    finally:
        dialog.destroy()
