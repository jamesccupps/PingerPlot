"""Elevated (administrator, or root), the window takes no log path from
settings.json: that file is writable by anything running as you unelevated,
and a path in it made the elevated app create, append to and rename a file
wherever that program chose (the 2026-11-05 review, M1)."""
import pytest


def _build(tk_root, isolated_settings, monkeypatch, elevated):
    from pingerplot import gui
    isolated_settings.save({
        "resume_on_launch": True, "log_path": r"C:\Windows\System32\evil_x.csv",
        "targets": ["192.0.2.1"],
        "target_options": {"192.0.2.1": {"interval": 2.0, "log_path": r"C:\Windows\x_192.0.2.1.csv"}}})
    starts = []
    monkeypatch.setattr(gui.winplatform, "is_elevated", lambda: elevated)
    monkeypatch.setattr(gui.App, "_start", lambda self, name=None, options=None: starts.append(options))
    monkeypatch.setattr(gui.icmp, "is_available", lambda: True)
    app = gui.App(tk_root)
    for job in tk_root.tk.call("after", "info"):
        tk_root.after_cancel(job)
    app.geo.stop()
    return app, starts


def test_elevated_ignores_saved_log_paths(tk_root, isolated_settings, monkeypatch):
    app, starts = _build(tk_root, isolated_settings, monkeypatch, elevated=True)
    assert app.defaults["log_path"].get() == ""
    assert starts == [{"interval": 2.0}]


def test_unelevated_keeps_them(tk_root, isolated_settings, monkeypatch):
    app, starts = _build(tk_root, isolated_settings, monkeypatch, elevated=False)
    assert app.defaults["log_path"].get().endswith("evil_x.csv")
    assert starts[0]["log_path"].endswith("x_192.0.2.1.csv")


def test_is_elevated_answers(monkeypatch):
    from pingerplot import winplatform
    assert winplatform.is_elevated() in (True, False)


# --- and it doesn't wipe them either (the 2026-12-16 review, D6) -------------
#
# Not using the saved paths left them blank in the elevated window, and its
# first save (a second after anything changed, or on quit) wrote the blanks
# over the file: one session as administrator, and every target had stopped
# logging for good.

@pytest.fixture
def elevated(tk_root, isolated_settings, monkeypatch, tmp_path):
    """An elevated window resuming one target, with a default log path and
    the target's own saved. The paths are in tmp_path: if the rule above ever
    broke, that's where the file would appear."""
    from pingerplot import gui
    from pingerplot.monitor import Monitor
    default, own = str(tmp_path / "probe.csv"), str(tmp_path / "own_192.0.2.1.csv")
    isolated_settings.save({
        "resume_on_launch": True, "log_path": default, "targets": ["192.0.2.1", "192.0.2.2"],
        "target_options": {"192.0.2.1": {"interval": 2.0, "log_path": own},
                           "192.0.2.2": {"interval": 3.0, "log_path": ""}}})
    monkeypatch.setattr(gui.winplatform, "is_elevated", lambda: True)
    monkeypatch.setattr(gui.icmp, "is_available", lambda: True)
    monkeypatch.setattr(Monitor, "_run", lambda self, gen: None)    # configured, not probing
    app = gui.App(tk_root)
    for job in tk_root.tk.call("after", "info"):
        tk_root.after_cancel(job)
    app.geo.stop()
    try:
        yield app, default, own
    finally:
        for name in list(app._monitors):
            app._monitors.pop(name).shutdown()
        if app.recorder is not None:
            app.recorder.close()
        from pingerplot import tkthreads
        tkthreads.drain()


def test_an_elevated_save_writes_back_the_paths_it_didnt_use(elevated, isolated_settings, tmp_path):
    app, default, own = elevated
    assert app._monitors["192.0.2.1"].log_path == "" and app.defaults["log_path"].get() == ""
    app._save_settings()
    saved = isolated_settings.load()
    assert saved["log_path"] == default
    assert saved["target_options"]["192.0.2.1"]["log_path"] == own
    assert saved["target_options"]["192.0.2.1"]["interval"] == 2.0
    assert saved["target_options"]["192.0.2.2"]["log_path"] == ""
    assert not [p for p in tmp_path.rglob("*.csv")], "written back, never opened"


def test_a_path_set_in_the_elevated_session_is_the_one_saved(elevated, isolated_settings, tmp_path):
    app, _default, _own = elevated
    app.defaults["log_path"].set(str(tmp_path / "tonight.csv"))
    mon = app._monitors["192.0.2.1"]
    app._start("192.0.2.1", {**mon.start_options(), "log_path": str(tmp_path / "mine.csv")})
    app._save_settings()
    saved = isolated_settings.load()
    assert saved["log_path"] == str(tmp_path / "tonight.csv")
    assert saved["target_options"]["192.0.2.1"]["log_path"] == str(tmp_path / "mine_192.0.2.1.csv")


def test_a_target_removed_while_elevated_stays_removed(elevated, isolated_settings):
    app, _default, _own = elevated
    app._remove_named("192.0.2.1")
    app._save_settings()
    saved = isolated_settings.load()
    assert saved["targets"] == ["192.0.2.2"] and "192.0.2.1" not in saved["target_options"]
