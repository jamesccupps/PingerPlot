"""settings.json and lookups.json are written to a temp file and renamed into
place. Run as administrator, PingerPlot must not write that temp file through
a link: any program running as you can plant one in the settings folder, and
the write then lands wherever it points (the 2026-12 review; the history and
the error log already refused)."""
import json
import os

import pytest

from pingerplot import errorlog, geoip, history, settings
from pingerplot.geoip import GeoInfo, GeoResolver

VICTIM = "something an elevated PingerPlot must not be able to overwrite\n"


@pytest.fixture
def folder(tmp_path, monkeypatch):
    d = tmp_path / "PingerPlot"
    d.mkdir()
    monkeypatch.setattr(settings, "config_dir", lambda: d)
    monkeypatch.setattr(settings, "_links_reported", set(), raising=False)    # each test reports afresh
    return d


def _plant(link, tmp_path):
    """A file symlink at ``link`` to a file outside the settings folder."""
    victim = tmp_path / "victim.txt"
    victim.write_text(VICTIM, encoding="utf-8")
    try:
        os.symlink(victim, link)
    except (OSError, NotImplementedError) as exc:       # Windows without Developer Mode
        pytest.skip(f"can't make a file symlink here: {exc}")
    return victim


def _resolver(folder):
    r = GeoResolver(folder / geoip.CACHE_NAME)
    r.cache["203.0.113.1"] = GeoInfo(1.0, 2.0, "Somewhere", "", "US", "Example ISP", 64500, "")
    r._looked_up["203.0.113.1"] = 1_700_000_000.0
    return r


def test_settings_are_not_written_through_a_planted_link(folder, tmp_path):
    """The write went into the link's target, and the rename then left
    settings.json itself a link to it."""
    assert settings.save({"theme": "dark"})
    link = folder / "settings.json.tmp"
    victim = _plant(link, tmp_path)
    assert settings.save({"theme": "light", "targets": ["192.0.2.1"]}) is False
    assert victim.read_text(encoding="utf-8") == VICTIM
    assert not os.path.islink(folder / "settings.json") and settings.load() == {"theme": "dark"}
    assert os.path.islink(link), "left where it is, for whoever looks into it"
    link.unlink()
    assert settings.save({"theme": "light"}) and settings.load() == {"theme": "light"}


def test_lookups_are_not_written_through_a_planted_link(folder, tmp_path):
    victim = _plant(folder / (geoip.CACHE_NAME + ".tmp"), tmp_path)
    r = _resolver(folder)
    assert r.save() is False
    assert victim.read_text(encoding="utf-8") == VICTIM
    assert not (folder / geoip.CACHE_NAME).exists()
    (folder / (geoip.CACHE_NAME + ".tmp")).unlink()
    assert r.save() and "203.0.113.1" in json.loads(
        (folder / geoip.CACHE_NAME).read_text(encoding="utf-8"))["hosts"]


def test_a_junction_or_any_other_link_is_refused_the_same(folder, monkeypatch):
    """Where the test can't make a real link: whatever history._is_link calls
    one (on Windows any reparse point) is refused, and reported once."""
    log = errorlog.install("gui", folder / "logs")
    (folder / "settings.json.tmp").write_text("the link's target", encoding="utf-8")
    (folder / (geoip.CACHE_NAME + ".tmp")).write_text("the link's target", encoding="utf-8")
    monkeypatch.setattr(history, "_is_link", lambda p: p.name.endswith(".tmp"))
    assert settings.save({"theme": "dark"}) is False and settings.save({"theme": "dark"}) is False
    assert _resolver(folder).save() is False
    assert (folder / "settings.json.tmp").read_text(encoding="utf-8") == "the link's target"
    assert (folder / (geoip.CACHE_NAME + ".tmp")).read_text(encoding="utf-8") == "the link's target"
    assert not (folder / "settings.json").exists() and not (folder / geoip.CACHE_NAME).exists()
    errorlog.uninstall()
    text = log.read_text(encoding="utf-8")
    assert text.count("settings.json.tmp is a link or junction, and PingerPlot won't write through one") == 1
    assert "WARNING pingerplot.settings:" in text and "lookups.json.tmp is a link or junction" in text


def test_a_link_planted_after_the_check_is_not_followed_either(folder, tmp_path, monkeypatch):
    """The check and the open are two steps. The temp file is created
    exclusively after anything at its name is removed, so a link that slips
    in between is replaced or refused, never written through."""
    victim = _plant(folder / "settings.json.tmp", tmp_path)
    monkeypatch.setattr(history, "_is_link", lambda p: False)       # as if it appeared just after
    assert settings.save({"theme": "dark"}) is True
    assert victim.read_text(encoding="utf-8") == VICTIM
    assert not os.path.islink(folder / "settings.json") and settings.load() == {"theme": "dark"}


def test_a_temp_file_left_by_an_interrupted_save_is_replaced(folder):
    (folder / "settings.json.tmp").write_text("{ half a file", encoding="utf-8")
    assert settings.save({"theme": "dark"}) and settings.load() == {"theme": "dark"}
    assert not (folder / "settings.json.tmp").exists()
