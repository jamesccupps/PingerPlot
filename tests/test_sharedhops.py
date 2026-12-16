"""The shared-hop broker on its own (sharedhops.SharedHops): who probes, who
waits, who takes a result, and what is never shared. The monitors that use it
are in test_sim_shared_hops.py."""
import threading
import time

import pytest

from pingerplot import icmp, sharedhops
from pingerplot.sharedhops import SharedHops

GATEWAY = "198.51.100.1"
KEY = ("", "192.0.2.10", 32, 0, 1000, 1, (GATEWAY,))
LOST = icmp.PingResult(icmp.IP_REQ_TIMED_OUT, None, None, False)


def hop(address=GATEWAY, rtt=3.0):
    return icmp.PingResult(icmp.IP_TTL_EXPIRED_TRANSIT, rtt, address, False)


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class Sender:
    """A probe that counts how often it was sent."""

    def __init__(self, result=None, wait=None, started=None):
        self.result = result or hop()
        self.calls = 0
        self.wait, self.started = wait, started

    def __call__(self):
        self.calls += 1
        if self.started is not None:
            self.started.set()
        if self.wait is not None:
            assert self.wait.wait(10)
        return self.result


def ask(broker, member, send, key=KEY, address=GATEWAY, interval=2.5, own=False, timeout_s=1.0):
    return broker.probe(member, key, address, send, max_age=sharedhops.FRESH * interval,
                        timeout_s=timeout_s, own=own)


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def broker(clock):
    return SharedHops(clock=clock, wall=lambda: 5000.0 + clock.t)


def test_one_probe_serves_every_target_within_its_interval(broker, clock):
    a, b, c = (broker.register(1, 2.5, 1.0) for _ in range(3))
    sa, sb, sc = Sender(hop(rtt=4.0)), Sender(), Sender()
    assert ask(broker, a, sa) == (hop(rtt=4.0), None), "its own probe"
    clock.t += 1.0
    assert ask(broker, b, sb) == (hop(rtt=4.0), 6000.0), "a's, stamped when a sent it"
    assert ask(broker, c, sc) == (hop(rtt=4.0), 6000.0)
    assert (sa.calls, sb.calls, sc.calls) == (1, 0, 0)
    assert broker.sharers(KEY) == 3


def test_a_target_never_takes_the_same_result_twice(broker, clock):
    a, b = broker.register(1, 2.5, 1.0), broker.register(1, 2.5, 1.0)
    ask(broker, a, Sender())
    send = Sender()
    ask(broker, b, send)
    ask(broker, b, send)
    assert send.calls == 1, "the second time, b probes it itself"
    clock.t += 0.1
    assert ask(broker, a, Sender()) == (hop(), 6000.0), "and a takes b's"


def test_a_result_is_fresh_for_most_of_the_takers_own_interval(broker, clock):
    fast = broker.register(1, 1.0, 1.0)
    slow = broker.register(1, 10.0, 1.0)
    other = broker.register(1, 2.5, 1.0)
    ask(broker, fast, Sender(), interval=1.0)
    clock.t += 8.0
    slow_send, other_send = Sender(), Sender()
    ask(broker, slow, slow_send, interval=10.0)
    assert slow_send.calls == 0, "8 s old is fresh for a target probing every 10 s"
    ask(broker, other, other_send, interval=2.5)
    assert other_send.calls == 1, "but not for one probing every 2.5 s"
    clock.t += 2.25
    late = broker.register(1, 2.5, 1.0)
    assert ask(broker, late, Sender(), interval=2.5)[1] is not None, "0.9 of 2.5 s: still fresh"
    clock.t += 0.01
    late2, send = broker.register(1, 2.5, 1.0), Sender()
    ask(broker, late2, send, interval=2.5)
    assert send.calls == 1


@pytest.mark.parametrize("result, taken", [
    (hop(), True),
    (LOST, True),                                       # a loss for everyone who takes it
    (hop("198.51.100.77"), False),                      # the leader's path moved
    (icmp.PingResult(icmp.IP_DEST_HOST_UNREACHABLE, None, "198.51.100.1", False), False),
    (icmp.PingResult(icmp.IP_GENERAL_FAILURE, None, None, False), False),    # not sent
    (icmp.PingResult(icmp.ERROR_NETWORK_UNREACHABLE, None, None, False), False),
    (icmp.PingResult(icmp.IP_SUCCESS, 2.0, GATEWAY, True), False),           # the leader's destination
])
def test_only_the_routers_own_answer_or_none_is_taken(broker, clock, result, taken):
    a, b = broker.register(1, 2.5, 1.0), broker.register(1, 2.5, 1.0)
    ask(broker, a, Sender(result))
    mine = Sender(hop(rtt=9.0))
    got = ask(broker, b, mine)
    if taken:
        assert got == (result, 6000.0) and mine.calls == 0
    else:
        assert got == (hop(rtt=9.0), None) and mine.calls == 1, "b probes the hop itself"


