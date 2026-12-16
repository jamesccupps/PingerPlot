"""This computer's network down (the F6 hold), and reroutes, on an IPv6 path.

The engine never looks at an address's family: what has to hold is that the
IPv6 backends fail the same way when nothing can leave this computer, which
is what these feed it. Measured on Windows 11 with no IPv6 route:
Icmp6SendEcho2 returns no reply and GetLastError 1231. Linux's sendto fails
with ENETUNREACH, which the POSIX backend reports as net unreachable with no
address. An "unreachable" from this computer's own IPv6 address is asked of
the stack (tcpudp.source_problem), which used to refuse every IPv6 address.
"""
import pytest

import sim_network
from pingerplot import icmp
from sim_network import Sim, SimPath

TARGET6 = "2001:db8::9"


@pytest.fixture(autouse=True)
def ipv6_routers(monkeypatch):
    monkeypatch.setattr(sim_network, "router", lambda ttl: f"2001:db8:ffff::{ttl}")


def _healthy():
    path = SimPath(5, target=TARGET6)
    return path, Sim(path, alert_loss_pct=20.0, alert_window=20).rounds(30)


def _sent(sim):
    return [h.sent for h in sim.m.snapshot()[0]]


@pytest.mark.parametrize("status,said", [
    (icmp.ERROR_NETWORK_UNREACHABLE, "no route to the network"),     # Windows, Icmp6SendEcho2
    (icmp.IP_DEST_NET_UNREACHABLE, "net unreachable"),               # Linux, sendto ENETUNREACH
])
def test_no_ipv6_route_from_here_is_held_not_loss(status, said):
    path, sim = _healthy()
    before = _sent(sim)
    path.cut_off = status
    sim.rounds(60)
    assert not sim.alerting() and sim.events("alert") == []
    assert sim.events("warn") == [f"This computer's network is down ({said}). "
                                  f"Alerts for {TARGET6} are held until it's back."]
    assert _sent(sim) == before
    path.cut_off = None
    sim.rounds(5)
    assert sim.events("info", "This computer's network is back")
    assert sim.m.snapshot()[0][-1].address == TARGET6


def test_an_unreachable_from_this_computer_s_own_ipv6_address_is_held():
    """::1 stands in for this computer's own address: the stack is asked
    whether it holds it, as for IPv4."""
    path, sim = _healthy()
    sim.m._local_ip = "2001:db8::5"
    path.cut_off, path.cut_off_by = icmp.IP_DEST_HOST_UNREACHABLE, "::1"
    sim.rounds(30)
    assert sim.events("alert") == []
    assert sim.events("warn", "This computer's network is down (this computer reports host unreachable)")


def test_an_ipv6_router_s_unreachable_is_not_this_computer():
    path, sim = _healthy()
    path.down, path.unreachable_from = True, 3
    sim.rounds(40)
    assert sim.events("warn", "network is down") == []
    assert sim.events(containing="2001:db8:ffff::3"), "the router that said so is named"


def test_an_ipv6_reroute_is_seen_once(monkeypatch):
    path, sim = _healthy()
    monkeypatch.setattr(sim_network, "router",
                        lambda ttl: "2001:db8:eeee::2" if ttl == 2 else f"2001:db8:ffff::{ttl}")
    sim.rounds(10)
    route = sim.events("route")
    assert len(route) == 1 and "2001:db8:eeee::2" in route[0], route
