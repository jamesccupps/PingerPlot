"""ICMP over IPv6 on Windows: Icmp6SendEcho2.

The structures are checked against what Windows 11 itself wrote for a reply
from ::1 (2026-12-16): the replying address at offset 6 (IPV6_ADDRESS_EX is
packed), Status at 28, RoundTripTime at 32, the echoed data from 36. A
router's answers can't be had on loopback, so those are decoded from
router-shaped buffers, and the call itself is faked where a router would be
needed. Live, on ::1 only: a reply, a chosen source, one this computer
doesn't hold, and (when there is no route to it, so nothing leaves the PC) a
documentation address.
"""
import ctypes
import socket
import sys

import pytest

from pingerplot import icmp

WINDOWS = pytest.mark.skipif(sys.platform != "win32", reason="Win32 IP Helper API")
ROUTER = "2001:db8:ffff::1"
DEST = "2001:db8::9"


def _buffer(address=None, status=0, rtt=0, scope=0, data=b"", size=256) -> bytes:
    """A reply buffer as Icmp6SendEcho2 leaves it."""
    reply = icmp.ICMPV6_ECHO_REPLY()
    if address:
        reply.Address.sin6_addr = (ctypes.c_ubyte * 16)(*socket.inet_pton(socket.AF_INET6, address))
        reply.Address.sin6_scope_id = scope
    reply.Status, reply.RoundTripTime = status, rtt
    raw = bytes(reply) + data
    return raw + b"\x00" * (size - len(raw))


# --- the layout ------------------------------------------------------------------------

def test_the_reply_is_laid_out_as_windows_writes_it():
    assert ctypes.sizeof(icmp.IPV6_ADDRESS_EX) == 26
    assert icmp.IPV6_ADDRESS_EX.sin6_addr.offset == 6
    assert icmp.IPV6_ADDRESS_EX.sin6_scope_id.offset == 22
    assert icmp.ICMPV6_ECHO_REPLY.Status.offset == 28
    assert icmp.ICMPV6_ECHO_REPLY.RoundTripTime.offset == 32
    assert ctypes.sizeof(icmp.ICMPV6_ECHO_REPLY) == 36
    assert ctypes.sizeof(icmp.SOCKADDR_IN6) == 28


def test_the_bytes_windows_wrote_for_loopback_decode_to_loopback():
    """The first 36 bytes of a real reply from ::1, as Windows 11 wrote them."""
    raw = bytes(21) + b"\x01" + bytes(14) + b"PingerPlot-probe.."
    assert icmp._reply6(raw, 1, 0) == icmp.PingResult(icmp.IP_SUCCESS, 0.0, "::1", True)


# --- what comes back ------------------------------------------------------------------

def test_a_router_s_hop_limit_exceeded_is_a_hop():
    r = icmp._reply6(_buffer(ROUTER, icmp.IP_TTL_EXPIRED_TRANSIT, 7), 1, 0)
    assert r == icmp.PingResult(icmp.IP_TTL_EXPIRED_TRANSIT, 7.0, ROUTER, False)
    assert r.responded and not r.reached


def test_the_destination_s_reply_reaches_it():
    r = icmp._reply6(_buffer(DEST, icmp.IP_SUCCESS, 23), 1, 0)
    assert r == icmp.PingResult(icmp.IP_SUCCESS, 23.0, DEST, True)


@pytest.mark.parametrize("api,ours", [
    (11002, icmp.IP_DEST_NET_UNREACHABLE),        # IP_DEST_NO_ROUTE
    (11003, icmp.IP_DEST_HOST_UNREACHABLE),       # IP_DEST_ADDR_UNREACHABLE
    (11004, icmp.ADMIN_PROHIBITED),             # IP_DEST_PROHIBITED (IPv4: protocol unreachable)
    (11005, icmp.IP_DEST_PORT_UNREACHABLE),
    (11040, icmp.IP_DEST_HOST_UNREACHABLE),       # IP_DEST_UNREACHABLE, IPv6-only
    (11045, icmp.IP_DEST_HOST_UNREACHABLE),       # IP_DEST_SCOPE_MISMATCH
])
def test_a_router_s_unreachable_is_one_the_engine_knows(api, ours):
    """Mapped onto the statuses the engine already handles: the router is
    named, it isn't this hop's router, and there's no round trip."""
    r = icmp._reply6(_buffer(ROUTER, api, 9), 1, 0)
    assert r == icmp.PingResult(ours, None, ROUTER, False)
    assert r.status in icmp.UNREACHABLE and not r.responded
    assert not icmp.failed_here(r)