def test_a_probe_a_target_sent_itself_is_offered_to_the_others(broker, clock):
    a, b = broker.register(1, 2.5, 1.0), broker.register(1, 2.5, 1.0)
    send = Sender()
    assert ask(broker, a, send, own=True) == (hop(), None)
    assert ask(broker, a, send, own=True) == (hop(), None), "the self check always probes"
    assert send.calls == 2
    assert ask(broker, b, Sender()) == (hop(), 6000.0)


def test_a_targets_own_probe_does_not_replace_a_fresh_answer(broker, clock):
    # Sent beside the probe for everyone, a target's own check finds a
    # rate-limited gateway's replies used up: that loss must not become
    # every target's.
    a, b, c, d = (broker.register(1, 2.5, 1.0) for _ in range(4))
    ask(broker, a, Sender())
    clock.t += 0.1
    assert ask(broker, b, Sender(LOST), own=True) == (LOST, None)
    assert ask(broker, c, Sender()) == (hop(), 6000.0), "a's answer"
    clock.t += 2.3                              # a's is too old now
    ask(broker, b, Sender(LOST), own=True)
    assert ask(broker, d, Sender()) == (LOST, 6002.4), "b's loss, then: the latest there is"


def test_a_monitor_that_left_shares_nothing(broker, clock):
    a, b = broker.register(1, 2.5, 1.0), broker.register(1, 2.5, 1.0)
    broker.unregister(a)
    send = Sender()
    ask(broker, a, send)
    ask(broker, a, send)
    assert send.calls == 2
    other = Sender()
    ask(broker, b, other)
    assert other.calls == 1, "nothing a sent after leaving was offered"
    assert broker.sharers(KEY) == 1


@pytest.mark.parametrize("n", [1, 3, 10, 12, 25, 40])
def test_own_checks_take_turns_evenly_over_a_period_of_ten_rounds_or_one_per_target(broker, n):
    members = [broker.register(1, 2.5, 1.0) for _ in range(n)]
    for m in members:
        ask(broker, m, Sender())
    turns = [broker.turn(m, KEY) for m in members]
    every = max(10, n)
    assert {p for p, _slot in turns} == {every} and every == sharedhops.period(n)
    slots = sorted(slot for _p, slot in turns)
    if n >= 10:
        assert slots == list(range(n)), "one own check a round"
    else:
        assert len(set(slots)) == n and min(b - a for a, b in zip(slots, slots[1:] + [every])) >= every // n


def test_a_target_not_sharing_yet_counts_itself(broker):
    a = broker.register(1, 2.5, 1.0)
    assert broker.turn(a, KEY) == (10, 0)


def test_the_gap_between_own_checks_is_the_period_and_never_more(broker, clock):
    # Targets come and go: an own check is exactly the period after the one
    # before while the period stays, and never more than the longest period
    # in force between the two when it changes.
    members = [broker.register(1, 2.5, 1.0) for _ in range(20)]
    me = members[7]
    own, periods, last = [], {}, 0
    for r in range(1, 400):
        if r == 150:
            for m in members[:7] + members[12:]:    # 15 of the 20 leave
                broker.unregister(m)
        if r == 250:
            members += [broker.register(1, 2.5, 1.0) for _ in range(30)]
        for m in [m for m in members if m in broker._members]:
            ask(broker, m, Sender())
        every, slot = broker.turn(me, KEY)
        periods[r] = every
        if sharedhops.due(r, last, every, slot):
            own.append(r)
            last = r
        clock.t += 2.5
    gaps = list(zip(own, own[1:]))
    assert all(b - a <= max(periods[r] for r in range(a + 1, b + 1)) for a, b in gaps)
    assert [periods[r] for r in (100, 200, 350)] == [20, 10, 35]
    for lo, hi, every in ((20, 140, 20), (160, 240, 10), (290, 390, 35)):
        steady = {b - a for a, b in gaps if lo < a and b < hi}
        assert steady == {every}, (lo, hi, steady)


def test_sharers_are_the_monitors_that_used_the_hop_lately(broker, clock):
    a, b = broker.register(1, 2.5, 1.0), broker.register(1, 2.5, 1.0)
    ask(broker, a, Sender())
    ask(broker, b, Sender())
    assert broker.sharers(KEY) == 2
    clock.t += 5.0
    ask(broker, a, Sender())
    clock.t += 3.0
    assert broker.sharers(KEY) == 1, "b hasn't asked for 8 s: two of its rounds"
    assert broker.sharers(("another",)) == 0


def test_keys_nobody_uses_are_forgotten(broker, clock):
    a = broker.register(1, 2.5, 1.0)
    for ttl in range(1, 30):
        ask(broker, a, Sender(), key=("old", ttl))
    clock.t += sharedhops.FORGET_S + 1
    ask(broker, a, Sender())
    assert set(broker._entries) == {KEY} and set(broker._used) == {KEY}


