"""The packet size over IPv6: at most 1452 bytes of payload.

The Settings field allows 1472, the most an IPv4 ICMP probe carries over a
1500-byte link in one packet (20-byte header, 8 of ICMP). IPv6's header is
40 bytes, so 1452 is its most, and IPv6 routers never fragment. An IPv6
target in ICMP mode is lowered to it and says so in Events, as the TCP
timeout's floor does. TCP sends no payload; UDP isn't sent over IPv6.
"""
import pytest

from pingerplot import icmp, tcpudp
from pingerplot.monitor import MAX_PAYLOAD_V6, V6_EXPERIMENTAL, Monitor


def _start_up(monkeypatch, target, size, mode="icmp", final=False):
    m = Monitor()
    m.target_input, m.packet_type, m.final_hop_only = target, mode, final
    m.packet_size = size
    m._payload = b"x" * size
    m.running, m._generation = True, 1
    monkeypatch.setattr(m, "_set_status", lambda text, gen=None: None)
    monkeypatch.setattr(m, "_trace", lambda gen: 3)
    monkeypatch.setattr(tcpudp, "local_ip_for", lambda ip: "2001:db8::10" if ":" in ip else "192.0.2.10")
    assert m._start_up(1)
    # Every IPv6 run says it's experimental (test_ipv6_experimental.py).
    return m, [(e.kind, e.text) for e in m.events_after(-1)[0] if e.text != V6_EXPERIMENTAL]


def test_an_ipv6_target_is_lowered_to_1452_and_says_so(monkeypatch):
    m, events = _start_up(monkeypatch, "2001:db8::9", 1472)
    assert MAX_PAYLOAD_V6 == 1500 - 40 - 8
    assert m.packet_size == 1452 and len(m._payload) == 1452
    assert events == [("info", "packet size lowered 1472 -> 1452 bytes: over IPv6 that is the most a "
                               "1500-byte link carries in one packet (40-byte header, 8 of ICMPv6), and "
                               "IPv6 routers never fragment")]
    assert m.size_note == events[0][1]


@pytest.mark.parametrize("target,size", [("2001:db8::9", 1452), ("2001:db8::9", 64), ("192.0.2.9", 1472)])
def test_what_fits_is_left_alone(monkeypatch, target, size):
    m, events = _start_up(monkeypatch, target, size)
    assert m.packet_size == size and len(m._payload) == size and events == [] and m.size_note == ""


def test_tcp_over_ipv6_is_unaffected(monkeypatch):
    m, events = _start_up(monkeypatch, "2001:db8::9", 1472, mode="tcp", final=True)
    assert m.packet_size == 1472 and events == []


def test_a_tcp_probe_sends_no_payload(monkeypatch):
    """Why TCP is left alone: the probe is a connect(), nothing more."""
    calls = []

    class Recorder:
        def __init__(self, family, kind):
            self.family = family

        def __getattr__(self, name):
            def record(*a, **k):
                calls.append(name)
                if name == "getsockopt" and len(a) == 3:
                    return bytes(a[2])          # TCP_INFO on Linux, as a real socket gives it
                return {"getsockname": ("2001:db8::10", 40000, 0, 0), "connect_ex": 0,
                        "getsockopt": 0, "fileno": -1}.get(name)
            return record
    monkeypatch.setattr(tcpudp.socket, "socket", Recorder)
    monkeypatch.setattr(tcpudp, "_one_syn", lambda sock, timeout_ms: True)
    monkeypatch.setattr(tcpudp.select, "select", lambda r, w, x, t: ([], w, []))
    r = tcpudp.probe("2001:db8::9", 64, 500, "tcp", 443, "2001:db8::10", payload=b"x" * 1472)
    assert r.reached and "connect_ex" in calls
    assert not {"send", "sendto", "sendall", "sendmsg"} & set(calls)


def _v6_loopback_answers() -> bool:
    try:
        return icmp.is_available() and icmp.ping("::1", 64, 1000).reached
    except OSError:
        return False


@pytest.mark.skipif(not _v6_loopback_answers(), reason="no ICMPv6 to ::1 here")
def test_the_largest_ipv6_probe_goes_out_whole():
    r = icmp.ping("::1", 64, 2000, payload=b"x" * MAX_PAYLOAD_V6)
    assert r.reached
