"""Routers' names are looked up once and remembered, for every target.

A hop forgot its router's name whenever the responder changed. On a hop that
takes turns between two routers that was a lookup every round, forever, with
the name missing most of the time; a lookup that failed once was "no name"
for good; and a name that couldn't be decoded left the hop marked as
resolving for the life of the run.
"""
import socket
import time
from concurrent.futures import ThreadPoolExecutor

from pingerplot import icmp, monitor as monitor_mod
from pingerplot.monitor import Monitor

A, B = "198.51.100.1", "198.51.100.2"


def _monitor():
    m = Monitor()
    m._generation, m.running = 1, True
    m._dns_pool = ThreadPoolExecutor(2)
    return m


def _answer(m, address):
    m._apply_probe(1, icmp.PingResult(icmp.IP_TTL_EXPIRED_TRANSIT, 5.0, address, False), 1)


def _settle(m):
    end = time.monotonic() + 5
    while time.monotonic() < end and any(h.resolving for h in m._hops):
        time.sleep(0.005)


def _resolver(monkeypatch, table):
    calls = []

    def lookup(address):
        calls.append(address)
        result = table[address]
        if isinstance(result, Exception):
            raise result
        return (result, [], [])
    monkeypatch.setattr(monitor_mod.socket, "gethostbyaddr", lookup)
    return calls


def test_a_hop_taking_turns_between_two_routers_looks_each_up_once(monkeypatch):
    calls = _resolver(monkeypatch, {A: "one.example.net", B: "two.example.net"})
    m = _monitor()
    try:
        for i in range(40):
            _answer(m, A if i % 2 == 0 else B)
            _settle(m)
            if i >= 2:
                want = "one.example.net" if i % 2 == 0 else "two.example.net"
                assert m._hops[0].hostname == want, f"round {i}: the name was missing again"
        assert sorted(calls) == [A, B]
    finally:
        m.shutdown()


def test_two_targets_share_what_one_of_them_looked_up(monkeypatch):
    calls = _resolver(monkeypatch, {A: "one.example.net"})
    first, second = _monitor(), _monitor()
    try:
        _answer(first, A)
        _settle(first)
        _answer(second, A)
        assert second._hops[0].hostname == "one.example.net" and calls == [A]
    finally:
        first.shutdown()
        second.shutdown()


def test_a_failed_lookup_is_asked_again_later(monkeypatch):
    table = {A: socket.herror(2, "Host name lookup failure")}
    calls = _resolver(monkeypatch, table)
    m = _monitor()
    try:
        _answer(m, A)
        _settle(m)
        assert m._hops[0].hostname == ""
        _answer(m, A)
        _settle(m)
        assert calls == [A], "not on every probe"
        table[A] = "one.example.net"                 # DNS is up now
        monkeypatch.setattr(monitor_mod.NAMES, "RETRY_S", 0.0)
        monitor_mod.NAMES.put(A, "", False)          # ...and ten minutes have passed
        _answer(m, A)
        _settle(m)
        assert m._hops[0].hostname == "one.example.net" and calls == [A, A]
    finally:
        m.shutdown()


def test_a_name_that_cannot_be_decoded_does_not_leave_the_hop_resolving(monkeypatch):
    _resolver(monkeypatch, {A: UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")})
    m = _monitor()
    try:
        _answer(m, A)
        _settle(m)
        assert m._hops[0].resolving is False and m._hops[0].hostname == ""
    finally:
        m.shutdown()
