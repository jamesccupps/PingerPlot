"""The Recording section of the Settings page: shown, saved, and applied to
running targets without a restart."""
import json
import time

from pingerplot import gui_recording, history, monitor as monitor_mod
from pingerplot.history import Reader
from pingerplot.monitor import Monitor


def _texts(widget):
    out = []
    try:
        out.append(str(widget.cget("text")))
    except Exception:
        pass
    for child in widget.winfo_children():
        out.extend(_texts(child))
    return out


def _settings_file(tmp_path):
    for p in tmp_path.rglob("settings.json"):
        return json.loads(p.read_text(encoding="utf-8"))
    return {}


def test_recording_is_on_out_of_the_box(app):
    assert app.recorder is not None
    assert app.recording.options() == history.DEFAULTS


def test_the_settings_page_has_a_recording_section(app):
    app._show_page("settings")
    texts = _texts(app.settings_page)
    for wanted in ("Recording", "Record history", "Keep every probe for (days)",
                   "Size limit (MB)", "What to record", "Open folder", "Clear history…"):
        assert wanted in texts, wanted
    # The advanced switches are there but folded away until asked for.
    assert "Every probe" in texts


def test_the_options_are_saved(app, tmp_path):
    app.recording["probe_days"].set("30")
    app.recording["probes"].set(False)
    app._save_settings()
    saved = _settings_file(tmp_path)["recording"]
    assert saved["probe_days"] == 30 and saved["probes"] is False


def test_nonsense_in_a_number_box_falls_back_to_the_default(app):
    app.recording["max_mb"].set("lots")
    app.recording["event_days"].set("0")
    opts = app.recording.options()
    assert opts["max_mb"] == history.DEFAULTS["max_mb"]
    assert opts["event_days"] == 1


def test_turning_recording_off_and_on_applies_to_a_running_target(app, monkeypatch):
    monkeypatch.setattr(monitor_mod.socket, "gethostbyname", lambda _n: "203.0.113.9")
    mon = Monitor(recorder=app.recorder)
    mon.running = True
    mon.target_input = "example.com"
    mon.target_ip = "203.0.113.9"
    mon._generation = 1
    mon._begin_recording(1)
    app._monitors["example.com"] = mon

    old = app.recorder
    app.recording["enabled"].set(False)
    app._apply_recording()
    assert app.recorder is None and mon.recorder is None and mon._rec_runs == {}
    # The old recorder closes on a thread of its own (the window never waits
    # on the disk); its last writes, the first run's end among them, land
    # when that finishes. CI's Linux runner once read the history first.
    old._thread.join(10)

    app.recording["enabled"].set(True)
    app._apply_recording()
    assert app.recorder is not None and mon.recorder is app.recorder
    assert mon._rec_runs.get(1) is not None, "the running target records again at once"
    app.recorder.flush()
    runs = Reader(history.default_dir()).runs("example.com")
    assert len(runs) == 2 and runs[0]["ended"] is not None


def test_changed_retention_reaches_the_recorder(app):
    rec = app.recorder
    app.recording["summary_days"].set("90")
    app._apply_recording()
    assert app.recorder is rec and rec.options["summary_days"] == 90


def test_clear_history_asks_first(app, monkeypatch):
    rec = app.recorder
    rec.event(None, time.time(), "info", "something recorded")
    rec.flush()
    answers = iter([False, True])
    monkeypatch.setattr(gui_recording.messagebox, "askyesno", lambda *a, **k: next(answers))
    app.clear_history()                      # "No"
    rec.flush()
    assert Reader(history.default_dir()).events()
    app.clear_history()                      # "Yes"
    rec.flush()
    assert Reader(history.default_dir()).events() == []


