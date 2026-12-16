"""An unattended run must leave a reason behind, and must not die of its own output.

Run by Task Scheduler there is no console. A typo in the config, or a wrong
path to it, ended the run with exit code 1 and nothing written anywhere: the
error log was only set up after the config had been read. Targets skipped for
a bad option were said to stderr alone, and the log then claimed every target
had started. And one print that failed (output redirected to a full disk, a
pipe whose reader had gone) raised out of the run loop and ended the monitors.
"""
import json
import sys
from types import SimpleNamespace

from pingerplot import errorlog, headless, settings


def _error_log():
    path = settings.config_dir() / errorlog.NAMES["headless"]
    return path.read_text(encoding="utf-8") if path.exists() else ""


def test_a_config_that_cannot_be_read_is_in_the_error_log(tmp_path):
    cfg = tmp_path / "monitor.json"
    cfg.write_text('{"targets": [ {"target": "192.0.2.1"}, ]}', encoding="utf-8")   # trailing comma
    assert headless.main([str(cfg)]) == 1
    assert f"Cannot read config {cfg}" in _error_log()


def test_a_missing_config_is_in_the_error_log(tmp_path):
    missing = tmp_path / "nope.json"
    assert headless.main([str(missing)]) == 1
    assert f"Cannot read config {missing}" in _error_log()


def test_skipped_targets_are_logged_and_not_counted_as_started(tmp_path, monkeypatch):
    cfg = tmp_path / "monitor.json"
    cfg.write_text(json.dumps({"recording": {"enabled": False}, "targets": [
        {"target": "127.0.0.1", "final_hop_only": True},
        {"target": "192.0.2.1", "interval": "often"},
        {"target": "192.0.2.2", "max_hops": []},
    ]}), encoding="utf-8")
    monkeypatch.setattr(headless, "should_stop", lambda: True)      # start, then stop at once
    assert headless.main([str(cfg)]) == 0
    log = _error_log()
    assert log.count("Skipping target") == 2 and "192.0.2.1" in log and "192.0.2.2" in log
    assert "headless started with 1 target(s); 2 skipped" in log


class _Broken:
    """A stdout whose disk is full."""
    encoding = "utf-8"

    def write(self, text):
        raise OSError(28, "No space left on device")

    def flush(self):
        raise OSError(28, "No space left on device")


def _fake_target(stops):
    mon = SimpleNamespace(summary=lambda: (3, 0.0, 12.0, 1.0, True), running=True, route_len=3,
                          status="Monitoring", events_after=lambda seq: ([], seq), recorder=None,
                          request_stop=lambda: stops.append("request"),
                          shutdown=lambda: stops.append("shutdown"))
    return SimpleNamespace(monitor=mon, name="192.0.2.9", restarts=0, last_event=-1,
                           retry_at=0.0, retry_delay=30.0, kwargs={})


def test_output_that_cannot_be_written_does_not_end_the_run(tmp_path, monkeypatch):
    cfg = tmp_path / "monitor.json"
    cfg.write_text(json.dumps({"status_interval": 0.01, "recording": {"enabled": False},
                               "targets": [{"target": "192.0.2.9"}]}), encoding="utf-8")
    stops = []
    monkeypatch.setattr(headless, "_build_monitors", lambda *a: [_fake_target(stops)])
    monkeypatch.setattr(headless, "_warn_if_icmp_unusable", lambda targets: False)
    passes = iter([False] * 5)
    monkeypatch.setattr(headless, "should_stop", lambda: next(passes, True))
    monkeypatch.setattr(sys, "stdout", _Broken())
    assert headless.main([str(cfg)]) == 0, "five passes of the loop, each printing a status line"
    assert stops == ["request", "shutdown"], "and the monitors were shut down at the end"
