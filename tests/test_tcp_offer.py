"""An offer to check a host that ignores pings with TCP to port 443 (the
2026-12-16 review, F3).

A target whose destination never answers pings shows a gray ring and "No
reply from the destination", and its numbers are the last router's. In the
owner's history 9 of 34 targets were like that. TCP to port 443, destination
only (no administrator rights), checks most of them; the window now offers it.
"""
import pytest

from pingerplot import gui, icmp
from pingerplot.monitor import Monitor
from gui_harness import write_session

NAME = "quiet.example.net"


@pytest.fixture
def no_probing(monkeypatch):
    # start() still records the whole configuration; only the worker is idle.
    monkeypatch.setattr(Monitor, "_run", lambda self, gen: None)


def _target(app, name=NAME, reached=False, hops=3, rounds=gui.App.TCP_OFFER_AFTER):
    """A running ICMP target: routers answering at every hop, and its own
    address never (or, ``reached``, at the last one). Configured, not probing."""
    m = Monitor()
    m.target_input, m.target_ip = name, "203.0.113.9"
    m.running = True
    m.reached_target = reached
    with m._lock:
        for ttl in range(1, hops + 1):
            last = reached and ttl == hops
            for _ in range(rounds):
                m._ensure_hop(ttl).record(
                    4.0 * ttl, "203.0.113.9" if last else f"198.51.100.{ttl}",
                    icmp.IP_SUCCESS if last else icmp.IP_TTL_EXPIRED_TRANSIT)
        m.route_len = hops
    app._monitors[name] = m
    app._activate(name)
    return m


def _offered(app):
    """What the refresh does for a window that's on screen (the test's is
    withdrawn, and the refresh stops early for a window in the tray)."""
    app._update_tcp_offer(app.monitor.snapshot()[0])
    return app._tcp_offer_shown and app.tcp_offer.winfo_manager() == "pack"


def test_a_host_that_doesnt_answer_pings_is_offered_tcp_443(app):
    _target(app)
    assert _offered(app)
    assert app.tcp_offer_label.cget("text") == (
        "This host doesn't answer pings. Check it with TCP port 443 instead?")
    assert app.tcp_offer_yes.cget("text") == "Check with TCP 443"


def test_taking_it_restarts_in_tcp_443_destination_only_with_its_other_settings(
        app, no_probing, isolated_settings):
    m = _target(app)
    opts = dict(m.start_options(), interval=7.0, dscp=46, alert_loss_pct=5.0)
    app._start(NAME, opts)          # its own settings, as Edit settings leaves them
    for _ in range(gui.App.TCP_OFFER_AFTER):
        with m._lock:
            m._ensure_hop(1).record(4.0, "198.51.100.1", icmp.IP_TTL_EXPIRED_TRANSIT)
    assert _offered(app)
    app.tcp_offer_yes.invoke()
    assert app._monitors[NAME] is m and m.running
    assert (m.packet_type, m.port, m.final_hop_only) == ("tcp", 443, True)
    assert (m.interval, m.dscp, m.alert_loss_pct) == (7.0, 46, 5.0)
    assert not _offered(app), "a TCP target isn't offered TCP"
    app._save_settings()
    saved = isolated_settings.load()["target_options"][NAME]
    assert saved["packet_type"] == "tcp", "and that's what it resumes as"


def test_not_now_hides_it_for_that_target_for_the_session(app):
    _target(app)
    assert _offered(app)
    app.tcp_offer_no.invoke()
    assert not _offered(app)
    _target(app, name="other.example.net")
    assert _offered(app), "another target is still offered it"
    app._activate(NAME)
    assert not _offered(app), "the one told 'Not now' stays told"


@pytest.mark.parametrize("why", ["answers", "tcp", "udp", "paused", "stopped", "retrying",
                                 "too soon"])
def test_not_offered(app, why):
    m = _target(app, reached=why == "answers",
                rounds=gui.App.TCP_OFFER_AFTER - 1 if why == "too soon" else gui.App.TCP_OFFER_AFTER)
    if why in ("tcp", "udp"):
        m.packet_type = why
    elif why == "paused":
        m.paused = True
    elif why == "stopped":
        m.running = False
    elif why == "retrying":
        m.retrying = "No route to 203.0.113.9 from this computer. Check the network connection."
    assert not _offered(app)


def test_a_saved_session_is_not_offered_it(app, tmp_path, load_session):
    path = write_session(tmp_path / "s.json", hops=(1, 2, 3, 4, 5))
    load_session(path)
    m = app.monitor
    m.running = True                # as if it were live: only being a saved session stops it
    with m._lock:
        for _ in range(gui.App.TCP_OFFER_AFTER):
            m._hops[-1].record(5.0, "203.0.113.5", icmp.IP_TTL_EXPIRED_TRANSIT)
    assert not m.reached_target and m.packet_type == "icmp"
    assert not _offered(app)
