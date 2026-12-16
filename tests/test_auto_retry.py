"""A target that can't be started is tried again, when asked to be.

Start with Windows resumes the targets at sign-in, often before Wi-Fi or the
VPN is up. Each then stopped ("Cannot resolve", "No route", "No reply") and
stayed stopped until someone opened the window and pressed Start on every
card. The headless runner has restarted such targets since 1.3; the window
never did. ``Monitor.auto_retry`` is the window's switch for the same thing.
"""
import socket
import time

import pytest

from pingerplot import monitor as monitor_mod, tcpudp
from pingerplot.monitor import Monitor
from sim_network import TARGET, SimPath

NAME = "svc.example.net"


def _wait(pred, timeout=6.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.01)
    return False


@pytest.fixture
def quick(monkeypatch):
    monkeypatch.setattr(monitor_mod, "RETRY_DELAY_S", 0.05)
    monkeypatch.setattr(monitor_mod, "RETRY_DELAY_MAX_S", 0.2)
    monkeypatch.setattr(tcpudp, "local_ip_for", lambda ip: "192.0.2.10")


def _monitor(path, **kw):
    m = Monitor()
    m.alert_sound = False
    path.attach(m)
    for key, value in kw.items():
        setattr(m, key, value)
    return m


def _resolver(monkeypatch, failures):
    calls = []

    def resolve(name, family=0):
        calls.append(name)
        if len(calls) <= failures:
            raise socket.gaierror(11001, "getaddrinfo failed")
        return [TARGET]
    monkeypatch.setattr(monitor_mod, "_addresses_of", resolve)
    return calls


def test_a_name_that_resolves_later_is_started_then(quick, monkeypatch):
    calls = _resolver(monkeypatch, failures=3)
    m = _monitor(SimPath(4), auto_retry=True)
    seen = []
    m.on_update = lambda: seen.append((m.retrying, m.status))
    m.start(NAME, interval=0.05, timeout_ms=200, resolve_names=False)
    try:
        assert _wait(lambda: m.route_len == 4), m.status
        assert m.running and m.retrying == "" and len(calls) == 4
        # `retrying` holds the reason from the first failure until it starts,
        # through the tries in between, so a card needn't flicker.
        assert {r for r, _ in seen if r} == {f"Cannot resolve '{NAME}': getaddrinfo failed"}
        assert f"Cannot resolve '{NAME}': getaddrinfo failed. Trying again in 0 s." in [s for _, s in seen]
        events = [(e.kind, e.text) for e in m.events_after(-1)[0]]
        assert [k for k, _ in events].count("warn") == 1, "the reason is logged once, not once a try"
        assert ("info", f"{NAME} could be started: monitoring") in events
    finally:
        m.shutdown()


def test_without_auto_retry_it_stops_as_before(quick, monkeypatch):
    _resolver(monkeypatch, failures=99)
    m = _monitor(SimPath(4))
    m.start(NAME, interval=0.05, timeout_ms=200, resolve_names=False)
    try:
        assert _wait(lambda: not m.running)
        assert m.status.startswith(f"Cannot resolve '{NAME}'") and "Trying again" not in m.status
    finally:
        m.shutdown()


def test_no_route_and_no_reply_are_retried_too(quick, monkeypatch):
    _resolver(monkeypatch, failures=0)
    routes = iter([OSError(10051, "Network is unreachable")])

    def local_ip(ip):
        for exc in routes:
            raise exc
        return "192.0.2.10"
    monkeypatch.setattr(tcpudp, "local_ip_for", local_ip)
    path = SimPath(4, silent={1, 2, 3})
    path.down = True                        # nothing answers the first trace at all
    m = _monitor(path, auto_retry=True, max_hops=6)
    statuses = []
    m.on_update = lambda: statuses.append(m.status)
    m.start(NAME, interval=0.05, timeout_ms=200, resolve_names=False, max_hops=6)
    try:
        assert _wait(lambda: any(s.startswith("No reply from") for s in statuses)), statuses[-3:]
        path.down = False
        assert _wait(lambda: m.route_len == 4), m.status
        assert any(s.startswith("No route to") and "Trying again" in s for s in statuses)
    finally:
        m.shutdown()


def test_needing_administrator_is_not_retried(quick, monkeypatch):
    _resolver(monkeypatch, failures=0)
    monkeypatch.setattr(tcpudp, "capture_supported", lambda ip: False)
    m = _monitor(SimPath(4), auto_retry=True)
    m.start(NAME, interval=0.05, timeout_ms=200, resolve_names=False, packet_type="udp")
    try:
        assert _wait(lambda: not m.running), m.status
        assert "Trying again" not in m.status and m.retrying == ""
    finally:
        m.shutdown()


def test_stop_ends_the_wait_at_once(quick, monkeypatch):
    monkeypatch.setattr(monitor_mod, "RETRY_DELAY_S", 30.0)
    _resolver(monkeypatch, failures=99)
    m = _monitor(SimPath(4), auto_retry=True)
    m.start(NAME, interval=0.05, timeout_ms=200, resolve_names=False)
    assert _wait(lambda: m.retrying != "")
    t0 = time.monotonic()
    m.stop()
    assert time.monotonic() - t0 < 2 and not m.running and m.retrying == ""
    m.shutdown()
