"""Start all, a Stop all that can be undone, and a Remove that asks (the
2026-12-16 review, D8).

Stop all and Remove acted at once and there was no Start all: one slip on
Stop all with 25 targets was 25 Starts by hand, and one on Remove dropped a
target's own settings.
"""
import pytest

from pingerplot import gui
from pingerplot.monitor import Monitor
from gui_harness import write_session


@pytest.fixture
def four(app, monkeypatch):
    """a and b running (b paused), c stopped by hand, d stopped by itself;
    'a' selected. Configured, not probing."""
    monkeypatch.setattr(Monitor, "_run", lambda self, gen: None)
    for name in ("a.example.net", "b.example.net", "c.example.net", "d.example.net"):
        app._start(name, app._default_options())
    mons = app._monitors
    mons["b.example.net"].pause()
    mons["c.example.net"].stop()
    mons["d.example.net"].running = False
    mons["d.example.net"].status = "Cannot resolve 'd.example.net': no such host"
    app._activate("a.example.net")
    return app


def _running(app):
    return sorted(n.split(".")[0] for n, m in app._monitors.items() if m.running)


def test_start_all_puts_back_exactly_what_stop_all_stopped(four):
    app = four
    app._stop_all()
    assert _running(app) == []
    app._start_all()
    assert _running(app) == ["a", "b"], "c and d were stopped before Stop all, and stay stopped"
    assert app._monitors["b.example.net"].paused, "the paused one comes back paused"
    assert not app._monitors["a.example.net"].paused
    assert app._active == "a.example.net", "the selection stays where it was"


def test_with_nothing_to_put_back_start_all_starts_every_stopped_target(four):
    app = four
    app._start_all()
    assert _running(app) == ["a", "b", "c", "d"]
    assert app._monitors["b.example.net"].paused, "a target that was running is left alone"


def test_a_second_stop_all_doesnt_forget_what_the_first_stopped(four):
    app = four
    app._stop_all()
    app._stop_all()
    app._start_all()
    assert _running(app) == ["a", "b"]


def test_a_target_removed_in_between_is_skipped(four):
    app = four
    app._stop_all()
    app._remove_named("a.example.net")
    app._start_all()
    assert _running(app) == ["b"]


def test_start_all_keeps_each_targets_own_settings(four):
    app = four
    opts = dict(app._monitors["a.example.net"].start_options(), interval=7.0)
    app._start("a.example.net", opts)
    app._stop_all()
    app._start_all()
    assert app._monitors["a.example.net"].interval == 7.0


# --- the buttons ------------------------------------------------------------------

def _shown(app):
    app._update_cards()
    return bool(app.start_all_btn.winfo_manager()), bool(app.stop_all_btn.winfo_manager())


def test_each_button_shows_only_while_it_has_something_to_do(app, monkeypatch):
    monkeypatch.setattr(Monitor, "_run", lambda self, gen: None)
    assert _shown(app) == (False, False), "no targets: neither"
    app._start("a.example.net", app._default_options())
    app._start("b.example.net", app._default_options())
    assert _shown(app) == (False, True), "all running: Stop all"
    app._monitors["a.example.net"].stop()
    assert _shown(app) == (True, True), "some of each: both"
    app._stop_all()
    assert _shown(app) == (True, False), "all stopped: Start all"


def test_a_saved_session_alone_shows_neither(app, load_session, tmp_path):
    load_session(write_session(tmp_path / "s.json"))
    assert _shown(app) == (False, False)


def test_start_all_never_appears_where_stop_all_was(app, monkeypatch):
    """A double-click on Stop all would otherwise stop everything and start
    it again."""
    monkeypatch.setattr(Monitor, "_run", lambda self, gen: None)
    app._start("a.example.net", app._default_options())
    app.root.deiconify()
    try:
        assert _shown(app) == (False, True)
        app.root.update()
        stop_at = app.stop_all_btn.winfo_rootx()
        app._stop_all()
        assert _shown(app) == (True, False)
        app.root.update()
        start = app.start_all_btn
        assert start.winfo_rootx() + start.winfo_width() <= stop_at
    finally:
        app.root.withdraw()


# --- the tray menu ---------------------------------------------------------------------

def test_the_tray_menu_has_start_all_and_only_posts_it(four):
    app = four
    items = {i.text: i for i in app._tray_menu() if i.text}
    assert items["Start all"].enabled and items["Stop all"].enabled
    app._stop_all()
    items = {i.text: i for i in app._tray_menu() if i.text}
    assert items["Start all"].enabled and not items["Stop all"].enabled
    items["Start all"].action()
    assert _running(app) == [], "the tray thread touched the app directly"
    while not app._ui_jobs.empty():
        app._ui_jobs.get_nowait()()
    assert _running(app) == ["a", "b"]
    items = {i.text: i for i in app._tray_menu() if i.text}
    assert items["Start all"].enabled, "c and d are still stopped"
    app._start_all()
    items = {i.text: i for i in app._tray_menu() if i.text}
    assert not items["Start all"].enabled and items["Stop all"].enabled


# --- Remove asks ---------------------------------------------------------------------------

@pytest.fixture
def asked(monkeypatch):
    """Answers for the Remove question, and what it asked."""
    log = {"answer": True, "questions": []}

    def ask(title, message, **kw):
        log["questions"].append((title, message))
        return log["answer"]
    monkeypatch.setattr(gui.messagebox, "askyesno", ask)
    return log


def _menu_command(app, name, label, monkeypatch):
    """The command behind ``label`` in the card's menu, posted nowhere."""
    menus = []
    monkeypatch.setattr(app, "_popup", lambda menu, x, y: menus.append(menu))
    app._target_menu(name, 0, 0)
    menu = menus[-1]
    labels = [menu.entrycget(i, "label") if menu.type(i) == "command" else None
              for i in range(menu.index("end") + 1)]
    return lambda: menu.invoke(labels.index(label))


def test_remove_asks_and_no_keeps_the_target(four, asked, monkeypatch):
    app = four
    asked["answer"] = False
    _menu_command(app, "a.example.net", "Remove…", monkeypatch)()
    assert "a.example.net" in app._monitors and app._monitors["a.example.net"].running
    title, message = asked["questions"][0]
    assert title == "Remove target" and "a.example.net" in message and "settings" in message


def test_remove_after_yes_removes(four, asked, monkeypatch):
    app = four
    _menu_command(app, "a.example.net", "Remove…", monkeypatch)()
    assert "a.example.net" not in app._monitors and len(asked["questions"]) == 1


def test_closing_a_saved_session_doesnt_ask(app, load_session, tmp_path, asked, monkeypatch):
    load_session(write_session(tmp_path / "s.json", target="example.net"))
    _menu_command(app, "example.net (loaded)", "Close", monkeypatch)()
    assert app._monitors == {} and asked["questions"] == []