# Every number ipexport.h defines (Windows SDK 10.0.26100: 11000-11034,
# 11040-11045, 11050, 11255), and winerror.h's Winsock codes (10004-11033).
MICROSOFT_IP_STATUS = set(range(11000, 11035)) | set(range(11040, 11046)) | {11050, 11255}
WINSOCK_ERRORS = range(10004, 11034)


def test_prohibited_has_a_number_nothing_else_uses():
    """11019, its first number, is ipexport.h's IP_ADDR_DELETED."""
    p = icmp.ADMIN_PROHIBITED
    assert p not in MICROSOFT_IP_STATUS and p not in WINSOCK_ERRORS
    assert p not in (icmp.ERROR_INVALID_NETNAME, icmp.ERROR_NETWORK_UNREACHABLE,
                     icmp.ERROR_HOST_UNREACHABLE, icmp.TCP_REFUSED)
    assert icmp.status_text(p) == "administratively prohibited"


def test_prohibited_is_an_unreachable_like_the_others():
    """Named with a router's address it's that router refusing; with none,
    as for every other unreachable, it's this computer's own failure."""
    assert icmp.ADMIN_PROHIBITED in icmp.UNREACHABLE
    assert not icmp.failed_here(icmp.PingResult(icmp.ADMIN_PROHIBITED, None, ROUTER, False))
    assert icmp.failed_here(icmp.PingResult(icmp.ADMIN_PROHIBITED, None, None, False))


def test_no_route_from_here_is_this_computer_s_failure():
    """Measured: Icmp6SendEcho2 with no IPv6 route returns 0 replies and
    GetLastError 1231. The F6 hold relies on that being failed_here."""
    r = icmp._reply6(_buffer(), 0, icmp.ERROR_NETWORK_UNREACHABLE)
    assert r == icmp.PingResult(icmp.ERROR_NETWORK_UNREACHABLE, None, None, False)
    assert icmp.failed_here(r)


def test_no_reply_is_a_timeout():
    assert icmp._reply6(_buffer(), 0, icmp.IP_REQ_TIMED_OUT).status == icmp.IP_REQ_TIMED_OUT
    assert icmp._reply6(_buffer(), 0, 0).status == icmp.IP_REQ_TIMED_OUT


def test_a_router_s_error_left_in_the_buffer_without_a_count_is_still_the_router_s():
    r = icmp._reply6(_buffer(ROUTER, icmp.IP_TTL_EXPIRED_TRANSIT, 4), 0, icmp.IP_TTL_EXPIRED_TRANSIT)
    assert r == icmp.PingResult(icmp.IP_TTL_EXPIRED_TRANSIT, 4.0, ROUTER, False)


def test_a_link_local_router_keeps_its_zone():
    """A first-hop router often answers from fe80::/10: that address only
    means something with its interface."""
    r = icmp._reply6(_buffer("fe80::1", icmp.IP_TTL_EXPIRED_TRANSIT, 1, scope=12), 1, 0)
    assert r.address.startswith("fe80::1%") and r.responded
    assert icmp._reply6(_buffer("fe80::1", icmp.IP_TTL_EXPIRED_TRANSIT, 1), 1, 0).address == "fe80::1"


def test_the_ipv6_family_goes_to_icmp6(monkeypatch):
    seen = []
    monkeypatch.setattr(icmp, "_AVAILABLE", True)
    monkeypatch.setattr(icmp, "_ping6", lambda *a: seen.append(a) or "v6")
    assert icmp.ping(DEST, 5, 700, b"xy", 0xB8, None) == "v6"
    assert seen == [(DEST, 5, 700, b"xy", 0xB8, None)]


# --- the call, with a router faked in -------------------------------------------------

@pytest.fixture
def fake_api(monkeypatch):
    """Icmp6SendEcho2 answered by a pretend router: records what it was given
    and writes the reply into the caller's buffer."""
    calls = []
    answer = {"buf": _buffer(ROUTER, icmp.IP_TTL_EXPIRED_TRANSIT, 12), "count": 1, "err": 0}

    def send(handle, event, apc, ctx, src, dest, data, size, opts, buf, buf_size, timeout):
        calls.append({"src": src._obj, "dest": dest._obj, "ttl": opts._obj.Ttl, "tos": opts._obj.Tos,
                      "data": data, "size": size, "buf_size": buf_size, "timeout": timeout,
                      "event": event, "apc": apc})
        ctypes.memmove(buf, answer["buf"], min(len(answer["buf"]), buf_size))
        ctypes.set_last_error(answer["err"])
        return answer["count"]
    monkeypatch.setattr(icmp, "_Icmp6CreateFile", lambda: 1234)
    monkeypatch.setattr(icmp, "_Icmp6SendEcho2", send)
    monkeypatch.setattr(icmp, "_Icmp6ParseReplies", lambda buf, size: answer["count"])
    monkeypatch.setattr(icmp, "_IcmpCloseHandle", lambda h: True)
    return calls, answer


