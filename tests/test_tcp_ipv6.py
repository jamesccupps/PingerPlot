"""TCP probes over IPv6, to the destination (no capture needed).

An AF_INET6 socket with the hop limit (IPV6_UNICAST_HOPS) and traffic class
(IPV6_TCLASS) where IPv4 sets IP_TTL and IP_TOS, bound to a chosen source,
one SYN each on Windows, a resent SYN still a lost probe on Linux. The
receive-all capture is IPv4's, so an IPv6 probe never opens one. Live
against listeners and a closed port on ::1; nothing leaves this computer.
"""
import socket
import sys
import time

import pytest

from pingerplot import icmp, tcpudp


def _v6_loopback() -> bool:
    try:
        s = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
    except OSError:
        return False
    try:
        s.bind(("::1", 0))
        return True
    except OSError:
        return False
    finally:
        s.close()


V6 = pytest.mark.skipif(not _v6_loopback(), reason="no IPv6 loopback here")


def _closed_port() -> int:
    s = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
    s.bind(("::1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


@pytest.fixture
def listener():
    srv = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
    srv.bind(("::1", 0))
    srv.listen(8)
    yield srv.getsockname()[1]
    srv.close()


@pytest.fixture
def no_capture(monkeypatch):
    def refuse(_local_ip):
        raise AssertionError("an IPv6 probe opened the IPv4 capture")
    monkeypatch.setattr(tcpudp, "_open_capture", refuse)


@V6
def test_an_open_ipv6_port_is_reached(listener, no_capture):
    r = tcpudp.probe("::1", 64, 2000, "tcp", listener, "::1")
    assert r.status == icmp.IP_SUCCESS and r.reached and r.address == "::1"
    assert r.rtt_ms is not None and r.rtt_ms >= 0


@V6
def test_a_closed_ipv6_port_is_refused_at_once(no_capture):
    """On Windows that is the one-SYN option taking on an IPv6 socket too:
    without it the refusal takes about 2 s to show."""
    started = time.perf_counter()
    r = tcpudp.probe("::1", 64, 3000, "tcp", _closed_port(), "::1")
    took = time.perf_counter() - started
    assert r.status == icmp.TCP_REFUSED and r.reached and r.rtt_ms is None
    assert took < 0.5, f"a refusal on ::1 took {took * 1000:.0f} ms to show"


@V6
def test_a_chosen_ipv6_source_is_bound(listener, no_capture):
    r = tcpudp.probe("::1", 64, 2000, "tcp", listener, "::1", strict_source=True)
    assert r.reached


@V6
def test_an_ipv6_source_this_machine_does_not_hold_is_refused(listener, no_capture):
    r = tcpudp.probe("::1", 64, 2000, "tcp", listener, "2001:db8::7", strict_source=True)
    assert r.status == icmp.ERROR_INVALID_NETNAME and not r.reached


@V6
def test_a_marked_ipv6_probe_still_goes(listener, no_capture):
    r = tcpudp.probe("::1", 64, 2000, "tcp", listener, "::1", tos=icmp.dscp_to_tos(46))
    assert r.reached


@V6
@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux's TCP_INFO")
def test_tcp_info_reads_the_same_on_an_ipv6_socket(listener):
    """struct tcp_info doesn't depend on the family: a fresh connection
    shows no retransmissions, so _syn_resent says no."""
    s = socket.create_connection(("::1", listener), timeout=2)
    try:
        assert not tcpudp._syn_resent(s)
    finally:
        s.close()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' SYN resending")
def test_the_one_syn_option_takes_on_an_ipv6_socket():
    s = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
    try:
        assert tcpudp._one_syn(s, 1000)
    finally:
        s.close()


# --- the options, on a socket that records them -----------------------------------------

class _Recorder:
    made = []

    def __init__(self, family, kind):
        self.family, self.kind = family, kind
        self.opts, self.bound, self.connected = {}, None, None
        _Recorder.made.append(self)

    def setsockopt(self, level, name, value):
        self.opts[(level, name)] = value

    def setblocking(self, _flag):
        pass

    def bind(self, addr):
        self.bound = addr

    def connect_ex(self, addr):
        self.connected = addr
        return 0

    def getsockname(self):
        return ("::1", 40000, 0, 0)

    def getsockopt(self, level, name, buflen=None):
        # As a real socket: an int, or bytes when a buffer length is given
        # (Linux reads TCP_INFO that way after the handshake: _syn_resent).
        return 0 if buflen is None else bytes(buflen)

    def fileno(self):
        return -1

    def close(self):
        pass


def test_the_hop_limit_and_traffic_class_are_ipv6_options(monkeypatch, no_capture):
    monkeypatch.setattr(tcpudp.socket, "socket", _Recorder)
    monkeypatch.setattr(tcpudp, "_one_syn", lambda sock, timeout_ms: True)
    monkeypatch.setattr(tcpudp.select, "select", lambda r, w, x, t: ([], w, []))
    _Recorder.made = []
    r = tcpudp.probe("2001:db8::9", 7, 500, "tcp", 443, "2001:db8::10", tos=0xB8)
    s, = _Recorder.made
    assert s.family == socket.AF_INET6 and s.kind == socket.SOCK_STREAM
    assert s.opts[(socket.IPPROTO_IPV6, socket.IPV6_UNICAST_HOPS)] == 7
    assert s.opts[(socket.IPPROTO_IPV6, socket.IPV6_TCLASS)] == 0xB8
    assert (socket.IPPROTO_IP, socket.IP_TTL) not in s.opts
    assert s.bound[0] == "2001:db8::10" and s.connected[:2] == ("2001:db8::9", 443)
    assert r.reached and r.address == "2001:db8::9"


def test_a_zone_goes_into_the_destination(monkeypatch, no_capture):
    monkeypatch.setattr(tcpudp.socket, "socket", _Recorder)
    monkeypatch.setattr(tcpudp, "_one_syn", lambda sock, timeout_ms: True)
    monkeypatch.setattr(tcpudp.select, "select", lambda r, w, x, t: ([], w, []))
    _Recorder.made = []
    tcpudp.probe("fe80::9%4", 64, 500, "tcp", 443, "fe80::10%4")
    s, = _Recorder.made
    assert s.connected[3] == 4 and s.bound[3] == 4


def test_the_address_is_resolved_before_the_clock_starts(monkeypatch, no_capture):
    order = []
    real_sockaddr = tcpudp.inet.sockaddr
    real_clock = tcpudp.time.perf_counter
    monkeypatch.setattr(tcpudp.socket, "socket", _Recorder)
    monkeypatch.setattr(tcpudp, "_one_syn", lambda sock, timeout_ms: True)
    monkeypatch.setattr(tcpudp.select, "select", lambda r, w, x, t: ([], w, []))
    monkeypatch.setattr(tcpudp.inet, "sockaddr",
                        lambda ip, port=0: order.append(("sockaddr", port)) or real_sockaddr(ip, port))
    monkeypatch.setattr(tcpudp.time, "perf_counter", lambda: order.append("clock") or real_clock())
    tcpudp.probe("2001:db8::9", 7, 500, "tcp", 443, "2001:db8::10")
    assert order.index(("sockaddr", 443)) < order.index("clock")
