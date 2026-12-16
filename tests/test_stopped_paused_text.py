"""What the window says about a stopped or paused target (the 2026-12-16
review, D3).

The engine writes its status line once a round, so the last one outlives
Stop and lags Pause and Resume by up to an interval. The line under the
title, the Pause button, the header and the tray tip used to repeat it:
"Monitoring ..." after Stop, "Resume" on a target stopped while paused,
"Stopped" in the header with every target paused.
"""
import time

import pytest

from pingerplot import icmp, monitor
from pingerplot.gui import App
from pingerplot.monitor import Monitor
from test_background import FakeMonitor, FakeTray, _add

MONITORING = "Monitoring example.net [192.0.2.1] via ICMP - 4 hops"
PAUSED = "Paused - example.net [192.0.2.1] (4 hops, history kept)"


def _mon(running, paused=False):
    m = FakeMonitor(running=running)
    m.paused = paused
    return m


# --- the line under the title -------------------------------------------------

@pytest.mark.parametrize("stale", [MONITORING, PAUSED, "Resolving example.net...",
                                   "Tracing route to example.net [192.0.2.1]..."])
def test_a_stopped_target_says_stopped_not_what_it_was_doing(stale):
    assert App._describe(_mon(running=False), stale) == "Stopped"
    assert App._describe(_mon(running=False, paused=True), stale) == "Stopped"


@pytest.mark.parametrize("why", [
    "Cannot resolve 'nope.example.net': Name or service not known",
    "No route to 192.0.2.1 from this computer (Network is unreachable). Check the network connection.",
    "No reply from example.net - target may block ICMP or be down.",
    "Loaded session: example.net [192.0.2.1] - 4 hops",
])
def test_a_target_that_stopped_itself_still_says_why(why):
    assert App._describe(_mon(running=False), why) == why


def test_paused_shows_at_once_and_goes_at_once():
    """Pause and Resume take the engine up to an interval to write down."""
    just_paused = App._describe(_mon(running=True, paused=True), MONITORING)
    assert just_paused.startswith("Paused") and "every 1 s" in just_paused
    just_resumed = App._describe(_mon(running=True), PAUSED)
    assert "Paused" not in just_resumed and just_resumed.startswith("ICMP")


def test_a_target_still_tracing_says_so():
    tracing = "Tracing route to example.net [192.0.2.1]..."
    assert App._describe(_mon(running=True), tracing) == tracing


# --- the real engine ------------------------------------------------------------

@pytest.fixture
def pretend_network(monkeypatch):
    """Three routers and a destination that all answer, with no packets."""
    def ping(ip, ttl, timeout_ms, payload=None, tos=0, source=None):
        if ttl >= 4:
            return icmp.PingResult(icmp.IP_SUCCESS, 20.0, "192.0.2.1", True)
        return icmp.PingResult(icmp.IP_TTL_EXPIRED_TRANSIT, 5.0 * ttl, f"198.51.100.{ttl}", False)
    monkeypatch.setattr(monitor.icmp, "ping", ping)
    monkeypatch.setattr(monitor.socket, "gethostbyname", lambda name: "192.0.2.1")
    monkeypatch.setattr(monitor.tcpudp, "local_ip_for", lambda ip: "192.0.2.10")


def _line(mon):
    return App._describe(mon, mon.snapshot()[1])


def _wait_for(what, seconds=10.0):
    end = time.monotonic() + seconds
    while not what():
        assert time.monotonic() < end, "the monitor never got there"
        time.sleep(0.02)


def test_stop_and_stop_while_paused_with_a_real_monitor(pretend_network):
    mon = Monitor()
    try:
        mon.start("192.0.2.1", interval=0.25, timeout_ms=500, max_hops=8, resolve_names=False,
                  alert_enabled=False, alert_sound=False)
        _wait_for(lambda: mon.status.startswith("Monitoring"))
        assert _line(mon).startswith("ICMP")
        mon.stop()
        assert mon.status.startswith("Monitoring"), "the engine's last line is still there"
        assert _line(mon) == "Stopped"

        mon.start("192.0.2.1", interval=0.25, timeout_ms=500, max_hops=8, resolve_names=False,
                  alert_enabled=False, alert_sound=False)
        _wait_for(lambda: mon.status.startswith("Monitoring"))
        mon.pause()
        assert _line(mon).startswith("Paused")
        _wait_for(lambda: mon.status.startswith("Paused"))
        mon.stop()
        assert _line(mon) == "Stopped"
    finally:
        mon.shutdown()


# --- the detail pane's buttons, the header, the tray ----------------------------

def _show(app, mon, status):
    """Select the target and fill the detail pane's header (the refresh does
    this for a window that's on screen; the test's is withdrawn)."""
    _add(app, "192.0.2.1", mon)
    app._activate("192.0.2.1")
    app._update_detail([], status, "192.0.2.1")


def test_a_target_stopped_while_paused_has_no_resume_button(app):
    _show(app, _mon(running=False, paused=True), PAUSED)
    assert app.pause_btn.cget("text") == "Pause"
    assert "disabled" in app.pause_btn.state()
    assert app.stop_btn.cget("text") == "Start"
    assert app.detail_status.cget("text") == "Stopped"


def test_a_paused_target_offers_resume(app):
    _show(app, _mon(running=True, paused=True), MONITORING)
    assert app.pause_btn.cget("text") == "Resume"
    assert "disabled" not in app.pause_btn.state()
    assert app.detail_status.cget("text").startswith("Paused")


def test_with_every_target_paused_the_header_and_tray_say_paused(app):
    app.tray = tray = FakeTray()
    _add(app, "192.0.2.1", _mon(running=True, paused=True))
    _add(app, "192.0.2.2", _mon(running=True, paused=True))
    app._refresh_once()
    assert app.status_text.cget("text") == "Paused"
    state, tip = tray.states[-1]
    assert state == "idle" and tip.endswith("paused") and "not monitoring" not in tip


def test_one_running_target_among_paused_ones_is_still_monitoring(app):
    app.tray = tray = FakeTray()
    _add(app, "192.0.2.1", _mon(running=True, paused=True))
    _add(app, "192.0.2.2", _mon(running=True))
    app._refresh_once()
    assert app.status_text.cget("text") == "Monitoring 1 target"
    assert "monitoring 1" in tray.states[-1][1]


def test_with_every_target_stopped_the_header_says_stopped(app):
    app.tray = tray = FakeTray()
    _add(app, "192.0.2.1", _mon(running=False, paused=True))
    app._refresh_once()
    assert app.status_text.cget("text") == "Stopped"
    assert tray.states[-1][1].endswith("not monitoring")
