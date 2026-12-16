"""ICMP over IPv6 on Linux and macOS: SOCK_DGRAM/IPPROTO_ICMPV6.

The same technique as IPv4 (tests/test_icmp_posix.py): the hop limit by
IPV6_UNICAST_HOPS, a router's errors from the error queue (IPV6_RECVERR,
SO_EE_ORIGIN_ICMP6, the offender a sockaddr_in6), the traffic class by
IPV6_TCLASS. The decoding runs everywhere on synthetic bytes; the socket is
faked to show what reaches the kernel; the live tests run on ::1 wherever an
unprivileged ICMPv6 socket opens, which on CI's Linux legs it must
(tests/test_ci_coverage_gate.py). Nothing here has met a real IPv6 router.
"""
import errno
import socket
import struct

import pytest

from pingerplot import icmp, icmp_posix
from pingerplot.icmp_posix import (
    ICMP6_DEST_UNREACH, ICMP6_ECHO_REPLY, ICMP6_ECHO_REQUEST, ICMP6_PACKET_TOO_BIG,
    ICMP6_PARAM_PROB, ICMP6_TIME_EXCEEDED, IPV6_RECVERR, SO_EE_ORIGIN_ICMP6,
)

ROUTER = "2001:db8:ffff::1"
DEST = "2001:db8::9"


def _icmp6_socket_opens() -> bool:
    if not icmp_posix._SUPPORTED_PLATFORM:
        return False
    try:
        s = socket.socket(socket.AF_INET6, socket.SOCK_DGRAM, icmp_posix.IPPROTO_ICMPV6)
    except OSError:
        return False
    try:
        s.bind(("::1", 0))
        return True
    except OSError:
        return False
    finally:
        s.close()


LIVE6 = pytest.mark.skipif(not _icmp6_socket_opens(),
                           reason="needs an unprivileged ICMPv6 socket and ::1")


def _errqueue6(ee_type, ee_code, offender=ROUTER, scope=0, origin=SO_EE_ORIGIN_ICMP6,
               with_offender=True):
    """A struct sock_extended_err and the offender's sockaddr_in6, as the
    kernel lays them out in the IPV6_RECVERR control message."""
    blob = struct.pack("=IBBBBII", 0, origin, ee_type, ee_code, 0, 0, 0)
    if with_offender:
        blob += struct.pack("=HHI", 10, 0, 0)          # AF_INET6 (Linux), port, flowinfo
        blob += socket.inet_pton(socket.AF_INET6, offender)
        blob += struct.pack("=I", scope)
    return blob


def _quoting(itype, code, dest=DEST, seq=7, next_header=58, inner_type=ICMP6_ECHO_REQUEST):
    """A router's ICMPv6 error quoting our probe: its IPv6 header, then the
    echo request."""
    ip6 = bytearray(40)
    ip6[0] = 0x60
    ip6[6] = next_header
    ip6[8:24] = socket.inet_pton(socket.AF_INET6, "2001:db8::100")
    ip6[24:40] = socket.inet_pton(socket.AF_INET6, dest)
    echo = struct.pack("!BBHHH", inner_type, 0, 0, 1, seq) + b"payload"
    return struct.pack("!BBHI", itype, code, 0, 0) + bytes(ip6) + echo


# --- the echo request ----------------------------------------------------------------

def test_the_echo_request_has_the_icmpv6_shape():
    pkt = icmp_posix.build_echo6(0xBEEF, 7, b"payload!")
    itype, code, csum, ident, seq = struct.unpack("!BBHHH", pkt[:8])
    assert (itype, code, ident, seq) == (ICMP6_ECHO_REQUEST, 0, 0xBEEF, 7)
    assert csum == 0, "the kernel fills it in: it covers the source address"
    assert pkt[8:] == b"payload!"


# --- the error queue -----------------------------------------------------------------

def test_a_hop_limit_exceeded_yields_the_router_address():
    assert icmp_posix.parse_errqueue6(_errqueue6(ICMP6_TIME_EXCEEDED, 0)) == (
        ICMP6_TIME_EXCEEDED, 0, ROUTER)


def test_the_offender_is_read_from_the_sockaddr_in6():
    """The address is 8 bytes into the sockaddr_in6 (offset 24); off by
    four, every router would be garbage."""
    for ip in ("2001:db8::1", "2001:db8:1:2:3:4:5:6", "2001:db8:ffff:ffff:ffff:ffff:ffff:fffe"):
        assert icmp_posix.parse_errqueue6(_errqueue6(ICMP6_TIME_EXCEEDED, 0, ip))[2] == ip


