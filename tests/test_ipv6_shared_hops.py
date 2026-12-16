"""Shared hops (sharedhops) with IPv6 targets.

A shared hop's key starts with this computer's address toward the target
(Monitor._local_ip), which _start_up sets in every mode, ICMP included, from
tcpudp.local_ip_for: of the target's own IP version. So an IPv6 target's key
holds an IPv6 address, and an IPv6 target never shares a probe with an IPv4
one, even where both paths were written with the same router addresses
(they can't really be: a router answers an IPv6 probe from an IPv6 address).
"""
import socket

import pytest

from pingerplot import tcpudp
from pingerplot.monitor import Monitor
from sim_network import MultiSim, SimNetwork, router

V4_HERE, V6_HERE = "192.0.2.10", "2001:db8::10"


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


@pytest.mark.skipif(not _v6_loopback(), reason="no IPv6 loopback here")
def test_an_icmp_target_s_own_address_is_of_its_ip_version(monkeypatch):
    """Live: the route table's answer for ::1, asked without sending."""
    m = Monitor()
    m.target_input, m.packet_type = "::1", "icmp"
    m.running, m._generation = True, 1
    monkeypatch.setattr(m, "_set_status", lambda text, gen=None: None)
    monkeypatch.setattr(m, "_trace", lambda gen: 1)
    assert m._start_up(1) == 1
    assert m._local_ip == "::1"


def _mixed(net, v6_targets, same_routers):
    """Add IPv6 targets to ``net``: behind IPv6 routers, or (``same_routers``)
    behind the very router addresses the IPv4 targets go through."""
    for i, target in enumerate(v6_targets):
        shared = ([router(t) for t in range(1, 5)] if same_routers
                  else [f"2001:db8:ffff::{t}" for t in range(1, 5)])
        net.paths[target] = shared + [f"2001:db8:{i + 1}::{j}" for j in range(1, 4)]


def _run(same_routers):
    net = SimNetwork(4, shared=4, own=3)
    v4 = list(net.targets)
    v6 = [f"2001:db8::{i:x}" for i in range(0xa, 0xe)]
    _mixed(net, v6, same_routers)
    sim = MultiSim(net, interval=2.5)
    for t in sim.targets:
        # As _start_up leaves it: tcpudp.local_ip_for(target_ip).
        t.m._local_ip = V6_HERE if ":" in t.m.target_ip else V4_HERE
    sim.run(120)
    return sim, set(v4), set(v6)


@pytest.mark.parametrize("same_routers", [False, True])
def test_an_ipv6_target_never_shares_with_an_ipv4_one(same_routers):
    sim, v4, v6 = _run(same_routers)
    try:
        for t in sim.targets:
            family = v6 if t.m.target_ip in v6 else v4
            shared = t.m.shared_hops()
            assert shared, "each family still shares among itself"
            assert set(shared.values()) == {len(family)}, (t.m.target_ip, shared)
            key = t.m._share_keys[1]
            assert key[1] == (V6_HERE if family is v6 else V4_HERE)
    finally:
        sim.shutdown()


def test_without_its_own_address_in_the_key_the_families_would_share():
    """Guards the guard: the same run with one address for both families
    shares across them, so the test above is testing the key."""
    net = SimNetwork(4, shared=4, own=3)
    v6 = [f"2001:db8::{i:x}" for i in range(0xa, 0xe)]
    _mixed(net, v6, same_routers=True)
    sim = MultiSim(net, interval=2.5)
    try:
        sim.run(120)
        assert set(sim.targets[0].m.shared_hops().values()) == {8}
    finally:
        sim.shutdown()


def test_local_ip_for_answers_in_the_target_s_version(monkeypatch):
    """What _start_up asks: an IPv6 socket for an IPv6 target."""
    families = []

    class Probe:
        def __init__(self, family, kind):
            families.append(family)

        def connect(self, addr):
            pass

        def getsockname(self):
            return (V6_HERE, 1, 0, 0) if families[-1] == socket.AF_INET6 else (V4_HERE, 1)

        def close(self):
            pass
    monkeypatch.setattr(tcpudp.socket, "socket", Probe)
    assert tcpudp.local_ip_for("2001:db8::9") == V6_HERE
    assert tcpudp.local_ip_for("203.0.113.9") == V4_HERE
    assert families == [socket.AF_INET6, socket.AF_INET]
