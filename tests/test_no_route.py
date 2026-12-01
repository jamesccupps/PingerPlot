"""A target started with no route to it must say so.

local_ip_for() used to answer "0.0.0.0" when the stack had no route. The
TCP/UDP capture socket was then bound to no interface, which SIO_RCVALL
refuses, so the target stopped with "needs Administrator" (and the window
offered to restart elevated) even in a copy already running as one. ICMP
traced nothing and said the target "may block ICMP or be down".
"""
import errno
import socket
import time

import pytest

from pingerplot import tcpudp
from pingerplot.monitor import Monitor


def _no_route(dest_ip):
    raise OSError(errno.ENETUNREACH, "Network is unreachable")


def _wait(pred, timeout=6.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.02)
    return False


def test_local_ip_for_raises_instead_of_answering_any_address(monkeypatch):
    class Unrouted(socket.socket):
        def connect(self, addr):
            raise OSError(errno.ENETUNREACH, "Network is unreachable")

    monkeypatch.setattr(tcpudp.socket, "socket", Unrouted)
    with pytest.raises(OSError):
        tcpudp.local_ip_for("192.0.2.1")


@pytest.mark.parametrize("mode", ["icmp", "tcp", "udp"])
def test_monitor_says_there_is_no_route(monkeypatch, mode):
    monkeypatch.setattr(tcpudp, "local_ip_for", _no_route)
    m = Monitor()
    m.alert_sound = False
    m.start("192.0.2.1", interval=0.3, timeout_ms=400, packet_type=mode,
            final_hop_only=(mode == "tcp"))
    try:
        assert _wait(lambda: not m.running), m.status
        assert "No route to 192.0.2.1" in m.status, m.status
        assert "Administrator" not in m.status and "block ICMP" not in m.status
        assert not m.needs_admin
        warns = [e.text for e in m.events_after(-1)[0] if e.kind == "warn"]
        assert any("No route" in w for w in warns), warns
    finally:
        m.shutdown()


def test_an_explicit_source_skips_the_route_lookup(monkeypatch):
    # A chosen source is the address the probes leave from; the route table
    # is not asked, so a lookup failure must not stop the run.
    monkeypatch.setattr(tcpudp, "local_ip_for", _no_route)
    m = Monitor()
    m.alert_sound = False
    m.start("127.0.0.1", interval=0.3, timeout_ms=400, packet_type="icmp",
            source_ip="127.0.0.1")
    try:
        assert _wait(lambda: m.route_len > 0 or not m.running), m.status
        assert "No route" not in m.status, m.status
    finally:
        m.shutdown()