@WINDOWS
def test_the_hop_limit_and_addresses_go_to_the_api(fake_api):
    calls, _answer = fake_api
    r = icmp.ping(DEST, ttl=3, timeout_ms=900, payload=b"probe", tos=0xB8)
    assert r == icmp.PingResult(icmp.IP_TTL_EXPIRED_TRANSIT, 12.0, ROUTER, False)
    c, = calls
    assert c["ttl"] == 3 and c["tos"] == 0xB8 and c["timeout"] == 900
    assert c["event"] is None and c["apc"] is None, "synchronous: no event, no APC"
    assert bytes(c["dest"].sin6_addr) == socket.inet_pton(socket.AF_INET6, DEST)
    assert c["dest"].sin6_family == socket.AF_INET6
    assert bytes(c["src"].sin6_addr) == bytes(16), "in6addr_any unless a source is chosen"
    assert c["data"] == b"probe" and c["size"] == 5
    assert c["buf_size"] >= ctypes.sizeof(icmp.ICMPV6_ECHO_REPLY) + 5 + 8 + 16


@WINDOWS
def test_a_chosen_source_and_a_zone_reach_the_api(fake_api):
    calls, _answer = fake_api
    icmp.ping("fe80::9%7", ttl=1, timeout_ms=500, source_ip="2001:db8::5")
    c, = calls
    assert c["dest"].sin6_scope_id == 7
    assert bytes(c["src"].sin6_addr) == socket.inet_pton(socket.AF_INET6, "2001:db8::5")


@WINDOWS
def test_an_ipv4_source_for_an_ipv6_probe_is_not_this_machine_s(fake_api):
    calls, _answer = fake_api
    r = icmp.ping(DEST, source_ip="192.0.2.5")
    assert r.status == icmp.ERROR_INVALID_NETNAME and not calls


@WINDOWS
def test_no_reply_takes_the_last_error(fake_api):
    _calls, answer = fake_api
    answer.update(buf=_buffer(), count=0, err=icmp.ERROR_NETWORK_UNREACHABLE)
    r = icmp.ping(DEST)
    assert r.status == icmp.ERROR_NETWORK_UNREACHABLE and icmp.failed_here(r)


# --- live, on loopback ------------------------------------------------------------------

@WINDOWS
def test_loopback_answers_over_ipv6():
    r = icmp.ping("::1", ttl=64, timeout_ms=1000)
    assert r.reached and r.status == icmp.IP_SUCCESS and r.address == "::1"
    assert r.rtt_ms is not None and r.rtt_ms >= 0


@WINDOWS
def test_a_held_ipv6_source_reaches_loopback():
    r = icmp.ping("::1", timeout_ms=1000, source_ip="::1")
    assert r.reached and r.address == "::1"


@WINDOWS
def test_an_ipv6_source_this_machine_does_not_hold_is_refused():
    """Measured: GetLastError 1214, as for IPv4. 2001:db8::/32 is
    documentation space: no machine holds it."""
    r = icmp.ping("::1", timeout_ms=500, source_ip="2001:db8::7")
    assert r.status == icmp.ERROR_INVALID_NETNAME and not r.reached


@WINDOWS
def test_the_api_accepts_every_dscp_preset_over_ipv6():
    """Not a claim that the traffic class reaches the wire: only that the
    value isn't refused."""
    for dscp in icmp.DSCP_PRESETS.values():
        r = icmp.ping("::1", ttl=1, timeout_ms=500, tos=icmp.dscp_to_tos(dscp))
        assert r.reached, f"DSCP {dscp}: {r}"


@WINDOWS
def test_no_ipv6_route_is_a_failure_here():
    """Only where this PC has no route to documentation space, which the
    route table says without anything being sent; then the probe can't leave
    either."""
    s = socket.socket(socket.AF_INET6, socket.SOCK_DGRAM)
    try:
        s.connect(("2001:db8::1", 9))
        pytest.skip("this computer has an IPv6 route; the probe would leave it")
    except OSError:
        pass
    finally:
        s.close()
    r = icmp.ping("2001:db8::1", timeout_ms=500)
    assert icmp.failed_here(r), r