def test_a_link_local_router_keeps_its_zone():
    got = icmp_posix.parse_errqueue6(_errqueue6(ICMP6_TIME_EXCEEDED, 0, "fe80::1", scope=2))
    assert got[2].startswith("fe80::1%")


def test_an_ipv4_or_local_error_is_not_an_icmpv6_hop():
    for origin in (1, icmp_posix.SO_EE_ORIGIN_ICMP):
        assert icmp_posix.parse_errqueue6(_errqueue6(ICMP6_TIME_EXCEEDED, 0, origin=origin)) is None


def test_a_short_control_message_is_rejected_or_has_no_offender():
    assert icmp_posix.parse_errqueue6(b"\x00" * 15) is None
    assert icmp_posix.parse_errqueue6(_errqueue6(ICMP6_TIME_EXCEEDED, 0, with_offender=False)) == (
        ICMP6_TIME_EXCEEDED, 0, None)


@pytest.mark.parametrize("itype,code,status", [
    (ICMP6_TIME_EXCEEDED, 0, icmp.IP_TTL_EXPIRED_TRANSIT),
    (ICMP6_DEST_UNREACH, 0, icmp.IP_DEST_NET_UNREACHABLE),      # no route to destination
    (ICMP6_DEST_UNREACH, 1, icmp.IP_DEST_PROHIBITED),           # administratively prohibited
    (ICMP6_DEST_UNREACH, 3, icmp.IP_DEST_HOST_UNREACHABLE),     # address unreachable
    (ICMP6_DEST_UNREACH, 4, icmp.IP_DEST_PORT_UNREACHABLE),
    (ICMP6_DEST_UNREACH, 6, icmp.IP_DEST_PROHIBITED),           # reject route
    (ICMP6_DEST_UNREACH, 99, icmp.IP_DEST_HOST_UNREACHABLE),
    (ICMP6_PACKET_TOO_BIG, 0, icmp.IP_PACKET_TOO_BIG),
    (ICMP6_PARAM_PROB, 1, icmp.IP_PARAMETER_PROBLEM),
])
def test_icmpv6_maps_onto_the_shared_statuses(itype, code, status):
    assert icmp_posix._status_for6(itype, code) == status
    assert icmp.status_text(status) != f"status {status}"


class _Queue:
    """A socket whose error queue holds one control message."""

    def __init__(self, ancdata):
        self.ancdata = ancdata

    def recvmsg(self, _size, _ancsize, flags=0):
        assert flags == icmp_posix.MSG_ERRQUEUE
        return b"", self.ancdata, 0, None


def test_the_ipv6_error_queue_gives_the_router(monkeypatch):
    monkeypatch.setattr(icmp_posix, "_LINUX", True)
    sock = _Queue([(socket.IPPROTO_IPV6, IPV6_RECVERR, _errqueue6(ICMP6_TIME_EXCEEDED, 0))])
    r = icmp_posix._read_errqueue(sock, 0.0, None, v6=True)
    assert r.status == icmp.IP_TTL_EXPIRED_TRANSIT and r.address == ROUTER and r.rtt_ms is not None


def test_an_unreachable_from_the_queue_names_the_router_without_a_time(monkeypatch):
    monkeypatch.setattr(icmp_posix, "_LINUX", True)
    sock = _Queue([(socket.IPPROTO_IPV6, IPV6_RECVERR, _errqueue6(ICMP6_DEST_UNREACH, 1))])
    r = icmp_posix._read_errqueue(sock, 0.0, None, v6=True)
    assert r == icmp.PingResult(icmp.IP_DEST_PROHIBITED, None, ROUTER, False)
    assert r.status in icmp.UNREACHABLE and not icmp.failed_here(r)


def test_each_family_reads_only_its_own_control_messages(monkeypatch):
    monkeypatch.setattr(icmp_posix, "_LINUX", True)
    v4 = (socket.IPPROTO_IP, icmp_posix.IP_RECVERR, _errqueue6(ICMP6_TIME_EXCEEDED, 0))
    assert icmp_posix._read_errqueue(_Queue([v4]), 0.0, None, v6=True) is None
    v6 = (socket.IPPROTO_IPV6, IPV6_RECVERR, _errqueue6(ICMP6_TIME_EXCEEDED, 0))
    assert icmp_posix._read_errqueue(_Queue([v6]), 0.0, None, v6=False) is None


