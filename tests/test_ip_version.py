"""Which address a target is probed at: the IP version option (review F12).

PingerPlot resolved names with gethostbyname, IPv4 only. Windows prefers
IPv6 for a name that has both when the computer has IPv6, so the traffic
being diagnosed could take the IPv6 path while PingerPlot measured the IPv4
one. Auto now takes the first address getaddrinfo gives for both families,
which is the system's own order (RFC 6724): where a program connecting to
the name goes. IPv4 or IPv6 asks for that family only. A typed address is
probed as typed. Following a name's moves stays within the family probed.

The resolver is faked; the live end-to-end runs go to ::1 only.
"""
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from pingerplot import headless, icmp, monitor as monitor_mod, tcpudp
from pingerplot.monitor import Monitor

V4, V4B = "203.0.113.9", "203.0.113.10"
V6, V6B = "2001:db8::9", "2001:db8::10"


def _gai(answers):
    """A getaddrinfo that answers like the system's: the family asked for,
    or both in the order given."""
    asked = []

    def getaddrinfo(name, port, family=0, kind=0, *a):
        asked.append(family)
        out = []
        for addr in answers:
            fam = socket.AF_INET6 if ":" in addr else socket.AF_INET
            if family in (0, fam):
                sa = (addr, 0, 0, 0) if fam == socket.AF_INET6 else (addr, 0)
                out.append((fam, socket.SOCK_STREAM, 6, "", sa))
        if not out:
            raise socket.gaierror(11004, "no address of that kind")
        return out
    return getaddrinfo, asked


def _monitor(target="dual.example.net", version="auto", source="", mode="icmp", final=False):
    m = Monitor()
    m.target_input, m.ip_version, m.source_ip = target, version, source
    m.packet_type, m.final_hop_only = mode, final
    return m


# --- the resolver's answer ---------------------------------------------------------------

def test_both_families_come_back_in_the_system_s_order(monkeypatch):
    gai, asked = _gai(["2001:DB8:0::9", V4, V6, V4B])
    monkeypatch.setattr(monitor_mod.socket, "getaddrinfo", gai)
    assert monitor_mod._addresses_of("dual.example.net") == [V6, V4, V4B]
    assert asked == [socket.AF_UNSPEC]


@pytest.mark.parametrize("version,family,expect", [
    ("auto", socket.AF_UNSPEC, V6),
    ("ipv4", socket.AF_INET, V4),
    ("ipv6", socket.AF_INET6, V6),
])
def test_the_setting_picks_the_family(monkeypatch, version, family, expect):
    gai, asked = _gai([V6, V4])
    monkeypatch.setattr(monitor_mod.socket, "getaddrinfo", gai)
    assert _monitor(version=version)._choose_address() == expect
    assert asked == [family], "an explicit family is asked for, not filtered out of both"


def test_auto_follows_the_system_when_it_prefers_ipv4(monkeypatch):
    gai, _asked = _gai([V4, V6])
    monkeypatch.setattr(monitor_mod.socket, "getaddrinfo", gai)
    assert _monitor()._choose_address() == V4


@pytest.mark.parametrize("source,family", [("2001:db8::5", socket.AF_INET6),
                                            ("192.0.2.5", socket.AF_INET)])
def test_auto_with_a_source_keeps_to_its_family(monkeypatch, source, family):
    gai, asked = _gai([V6, V4])
    monkeypatch.setattr(monitor_mod.socket, "getaddrinfo", gai)
    _monitor(source=source)._choose_address()
    assert asked == [family]


@pytest.mark.parametrize("typed,probed", [("2001:DB8::9", V6), (V4, V4), ("fe80::1%4", "fe80::1%4")])
def test_a_typed_address_is_probed_as_typed(monkeypatch, typed, probed):
    monkeypatch.setattr(monitor_mod, "_addresses_of",
                        lambda *a: (_ for _ in ()).throw(AssertionError("looked up")))
    for version in monitor_mod.IP_VERSIONS:
        assert _monitor(target=typed, version=version)._choose_address() == probed


# --- the option --------------------------------------------------------------------------

def _started(**kw):
    m = Monitor()
    m._run = lambda gen: None
    m.start("192.0.2.1", **kw)
    m.stop()
    m.shutdown()
    return m


@pytest.mark.parametrize("given,kept", [("auto", "auto"), ("", "auto"), ("IPv6", "ipv6"),
                                        (" ipv4 ", "ipv4"), ("6", "ipv6"), ("4", "ipv4")])
def test_the_option_is_kept_and_saved(given, kept):
    m = _started(ip_version=given)
    assert m.ip_version == kept and m.start_options()["ip_version"] == kept


def test_a_version_that_doesnt_exist_is_refused():
    with pytest.raises(ValueError, match="ip_version"):
        Monitor().start("192.0.2.1", ip_version="ipv5")


def test_the_default_is_auto():
    assert _started().ip_version == "auto"
    assert "ip_version" in monitor_mod.START_OPTION_KEYS


def test_the_headless_config_carries_it():
    _t, kw = headless._target_options({"ip_version": "ipv6"}, {"target": "example.net"})
    assert kw["ip_version"] == "ipv6"
    _t, kw = headless._target_options({}, {"target": "example.net", "ip_version": 4})
    assert kw["ip_version"] == "4"
    assert headless.SAMPLE_CONFIG["defaults"]["ip_version"] == "auto"
    _t, kw = headless._target_options({}, {"target": "example.net"})
    assert kw["ip_version"] == "auto"


