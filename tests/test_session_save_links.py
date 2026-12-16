"""A saved session is never written through a link planted as its .tmp
file: a copy run as administrator (full TCP/UDP traces need it) followed
the link, then renamed it into place as the session file."""
import json
import os

import pytest

from pingerplot import gui, settings


def test_a_session_is_saved_whole(tmp_path):
    path = tmp_path / "s.json"
    gui.write_session(str(path), {"hops": [1, 2]})
    assert json.loads(path.read_text(encoding="utf-8")) == {"hops": [1, 2]}
    assert not (tmp_path / "s.json.tmp").exists()


def test_a_session_is_never_written_through_a_planted_link(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "_links_reported", set(), raising=False)
    victim = tmp_path / "victim.txt"
    victim.write_text("not PingerPlot's to overwrite\n", encoding="utf-8")
    tmp = tmp_path / "s.json.tmp"
    try:
        os.symlink(victim, tmp)
    except (OSError, NotImplementedError) as exc:       # Windows without Developer Mode
        pytest.skip(f"can't make a file symlink here: {exc}")
    with pytest.raises(settings.LinkRefused):
        gui.write_session(str(tmp_path / "s.json"), {"hops": [1]})
    assert victim.read_text(encoding="utf-8") == "not PingerPlot's to overwrite\n"
    assert os.path.islink(tmp), "left where it is, for whoever looks into it"
    assert not (tmp_path / "s.json").exists()
