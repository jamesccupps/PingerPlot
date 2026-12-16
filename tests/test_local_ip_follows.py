"""TCP/UDP modes: this computer's own address is asked for every round.

It was read once, when the target started. After a laptop moved from Wi-Fi to
a dock (or a VPN came up) every round bound an address the machine no longer
had: the capture socket failed, the round fell back to probing one hop at a
time, the routers read as 100% loss, and no event said anything had changed.
"""
from pingerplot import icmp, tcpudp
from pingerplot.monitor import Monitor

TARGET = "203.0.113.9"


def _monitor(monkeypatch, mode="udp", source_ip=""):
    m = Monitor()
    m.target_input = m.target_ip = TARGET
    m.packet_type, m.source_ip = mode, source_ip
    m.running, m._generation = True, 1
    m._local_ip = "192.0.2.10"
    used = []

    def probe_path(dest, ttls, timeout_ms, mode, port, local_ip, *a, **kw):
        used.append(local_ip)
        return {t: icmp.PingResult(icmp.IP_REQ_TIMED_OUT, None, None, False) for t in ttls}
    monkeypatch.setattr(tcpudp, "probe_path", probe_path)
    return m, used


def _events(m):
    return [(e.kind, e.text) for e in m.events_after(-1)[0]]


def test_a_changed_address_is_used_and_said_once(monkeypatch):
    m, used = _monitor(monkeypatch)
    now = ["192.0.2.10"]
    monkeypatch.setattr(tcpudp, "local_ip_for", lambda dest: now[0])
    m._gather_range(1, 3, 1)
    assert used == ["192.0.2.10"] and _events(m) == []
    now[0] = "198.51.100.44"            # docked: a different interface now leads there
    m._gather_range(1, 3, 1)
    m._gather_range(1, 3, 1)
    assert used == ["192.0.2.10", "198.51.100.44", "198.51.100.44"]
    assert _events(m) == [("info", f"This computer's address toward {TARGET} changed "
                                   "from 192.0.2.10 to 198.51.100.44; probing from 198.51.100.44")]


def test_a_chosen_source_address_is_never_replaced(monkeypatch):
    m, used = _monitor(monkeypatch, source_ip="192.0.2.10")
    monkeypatch.setattr(tcpudp, "local_ip_for",
                        lambda dest: (_ for _ in ()).throw(AssertionError("asked")))
    m._gather_range(1, 3, 1)
    assert used == ["192.0.2.10"] and _events(m) == []


def test_no_route_for_a_moment_keeps_the_address_it_had(monkeypatch):
    m, used = _monitor(monkeypatch, mode="tcp")

    def no_route(dest):
        raise OSError(10051, "Network is unreachable")
    monkeypatch.setattr(tcpudp, "local_ip_for", no_route)
    m._gather_range(1, 3, 1)
    assert used == ["192.0.2.10"] and _events(m) == []
