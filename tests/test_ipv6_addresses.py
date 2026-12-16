"""IPv6 addresses: written one way, and asked of the stack as IPv6.

This computer's own address toward a target (tcpudp.local_ip_for) and the
check on a chosen source address (tcpudp.source_problem) both used an IPv4
socket: every IPv6 address was "no route" or malformed. And "::" stands
for every address, as 0.0.0.0 does.

The live checks use ::1 only, and send nothing: a UDP connect() and a bind()
ask the route table and the address list.
"""
import socket

import pytest

from pingerplot import icmp, inet, tcpudp
from pingerplot.monitor import Monitor


def _v6_loopback() -> bool:
    try:
        s = socket.socket(socket.AF_INET6, socket.SOCK_DGRAM)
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


# --- the helpers -------------------------------------------------------------------

@pytest.mark.parametrize("ip,fam", [
    ("192.0.2.1", socket.AF_INET), ("2001:db8::1", socket.AF_INET6), ("::1", socket.AF_INET6),
    ("fe80::1%12", socket.AF_INET6), ("example.net", socket.AF_INET), (None, socket.AF_INET),
])
def test_the_family_is_told_by_the_address(ip, fam):
    assert inet.family(ip) == fam


@pytest.mark.parametrize("typed,shown", [
    ("2001:DB8:0:0:0:0:0:1", "2001:db8::1"),
    ("2001:0db8::0001", "2001:db8::1"),
    ("2001:db8:0:0:1:0:0:1", "2001:db8::1:0:0:1"),
    ("fe80::0001%12", "fe80::1%12"),
    ("fe80::1%eth0", "fe80::1%eth0"),
    ("192.0.2.1", "192.0.2.1"),
    ("example.net", "example.net"),
    ("not:an:address", "not:an:address"),
])
def test_an_address_is_written_one_way(typed, shown):
    """Text is what the route tracker, the history and the CSV compare: two
    spellings of one router would read as a reroute."""
    assert inet.show(typed) == shown


def test_the_same_address_however_written():
    assert inet.same("2001:db8::1", "2001:DB8:0::1")
    assert inet.same("fe80::1%eth0", "fe80::1%2")
    assert inet.same("192.0.2.1", "192.0.2.1")
    assert not inet.same("2001:db8::1", "2001:db8::2")
    assert not inet.same("192.0.2.1", "2001:db8::1")


def test_any_address_of_either_version():
    for ip in ("0.0.0.0", "::", "0:0::0"):
        assert inet.unspecified(ip), ip
    for ip in ("::1", "127.0.0.1", "", None, "example.net"):
        assert not inet.unspecified(ip), ip


def test_a_link_local_responder_keeps_its_zone():
    packed = socket.inet_pton(socket.AF_INET6, "fe80::1")
    assert inet.from_packed(packed, 0) == "fe80::1"
    assert inet.from_packed(packed, 7).startswith("fe80::1%")
    # A global address has no zone, whatever the structure says.
    assert inet.from_packed(socket.inet_pton(socket.AF_INET6, "2001:db8::1"), 7) == "2001:db8::1"


def test_a_zone_goes_into_the_socket_address():
    """Python takes sin6_scope_id from the tuple, not the text: a 2-tuple
    would send a link-local probe out of no interface."""
    assert inet.sockaddr("192.0.2.1", 9) == ("192.0.2.1", 9)
    assert inet.sockaddr("2001:db8::1", 9)[:2] == ("2001:db8::1", 9)
    assert inet.sockaddr("fe80::1%3", 9)[3] == 3
    with pytest.raises(OSError):
        inet.sockaddr("2001:db8::zz", 9)


# --- this computer's address toward an IPv6 target ---------------------------------

@V6
def test_the_local_address_toward_loopback_is_ipv6():
    assert tcpudp.local_ip_for("::1") == "::1"


@V6
def test_a_held_ipv6_source_is_accepted():
    assert tcpudp.source_problem("::1") is None


def test_an_ipv6_source_this_machine_does_not_hold_is_named():
    """2001:db8::/32 is documentation space: no machine holds it."""
    assert tcpudp.source_problem("2001:db8::7")


def test_the_ipv6_any_address_is_not_a_source():
    assert tcpudp.source_problem("::") == "it stands for any address, not one"


def test_a_malformed_ipv6_source_is_refused_not_raised():
    assert tcpudp.source_problem("2001:db8::zz")


def test_the_any_address_is_never_reported_as_a_change(monkeypatch):
    """The address starts out unknown; for an IPv6 target that's "::"."""
    m = Monitor()
    m.target_input = m.target_ip = "2001:db8::9"
    m.packet_type, m.running, m._generation = "tcp", True, 1
    m._local_ip = "::"
    used = []

    def probe_path(dest, ttls, timeout_ms, mode, port, local_ip, *a, **kw):
        used.append(local_ip)
        return {t: icmp.PingResult(icmp.IP_REQ_TIMED_OUT, None, None, False) for t in ttls}
    monkeypatch.setattr(tcpudp, "probe_path", probe_path)
    monkeypatch.setattr(tcpudp, "local_ip_for", lambda dest: "2001:db8::10")
    m._gather_range(1, 2, 1)
    assert used == ["2001:db8::10"]
    assert m.events_after(-1)[0] == []
