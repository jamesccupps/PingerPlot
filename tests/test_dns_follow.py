"""A hostname target is looked up again every few minutes and followed when
it moves: the Microsoft-style "the service sent me to another front end"."""
import time
from concurrent.futures import ThreadPoolExecutor

from pingerplot import icmp, monitor as monitor_mod
from pingerplot.history import Reader, Recorder
from pingerplot.monitor import Monitor

OLD, NEW, OTHER = "203.0.113.9", "203.0.113.20", "203.0.113.30"
ROUTER = "198.51.100.1"


def _monitor(monkeypatch, target="svc.example.com", recorder=None):
    m = Monitor(recorder=recorder)
    m.target_input = target
    m.target_ip = OLD
    m.running = True
    m._generation = 1
    m.reached_target = True
    m.max_hops = 8
    m._dns_pool = ThreadPoolExecutor(1)
    m._ensure_pools()           # a followed move is traced in waves, through the probe pool
    monkeypatch.setattr(m, "_maybe_resolve", lambda *a: None)
    if recorder is not None:
        m._rec_runs[1] = recorder.begin_run(target, "icmp", None, {})
        recorder.set_target_ip(m._rec_runs[1], OLD)
    return m


def _lookup(m, route_len=3):
    """Run one re-check to completion, as the worker's loop would."""
    m._dns_next = 0.0
    route_len = m._check_dns(route_len, gen=1)          # submits the lookup
    deadline = time.monotonic() + 5
    while m._dns_check is not None and not m._dns_check.done() and time.monotonic() < deadline:
        time.sleep(0.01)
    return m._check_dns(route_len, gen=1)               # acts on the answer


def _events(m):
    return [(e.kind, e.text) for e in m.events_after(-1)[0]]


def _route_to(addr):
    def probe(ttl, ip_ttl=None):
        if ttl == 2:
            return icmp.PingResult(icmp.IP_SUCCESS, 9.0, addr, True)
        return icmp.PingResult(icmp.IP_TTL_EXPIRED_TRANSIT, 5.0, ROUTER, False)
    return probe


def test_round_robin_rotation_is_not_a_move(monkeypatch):
    m = _monitor(monkeypatch)
    monkeypatch.setattr(monitor_mod, "_addresses_of", lambda name, *_: [OTHER, OLD])
    assert _lookup(m) == 3
    assert m.target_ip == OLD and _events(m) == []
    m.shutdown()


def _hops(m, answering):
    """Three hops, the destination last: answering, or gone quiet after it had been."""
    with m._lock:
        for ttl in (1, 2):
            m._ensure_hop(ttl).record(5.0, ROUTER, icmp.IP_TTL_EXPIRED_TRANSIT)
        dest = m._ensure_hop(3)
        for _ in range(5):
            dest.record(9.0, OLD, icmp.IP_SUCCESS)
        if not answering:
            for _ in range(3):
                dest.record(None, None, icmp.IP_REQ_TIMED_OUT)


def test_a_move_is_logged_followed_and_recorded_as_a_new_run(tmp_path, monkeypatch):
    rec = Recorder(tmp_path).start()
    m = _monitor(monkeypatch, recorder=rec)
    _hops(m, answering=False)       # the old address has stopped answering
    monkeypatch.setattr(monitor_mod, "_addresses_of", lambda name, *_: [NEW, OTHER])
    monkeypatch.setattr(m, "_do_probe", _route_to(NEW))

    route_len = _lookup(m)

    assert m.target_ip == NEW and route_len == 2
    assert m._hops[-1].address == NEW, "the route to the new address was traced"
    (kind, text), = _events(m)
    assert kind == "route"
    assert text == f"svc.example.com now resolves to {NEW}, {OTHER} (was {OLD}); following it to {NEW}"
    rec.end_run(m._rec_runs[1])
    m.shutdown()
    rec.close()
    runs = Reader(tmp_path).runs("svc.example.com")
    assert [r["target_ip"] for r in runs] == [OLD, NEW]
    assert all(r["ended"] is not None for r in runs)


def test_a_failing_lookup_warns_once_and_says_when_it_recovers(monkeypatch):
    m = _monitor(monkeypatch)

    def fails(name, *_):
        raise OSError(11002, "temporary failure in name resolution")
    monkeypatch.setattr(monitor_mod, "_addresses_of", fails)
    for _ in range(3):
        assert _lookup(m) == 3
    monkeypatch.setattr(monitor_mod, "_addresses_of", lambda name, *_: [OLD])
    _lookup(m)
    kinds = [k for k, _ in _events(m)]
    m.shutdown()
    assert kinds == ["warn", "info"]
    assert m.target_ip == OLD


def test_an_address_target_is_never_looked_up(monkeypatch):
    m = _monitor(monkeypatch, target=OLD)
    monkeypatch.setattr(monitor_mod, "_addresses_of",
                        lambda name, *_: (_ for _ in ()).throw(AssertionError("looked up")))
    assert _lookup(m) == 3
    m.shutdown()


def test_the_first_recheck_waits_its_interval():
    m = Monitor()
    m._run = lambda gen: None
    m.start("svc.example.com", final_hop_only=True)
    try:
        assert m._dns_next - time.monotonic() > monitor_mod.DNS_RECHECK_S - 5
    finally:
        m.shutdown()


def test_a_pooled_name_is_not_followed_while_its_address_answers(monkeypatch):
    # Big services answer with a few addresses from a larger pool, a
    # different few each time. Following each was a restart every few
    # minutes: 8 in 69 minutes for one real name.
    m = _monitor(monkeypatch)
    _hops(m, answering=True)
    answers = iter([[NEW, OTHER], [OTHER], [NEW]])
    monkeypatch.setattr(monitor_mod, "_addresses_of", lambda name, *_: next(answers))
    for _ in range(3):
        assert _lookup(m) == 3
    assert m.target_ip == OLD and len(m._hops) == 3, "nothing was reset"
    assert _events(m) == [("info", f"svc.example.com now resolves to {NEW}, {OTHER}; "
                                   f"staying with {OLD} while it answers")], "said once"
    m.shutdown()


def test_it_is_followed_after_an_hour_out_of_the_answers(monkeypatch):
    m = _monitor(monkeypatch)
    _hops(m, answering=True)
    monkeypatch.setattr(monitor_mod, "_addresses_of", lambda name, *_: [NEW])
    monkeypatch.setattr(m, "_do_probe", _route_to(NEW))
    assert _lookup(m) == 3 and m.target_ip == OLD
    m._dns_absent_since -= monitor_mod.DNS_FOLLOW_AFTER_S     # an hour of lookups without it
    assert _lookup(m) == 2 and m.target_ip == NEW
    m.shutdown()


def test_an_address_that_comes_back_into_the_answers_restarts_the_hour(monkeypatch):
    m = _monitor(monkeypatch)
    _hops(m, answering=True)
    answers = iter([[NEW], [NEW, OLD], [NEW]])
    monkeypatch.setattr(monitor_mod, "_addresses_of", lambda name, *_: next(answers))
    _lookup(m)
    first = m._dns_absent_since
    _lookup(m)
    assert m._dns_absent_since is None
    _lookup(m)
    assert m._dns_absent_since is not None and m._dns_absent_since >= first and m.target_ip == OLD
    m.shutdown()