# --- replies on the socket (macOS delivers routers' errors there too) ------------------

def test_an_echo_reply_is_ours_by_sequence():
    reply = struct.pack("!BBHHH", ICMP6_ECHO_REPLY, 0, 0, 0x1111, 7)
    assert icmp_posix.reply_is_ours6(reply, DEST, 0x2222, 7, check_ident=False)
    assert not icmp_posix.reply_is_ours6(reply, DEST, 0x2222, 7, check_ident=True)
    assert not icmp_posix.reply_is_ours6(reply, DEST, 0x1111, 8, check_ident=False)


def test_a_quoted_error_is_ours_only_for_our_probe():
    assert icmp_posix.reply_is_ours6(_quoting(ICMP6_TIME_EXCEEDED, 0), DEST, 1, 7, False)
    assert not icmp_posix.reply_is_ours6(_quoting(ICMP6_TIME_EXCEEDED, 0), DEST, 1, 8, False)
    assert not icmp_posix.reply_is_ours6(_quoting(ICMP6_TIME_EXCEEDED, 0, dest="2001:db8::8"),
                                         DEST, 1, 7, False)
    assert not icmp_posix.reply_is_ours6(_quoting(ICMP6_TIME_EXCEEDED, 0, next_header=17),
                                         DEST, 1, 7, False)
    assert not icmp_posix.reply_is_ours6(_quoting(ICMP6_DEST_UNREACH, 1, inner_type=129),
                                         DEST, 1, 7, False)
    assert not icmp_posix.reply_is_ours6(b"\x03\x00", DEST, 1, 7, False)


class _Readable:
    def __init__(self, data, addr):
        self.data, self.addr = data, addr

    def recvfrom(self, _size):
        return self.data, self.addr

    def recvmsg(self, _size, _ancsize):
        return self.data, [], 0, self.addr


def test_the_destination_s_reply_reaches_it():
    reply = struct.pack("!BBHHH", ICMP6_ECHO_REPLY, 0, 0, 1, 7)
    r = icmp_posix._read_reply6(_Readable(reply, (DEST, 0, 0, 0)), DEST, 0.0, 1, 7)
    assert r.reached and r.address == DEST and r.status == icmp.IP_SUCCESS


def test_another_host_s_echo_reply_is_not_the_target_reached():
    reply = struct.pack("!BBHHH", ICMP6_ECHO_REPLY, 0, 0, 1, 7)
    assert icmp_posix._read_reply6(_Readable(reply, ("2001:db8::66", 0, 0, 0)), DEST, 0.0, 1, 7) is None


def test_a_readable_hop_limit_exceeded_is_a_hop():
    r = icmp_posix._read_reply6(_Readable(_quoting(ICMP6_TIME_EXCEEDED, 0), (ROUTER, 0, 0, 0)),
                                DEST, 0.0, 1, 7)
    assert r.status == icmp.IP_TTL_EXPIRED_TRANSIT and r.address == ROUTER


# --- what ping() asks of the socket -------------------------------------------------

class _Recorder:
    """An ICMPv6 socket that records what it's told; its error queue holds
    a router's hop limit exceeded."""
    made = []

    def __init__(self, family, kind, proto):
        self.family, self.kind, self.proto = family, kind, proto
        self.opts, self.sent, self.bound, self.closed = {}, [], None, False
        _Recorder.made.append(self)

    def setsockopt(self, level, name, value):
        self.opts[(level, name)] = value

    def bind(self, addr):
        if addr[0] != "::1":
            raise OSError(errno.EADDRNOTAVAIL, "Cannot assign requested address")
        self.bound = addr

    def setblocking(self, _flag):
        pass

    def sendto(self, packet, addr):
        self.sent.append((packet, addr))

    def recvmsg(self, _size, _ancsize, flags=0):
        if flags == icmp_posix.MSG_ERRQUEUE:
            return b"", [(socket.IPPROTO_IPV6, IPV6_RECVERR, _errqueue6(ICMP6_TIME_EXCEEDED, 0))], 0, None
        raise BlockingIOError

    def close(self):
        self.closed = True


@pytest.fixture
def recorder(monkeypatch):
    monkeypatch.setattr(icmp_posix, "_SUPPORTED_PLATFORM", True)
    monkeypatch.setattr(icmp_posix, "_LINUX", True)
    monkeypatch.setattr(icmp_posix.socket, "socket", _Recorder)
    _Recorder.made = []
    return _Recorder.made