# --- on real threads ------------------------------------------------------------------

def _in_thread(fn):
    out = {}

    def run():
        out["t0"] = time.monotonic()
        out["value"] = fn()
        out["t1"] = time.monotonic()
    th = threading.Thread(target=run, daemon=True)
    th.start()
    return th, out


def _waiting(broker, member):
    """Until ``member`` is waiting on the key's probe in flight."""
    for _ in range(1000):
        with broker._lock:
            entry = broker._entries.get(KEY)
            if entry is not None and member in entry.users and entry.leader is not member:
                return
        time.sleep(0.005)
    raise AssertionError("never waited")


def test_a_target_waits_for_the_probe_in_flight():
    broker = SharedHops()
    a, b = broker.register(1, 2.5, 1.0), broker.register(1, 2.5, 1.0)
    release, started = threading.Event(), threading.Event()
    lead = Sender(hop(rtt=7.0), wait=release, started=started)
    ta, _ = _in_thread(lambda: ask(broker, a, lead))
    assert started.wait(5)
    mine = Sender()
    tb, out = _in_thread(lambda: ask(broker, b, mine))
    _waiting(broker, b)
    release.set()
    ta.join(5)
    tb.join(5)
    assert out["value"][0] == hop(rtt=7.0) and mine.calls == 0 and lead.calls == 1


def test_a_stopped_leader_releases_its_followers_at_once(clock):
    # On a clock that doesn't move while it happens: Windows' monotonic clock
    # moves in 15.6 ms steps before Python 3.13 (the release build's 3.12).
    broker = SharedHops(clock=clock)
    a, b = broker.register(1, 2.5, 1.0), broker.register(1, 2.5, 5.0)
    release, started = threading.Event(), threading.Event()
    lead = Sender(wait=release, started=started)
    ta, _ = _in_thread(lambda: ask(broker, a, lead))
    assert started.wait(5)
    mine = Sender(hop(rtt=9.0))
    tb, out = _in_thread(lambda: ask(broker, b, mine, timeout_s=5.0))
    _waiting(broker, b)
    broker.unregister(a)
    tb.join(5)
    try:
        assert not tb.is_alive() and out["value"] == (hop(rtt=9.0), None) and mine.calls == 1
        assert out["t1"] - out["t0"] < 2.0, "not its 5 s reply timeout"
    finally:
        release.set()
        ta.join(5)
    c = broker.register(1, 2.5, 1.0)
    assert ask(broker, c, Sender())[0] == hop(rtt=9.0), "b's own probe is the key's latest"


def test_a_slow_leader_holds_a_follower_no_longer_than_its_reply_timeout():
    broker = SharedHops()
    a, b = broker.register(1, 2.5, 0.1), broker.register(1, 2.5, 0.1)
    release, started = threading.Event(), threading.Event()
    ta, _ = _in_thread(lambda: ask(broker, a, Sender(wait=release, started=started), timeout_s=0.1))
    assert started.wait(5)
    mine = Sender(hop(rtt=9.0))
    try:
        t0 = time.monotonic()
        assert ask(broker, b, mine, timeout_s=0.1) == (hop(rtt=9.0), None)
        assert time.monotonic() - t0 < 0.1 + sharedhops.WAIT_GRACE_S + 1.0
    finally:
        release.set()
        ta.join(5)


def test_a_leader_whose_probe_raises_releases_its_followers():
    broker = SharedHops()
    a, b = broker.register(1, 2.5, 1.0), broker.register(1, 2.5, 5.0)
    started, release = threading.Event(), threading.Event()

    def failing():
        started.set()
        release.wait(5)
        raise OSError("the backend failed")
    errors = []
    ta, _ = _in_thread(lambda: errors.append(pytest.raises(OSError, ask, broker, a, failing)))
    assert started.wait(5)
    mine = Sender()
    tb, out = _in_thread(lambda: ask(broker, b, mine, timeout_s=5.0))
    _waiting(broker, b)
    release.set()
    ta.join(5)
    tb.join(5)
    assert errors and mine.calls == 1 and out["t1"] - out["t0"] < 2.0


def test_many_targets_asking_at_once_send_one_probe():
    broker = SharedHops()
    members = [broker.register(1, 30.0, 1.0) for _ in range(20)]
    send = Sender()
    slow = threading.Event()
    real = send.__call__

    def probe():
        slow.wait(0.05)
        return real()
    gate = threading.Barrier(len(members))
    results = []

    def run(m):
        gate.wait(5)
        results.append(ask(broker, m, probe, interval=30.0))
    threads = [threading.Thread(target=run, args=(m,), daemon=True) for m in members]
    for th in threads:
        th.start()
    for th in threads:
        th.join(10)
    assert send.calls == 1 and len(results) == 20
    assert all(r == hop() for r, _sent in results)
    assert sum(1 for _r, sent in results if sent is None) == 1, "one leader"