def test_the_settings_form_shows_it_by_name(tk_root):
    from pingerplot.gui_settings import OptionVars
    ov = OptionVars(tk_root)
    assert ov["ip_version"].get() == "Auto" and ov.to_options()["ip_version"] == "auto"
    ov.load_options({"ip_version": "ipv6"})
    assert ov["ip_version"].get() == "IPv6" and ov.to_options()["ip_version"] == "ipv6"
    ov["ip_version"].set("something else")
    assert ov.to_options()["ip_version"] == "auto"


# --- starting --------------------------------------------------------------------------

def _start_up(m, monkeypatch):
    """_start_up as far as the source checks, with no probing."""
    m.running, m._generation = True, 1
    statuses = []
    monkeypatch.setattr(m, "_set_status", lambda text, gen=None: statuses.append(text))
    monkeypatch.setattr(m, "_trace", lambda gen: 3)
    monkeypatch.setattr(tcpudp, "local_ip_for", lambda ip: "2001:db8::10" if ":" in ip else "192.0.2.10")
    return m._start_up(1), statuses


def test_no_address_of_the_chosen_version_says_so(monkeypatch):
    gai, _asked = _gai([V4])
    monkeypatch.setattr(monitor_mod.socket, "getaddrinfo", gai)
    m = _monitor(version="ipv6")
    route_len, statuses = _start_up(m, monkeypatch)
    assert route_len == 0
    assert statuses[-1].startswith("Cannot resolve 'dual.example.net' to an IPv6 address: ")


def test_an_ipv6_address_is_probed(monkeypatch):
    gai, _asked = _gai([V6, V4])
    monkeypatch.setattr(monitor_mod.socket, "getaddrinfo", gai)
    m = _monitor()
    assert _start_up(m, monkeypatch)[0] == 3
    assert m.target_ip == V6 and m._local_ip == "2001:db8::10"


def test_a_source_of_the_other_version_is_refused_with_the_reason(monkeypatch):
    monkeypatch.setattr(tcpudp, "source_problem", lambda ip: None)
    m = _monitor(target=V4, source="2001:db8::5")
    route_len, statuses = _start_up(m, monkeypatch)
    assert route_len == 0 and not m._can_retry
    assert statuses[-1] == ("Source and target IP versions differ: 2001:db8::5 is IPv6 and "
                            f"{V4} is IPv4. Choose a source address of the same version, or "
                            "leave it blank.")


def test_following_a_name_stays_within_the_family_probed(monkeypatch):
    asked = []

    def addresses(name, family=socket.AF_UNSPEC):
        asked.append(family)
        return [V6B, V6] if family == socket.AF_INET6 else [V4]
    monkeypatch.setattr(monitor_mod, "_addresses_of", addresses)
    m = Monitor()
    m.target_input, m.target_ip = "dual.example.net", V6
    m.running, m._generation = True, 1
    m._dns_pool = ThreadPoolExecutor(1)
    try:
        m._dns_next = 0.0
        m._check_dns(3, gen=1)
        deadline = time.monotonic() + 5
        while not m._dns_check.done() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert m._check_dns(3, gen=1) == 3
        assert asked == [socket.AF_INET6]
        assert m.target_ip == V6 and m.events_after(-1)[0] == [], "its IPv4 address isn't a move"
    finally:
        m._dns_pool.shutdown()


# --- the whole engine, live on ::1 -------------------------------------------------------

def _v6_loopback_answers() -> bool:
    if not icmp.is_available():
        return False
    try:
        return icmp.ping("::1", 64, 1000).reached
    except OSError:
        return False


LIVE6 = pytest.mark.skipif(not _v6_loopback_answers(), reason="no ICMPv6 to ::1 here")


def _wait(m, cond, seconds=10.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if cond():
            return True
        time.sleep(0.05)
    return False


@LIVE6
def test_a_trace_to_ipv6_loopback(monkeypatch):
    m = Monitor()
    try:
        m.start("::1", interval=0.25, timeout_ms=500, max_hops=4, resolve_names=False)
        assert _wait(m, lambda: m.route_len == 1 and m.snapshot()[0] and m.snapshot()[0][0].sent >= 2), m.status
        views = m.snapshot()[0]
        assert m.target_ip == "::1" and views[0].address == "::1" and views[0].received >= 1
        assert m.reached_target
    finally:
        m.shutdown()


@pytest.mark.skipif(not _v6_loopback_answers(), reason="no ICMPv6 to ::1 here")
def test_tcp_to_an_ipv6_loopback_listener(monkeypatch):
    srv = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
    srv.bind(("::1", 0))
    srv.listen(16)
    port = srv.getsockname()[1]
    stop = threading.Event()

    def accept():
        srv.settimeout(0.1)
        while not stop.is_set():
            try:
                conn, _ = srv.accept()
                conn.close()
            except OSError:
                pass
    threading.Thread(target=accept, daemon=True).start()
    m = Monitor()
    try:
        m.start("::1", interval=0.25, timeout_ms=3000, packet_type="tcp", port=port,
                final_hop_only=True, resolve_names=False)
        assert _wait(m, lambda: m.snapshot()[0] and m.snapshot()[0][0].received >= 2), m.status
        assert m.snapshot()[0][0].address == "::1"
    finally:
        m.shutdown()
        stop.set()
        srv.close()
