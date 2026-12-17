"""Full TCP/UDP traces over IPv6 are refused up front, with the reason.

Those modes read the routers' errors from a raw receive-all capture, and
the one PingerPlot has is IPv4's. Without this an IPv6 target in them was
either told it needed Administrator (it has it, or that wasn't why) or, run
elevated, traced as hop after silent hop. TCP to the destination only needs
no capture and works. A name with an IPv4 address keeps being probed there
in these modes when the IP version is Auto, as it always was, and an event
says this computer would have used IPv6.
"""
import socket

import pytest

from pingerplot import monitor as monitor_mod, tcpudp
from pingerplot.monitor import V6_EXPERIMENTAL, Monitor

V4, V6 = "203.0.113.9", "2001:db8::9"


@pytest.fixture
def start_up(monkeypatch):
    """_start_up with no probing; the capture must not be asked for."""
    monkeypatch.setattr(tcpudp, "local_ip_for", lambda ip: "2001:db8::10" if ":" in ip else "192.0.2.10")
    monkeypatch.setattr(tcpudp, "capture_supported",
                        lambda ip: (_ for _ in ()).throw(AssertionError("asked for the capture")))

    def run(target, mode="tcp", final=False, version="auto", answers=(V6, V4)):
        monkeypatch.setattr(monitor_mod, "_addresses_of",
                            lambda name, family=socket.AF_UNSPEC: [
                                a for a in answers
                                if family in (socket.AF_UNSPEC, socket.AF_INET6 if ":" in a else socket.AF_INET)])
        m = Monitor()
        m.target_input, m.packet_type, m.final_hop_only, m.ip_version = target, mode, final, version
        m.running, m._generation = True, 1
        statuses = []
        monkeypatch.setattr(m, "_set_status", lambda text, gen=None: statuses.append(text))
        monkeypatch.setattr(m, "_trace", lambda gen: 3)
        return m, m._start_up(1), statuses
    return run


@pytest.mark.parametrize("mode,final", [("tcp", False), ("udp", False), ("udp", True)])
def test_a_trace_that_needs_the_capture_is_refused_for_an_ipv6_address(start_up, mode, final):
    m, route_len, statuses = start_up(V6, mode, final)
    assert route_len == 0 and not m._can_retry and not m.needs_admin
    assert statuses[-1] == (f"Full {mode.upper()} traceroute over IPv6 isn't supported yet. "
                            "Switch to ICMP or use TCP with Destination only.")
    assert m.events_after(-1)[0] == [], "nothing measured, so nothing to call experimental"


def test_a_name_set_to_ipv6_is_told_about_ipv4_too(start_up):
    _m, route_len, statuses = start_up("dual.example.net", "tcp", version="ipv6")
    assert route_len == 0
    assert statuses[-1].endswith("use TCP with Destination only, or set IP version to IPv4.")


def test_tcp_to_the_destination_only_goes_ahead(start_up):
    m, route_len, _statuses = start_up(V6, "tcp", final=True)
    assert route_len == 1 and m.target_ip == V6
    assert [e.text for e in m.events_after(-1)[0]] == [V6_EXPERIMENTAL]


def test_icmp_goes_ahead(start_up):
    m, route_len, _statuses = start_up(V6, "icmp")
    assert route_len == 3 and m.target_ip == V6


def test_auto_keeps_a_dual_stack_name_on_ipv4_for_these_modes_and_says_so(start_up, monkeypatch):
    monkeypatch.setattr(tcpudp, "capture_supported", lambda ip: True)
    m, route_len, _statuses = start_up("dual.example.net", "tcp")
    assert route_len == 3 and m.target_ip == V4
    assert [(e.kind, e.text) for e in m.events_after(-1)[0]] == [(
        "info", f"Full TCP traceroute over IPv6 isn't supported yet: probing dual.example.net's "
                f"IPv4 address {V4}, though this computer would use {V6}")]


def test_auto_with_only_ipv6_is_refused(start_up):
    m, route_len, statuses = start_up("v6only.example.net", "udp", answers=(V6,))
    assert route_len == 0 and "over IPv6 isn't supported yet" in statuses[-1]


def test_icmp_takes_the_system_s_first_choice(start_up):
    m, _route_len, _statuses = start_up("dual.example.net", "icmp")
    # No "this computer would use" note: it is probing that address. Only
    # the one every IPv6 run gets.
    assert m.target_ip == V6 and [e.text for e in m.events_after(-1)[0]] == [V6_EXPERIMENTAL]
