"""A probe log named without a folder goes to one known place (the 2026-12-16
review, D5).

"probe.csv" in the log box was opened as typed, so it landed wherever the
program was started from: the install folder from the Start menu (139 KB of
CSV was found there), another folder when Windows started it at sign-in. The
window now resolves it against PingerPlot in Documents before the monitor
starts, and shows the whole path beside the setting.
"""
import os
import sys
from pathlib import Path
from tkinter import ttk

import pytest

from pingerplot import gui_settings, settings
from pingerplot.monitor import Monitor


@pytest.fixture
def no_probing(monkeypatch):
    # start() still records the whole configuration; only the worker is idle.
    monkeypatch.setattr(Monitor, "_run", lambda self, gen: None)


@pytest.fixture(autouse=True)
def _a_throwaway_working_folder(tmp_path, monkeypatch):
    """Where a name without a folder used to land. Not the checkout, should
    one ever land there again."""
    start = tmp_path / "started here"
    start.mkdir()
    monkeypatch.chdir(start)


@pytest.fixture
def logs(tmp_path):
    """The folder conftest's throwaway Documents gives."""
    return tmp_path / "Documents" / "PingerPlot"


def _add(app, target, log):
    app.logpath_var.set(log)
    app.target_var.set(target)
    app._start()
    return app._monitors[target]


# --- starting a target ----------------------------------------------------------

def test_a_name_without_a_folder_goes_to_documents_not_the_working_folder(
        app, logs, tmp_path, no_probing):
    elsewhere = tmp_path / "started here"
    mon = _add(app, "192.0.2.1", "probe.csv")
    assert Path(mon.log_path) == logs / "probe_192.0.2.1.csv"
    assert logs.is_dir(), "the folder is made on first use"
    mon.stop()
    assert list(elsewhere.iterdir()) == [], "nothing lands where the program was started"
    assert (logs / "probe_192.0.2.1.csv").exists()


def test_a_folder_in_the_name_is_kept_under_documents(app, logs, no_probing):
    mon = _add(app, "192.0.2.1", os.path.join("office", "probe.csv"))
    assert Path(mon.log_path) == logs / "office" / "probe_192.0.2.1.csv"
    assert (logs / "office").is_dir()


def test_a_full_path_is_used_as_typed(app, logs, tmp_path, no_probing):
    mon = _add(app, "192.0.2.1", str(tmp_path / "mine" / "probe.csv"))
    assert Path(mon.log_path) == tmp_path / "mine" / "probe_192.0.2.1.csv"
    assert not logs.exists(), "our folder is only made when it's used"
    assert not (tmp_path / "mine").exists(), "and the user's own folder is theirs to make"


def test_no_log_means_no_folder(app, logs, no_probing):
    mon = _add(app, "192.0.2.1", "")
    assert mon.log_path == "" and not logs.exists()


def test_a_relative_path_saved_by_an_older_version_is_resolved_on_resume(
        app, isolated_settings, logs, monkeypatch, no_probing):
    isolated_settings.save({"resume_on_launch": True, "targets": ["192.0.2.1"],
                            "target_options": {"192.0.2.1": {"log_path": "probe_192.0.2.1.csv"}}})
    app._settings = isolated_settings.load()
    app._restore_targets()
    assert Path(app._monitors["192.0.2.1"].log_path) == logs / "probe_192.0.2.1.csv"


def test_the_saved_path_is_the_full_one(app, isolated_settings, logs, no_probing):
    """So the next launch opens the same file, wherever it starts from."""
    _add(app, "192.0.2.1", "probe.csv")
    app._save_settings()
    saved = isolated_settings.load()
    assert Path(saved["target_options"]["192.0.2.1"]["log_path"]) == logs / "probe_192.0.2.1.csv"
    assert saved["log_path"] == "probe.csv", "the default stays as it was typed"


# --- where the setting is shown ------------------------------------------------------

def _texts(top):
    out, todo = [], [top]
    while todo:
        w = todo.pop()
        todo.extend(w.winfo_children())
        if isinstance(w, ttk.Label):
            out.append(str(w.cget("text")))
    return out


def test_the_settings_page_shows_the_whole_path(app, logs):
    app.nav.select("settings", notify=True)
    page = app.settings_page
    assert f"A name without a folder goes in {logs}." in _texts(page)
    app.logpath_var.set("probe.csv")
    assert f"Each target's file: {logs / 'probe_<target>.csv'}" in _texts(page)
    app.logpath_var.set(r"D:\logs\office.csv" if sys.platform == "win32" else "/var/log/office.csv")
    shown = [t for t in _texts(page) if t.startswith("Each target's file:")]
    assert len(shown) == 1 and str(logs) not in shown[0] and "office_<target>.csv" in shown[0]


def test_edit_settings_shows_this_targets_file(app, logs, no_probing):
    _add(app, "192.0.2.1", "probe.csv")
    dialog = gui_settings.EditTargetDialog(app, "192.0.2.1")
    try:
        assert Path(dialog.ov["log_path"].get()) == logs / "probe.csv", "the box holds the full path"
        assert f"This target's file: {logs / 'probe_192.0.2.1.csv'}" in _texts(dialog)
        dialog.ov["log_path"].set("other.csv")
        assert f"This target's file: {logs / 'other_192.0.2.1.csv'}" in _texts(dialog)
    finally:
        dialog.destroy()


# --- the folder itself -----------------------------------------------------------------

def test_a_portable_copy_keeps_its_logs_beside_the_program(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "portable_dir", lambda: tmp_path / "stick")
    assert settings.log_dir() == tmp_path / "stick" / "logs"


def test_a_data_dir_run_keeps_its_logs_there(tmp_path, monkeypatch):
    monkeypatch.setenv("PINGERPLOT_DATA_DIR", str(tmp_path / "scratch"))
    assert settings.log_dir() == tmp_path / "scratch" / "logs"


def test_linux_documents_comes_from_user_dirs(tmp_path):
    home, conf = tmp_path / "home", tmp_path / "config"
    conf.mkdir()
    assert settings._xdg_documents_dir(conf, home) is None, "no user-dirs.dirs: the caller's default"
    (conf / "user-dirs.dirs").write_text(
        '# written by xdg-user-dirs-update\nXDG_DESKTOP_DIR="$HOME/Bureau"\n'
        'XDG_DOCUMENTS_DIR="$HOME/Dokumente"\n', encoding="utf-8")
    assert settings._xdg_documents_dir(conf, home) == home / "Dokumente"
    (conf / "user-dirs.dirs").write_text('XDG_DOCUMENTS_DIR="/srv/docs"\n', encoding="utf-8")
    assert settings._xdg_documents_dir(conf, home) == Path("/srv/docs")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' known folder")
def test_windows_documents_is_a_real_folder():
    found = settings._windows_documents_dir()         # read only: nothing is made in it
    assert found is not None and found.is_dir()