def test_an_ipv6_probe_goes_out_on_an_icmpv6_socket_with_its_hop_limit(recorder):
    r = icmp_posix.ping(DEST, ttl=4, timeout_ms=500, payload=b"pp", tos=0xB8)
    assert r == icmp.PingResult(icmp.IP_TTL_EXPIRED_TRANSIT, r.rtt_ms, ROUTER, False)
    s, = recorder
    assert (s.family, s.kind, s.proto) == (socket.AF_INET6, socket.SOCK_DGRAM, icmp_posix.IPPROTO_ICMPV6)
    assert s.opts[(socket.IPPROTO_IPV6, socket.IPV6_UNICAST_HOPS)] == 4
    assert s.opts[(socket.IPPROTO_IPV6, IPV6_RECVERR)] == 1
    if icmp_posix._IPV6_TCLASS is not None:
        assert s.opts[(socket.IPPROTO_IPV6, icmp_posix._IPV6_TCLASS)] == 0xB8
    assert not any(level == socket.IPPROTO_IP for level, _name in s.opts), "no IPv4 option on it"
    packet, addr = s.sent[0]
    assert packet[0] == ICMP6_ECHO_REQUEST and packet[8:] == b"pp"
    assert addr[0] == DEST and s.closed


def test_a_zone_goes_into_the_destination(recorder):
    icmp_posix.ping("fe80::9%3", ttl=1, timeout_ms=200)
    assert recorder[0].sent[0][1][3] == 3


def test_an_ipv6_source_this_machine_does_not_hold_is_named(recorder):
    r = icmp_posix.ping(DEST, timeout_ms=200, source_ip="2001:db8::7")
    assert r.status == icmp.ERROR_INVALID_NETNAME and recorder[0].closed and not recorder[0].sent


def test_an_ipv4_source_for_an_ipv6_probe_is_named(recorder):
    r = icmp_posix.ping(DEST, timeout_ms=200, source_ip="192.0.2.5")
    assert r.status == icmp.ERROR_INVALID_NETNAME


def test_a_send_that_fails_here_is_failed_here(recorder, monkeypatch):
    def unreachable(self, packet, addr):
        raise OSError(errno.ENETUNREACH, "Network is unreachable")
    monkeypatch.setattr(_Recorder, "sendto", unreachable)
    r = icmp_posix.ping(DEST, timeout_ms=200)
    assert icmp.failed_here(r)


# --- live, on ::1 --------------------------------------------------------------------

@LIVE6
def test_loopback_answers_over_ipv6():
    r = icmp_posix.ping("::1", ttl=64, timeout_ms=2000)
    assert r.reached and r.status == icmp.IP_SUCCESS and r.address == "::1"
    assert r.rtt_ms is not None and r.rtt_ms >= 0


@LIVE6
def test_the_engine_reaches_icmpv6_through_icmp_ping():
    assert icmp.ping("::1", ttl=64, timeout_ms=2000).reached


@LIVE6
def test_a_held_ipv6_source_reaches_loopback():
    r = icmp_posix.ping("::1", ttl=64, timeout_ms=2000, source_ip="::1")
    assert r.reached


@LIVE6
def test_an_ipv6_source_this_machine_does_not_hold_is_refused_live():
    r = icmp_posix.ping("::1", ttl=64, timeout_ms=500, source_ip="2001:db8::7")
    assert r.status == icmp.ERROR_INVALID_NETNAME and not r.reached


@LIVE6
def test_marking_and_a_hop_limit_of_one_still_reach_loopback():
    r = icmp_posix.ping("::1", ttl=1, timeout_ms=2000, tos=icmp.dscp_to_tos(46))
    assert r.reached


def test_the_address_is_resolved_before_the_clock_starts(recorder, monkeypatch):
    """For IPv6 the socket address comes from getaddrinfo, which lets other
    threads run: between the clock and the send it would be timed as
    network latency."""
    order = []
    real_sockaddr = icmp_posix.inet.sockaddr
    real_clock = icmp_posix.time.perf_counter
    monkeypatch.setattr(icmp_posix.inet, "sockaddr",
                        lambda *a: order.append("sockaddr") or real_sockaddr(*a))
    monkeypatch.setattr(icmp_posix.time, "perf_counter", lambda: order.append("clock") or real_clock())
    icmp_posix.ping(DEST, ttl=2, timeout_ms=200)
    assert order.index("sockaddr") < order.index("clock")
