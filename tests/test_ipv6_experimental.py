"""IPv6 ships as experimental (1.9.0): its traces were checked against this
computer's own address and fakes, never across real routers. A run over
IPv6 says so once in Events, where the results are read; an IPv4 run, and
an IPv6 one refused before it measured anything, don't."""
import pytest

from pingerplot import tcpudp
from pingerplot.monitor import V6_EXPERIMENTAL, Monitor


def _events(monkeypatch, target, mode="icmp", final=False, starts=1):
    monkeypatch.setattr(tcpudp, "local_ip_for", lambda ip: "2001:db8::10" if ":" in ip else "192.0.2.10")
    m = Monitor()
    m.target_input, m.packet_type, m.final_hop_only = target, mode, final
    m.running, m._generation = True, 1
    monkeypatch.setattr(m, "_set_status", lambda text, gen=None: None)
    monkeypatch.setattr(m, "_trace", lambda gen: 3)
    for _ in range(starts):
        m._start_up(1)
    return [e.text for e in m.events_after(-1)[0]]


@pytest.mark.parametrize("mode,final", [("icmp", False), ("icmp", True), ("tcp", True)])
def test_a_run_over_ipv6_says_it_is_experimental(monkeypatch, mode, final):
    assert _events(monkeypatch, "2001:db8::9", mode, final) == [V6_EXPERIMENTAL]


def test_once_a_run_however_many_tries_it_takes_to_start(monkeypatch):
    assert _events(monkeypatch, "2001:db8::9", starts=3) == [V6_EXPERIMENTAL]


@pytest.mark.parametrize("mode,final", [("icmp", False), ("tcp", True)])
def test_an_ipv4_run_does_not(monkeypatch, mode, final):
    assert _events(monkeypatch, "192.0.2.9", mode, final) == []


def test_the_note_says_how_to_check_a_trace():
    assert "experimental" in V6_EXPERIMENTAL and "tracert -6" in V6_EXPERIMENTAL