def test_windows_ending_the_session_saves_what_was_measured(app, tmp_path):
    """A restart with the app in the tray stops the process without the
    quit path ever running: the minute in progress went with it."""
    now = time.time()
    rec = app.recorder
    run = rec.begin_run("example.com", "icmp", None, {})
    rec.probe(run, now, 1, 1, "198.51.100.1", 5.0, 0)
    rec.flush()
    assert Reader(history.default_dir()).minutes("example.com", now - 60, now + 60) == []
    app.root.tk.eval(app.root.protocol("WM_SAVE_YOURSELF"))     # what Tk runs when it happens
    (row,) = Reader(history.default_dir()).minutes("example.com", now - 60, now + 60)
    assert row["sent"] == 1
    assert "targets" in _settings_file(tmp_path), "and the settings, as before"
    rec.end_run(run)


# --- how far back the history really goes (2026-12 review, B3) -----------------

DAY = 86400.0


def _extent(probes=None, minutes=None, capped=(), hours=None):
    out = {k: {"oldest": None, "capped": None} for k in ("probes", "minutes", "hours", "events")}
    now = 1_800_000_000.0
    if probes is not None:
        out["probes"]["oldest"] = now - probes * DAY
    if minutes is not None:
        out["minutes"]["oldest"] = now - minutes * DAY
    if hours is not None:
        out["hours"]["oldest"] = now - hours * DAY
    for k in capped:
        out[k]["capped"] = now - 3600
    return out, now


def test_settings_say_how_far_back_and_that_the_size_limit_decides():
    ext, now = _extent(probes=2.4, minutes=25, capped=("probes",))
    text = gui_recording.describe_storage(1024 ** 3, ext, history.DEFAULTS, now)
    assert text.startswith("Using 1.0 GB. Goes back: probes 2.4 days, minute summaries 25 days.")
    assert "The size limit is deleting probes sooner than the days set above" in text


def test_settings_say_how_far_back_the_hourly_summaries_go():
    ext, now = _extent(probes=2.4, minutes=25, hours=400, capped=("probes", "minutes"))
    text = gui_recording.describe_storage(1024 ** 3, ext, history.DEFAULTS, now)
    assert "minute summaries 25 days, hourly summaries 400 days." in text
    assert "deleting probes and minute summaries sooner" in text
    ext, now = _extent(probes=2.4, hours=40, capped=("hours",))
    text = gui_recording.describe_storage(1, ext, history.DEFAULTS, now)
    assert "deleting hourly summaries sooner" in text
    del ext["hours"]                    # read from a file 1.8 made, that this version hasn't opened
    assert "hourly" not in gui_recording.describe_storage(1, ext, history.DEFAULTS, now)


def test_a_young_history_isnt_blamed_on_the_size_limit():
    ext, now = _extent(probes=2.4, minutes=2.4)
    text = gui_recording.describe_storage(50 * 1024 ** 2, ext, history.DEFAULTS, now)
    assert "size limit" not in text and "probes 2.4 days" in text
    ext, now = _extent(probes=7, minutes=25, capped=("probes",))     # limit raised since: days decide again
    assert "size limit" not in gui_recording.describe_storage(1, ext, history.DEFAULTS, now)
    assert gui_recording.describe_storage(0, None, history.DEFAULTS, now) == "Nothing recorded yet"


def test_the_recording_card_shows_how_far_back(app, monkeypatch):
    rec = app.recorder
    now = time.time()
    run = rec.begin_run("example.com", "icmp", None, {})
    rec.probe(run, now - 3 * 3600, 1, 1, "198.51.100.1", 5.0, 0)
    rec.end_run(run)
    rec.flush()
    monkeypatch.setattr(gui_recording.ttk.Label, "winfo_viewable", lambda self: True, raising=False)
    app._show_page("settings")
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and not any("Goes back: probes 3 hours" in t
                                                  for t in _texts(app.settings_page)):
        while not app._ui_jobs.empty():
            app._ui_jobs.get()()
        time.sleep(0.02)
    assert any("Goes back: probes 3 hours" in t for t in _texts(app.settings_page))
