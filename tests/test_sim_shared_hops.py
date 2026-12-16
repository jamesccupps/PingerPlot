"""Many targets behind the same first routers (sim_network.SimNetwork): how
many probes those routers get, and what a gateway that rate-limits its
replies does to every target's numbers, with and without probing those
routers once for every target (sharedhops)."""
import threading
import time

import pytest

from pingerplot import icmp
from pingerplot.monitor import Monitor
from pingerplot.sharedhops import SharedHops
from sim_network import MultiSim, SimNetwork, router

MINUTE = 60.0


def test_every_target_probes_the_shared_routers_itself():
    # 25 targets, 4 routers in common, 3 of their own, every 2.5 s: each
    # round is 8 probes a target, 4 of them to routers every target shares.
    net = SimNetwork(25, shared=4, own=3)
    sim = MultiSim(net, interval=2.5, drift=0, share_hops=False)
    net.reset_counts()
    sim.run(10 * MINUTE)
    rounds = sum(len(t.lengths) for t in sim.targets)
    assert rounds == 25 * 240
    assert net.total() == rounds * 8
    for ttl in range(1, 5):
        assert net.probes[router(ttl)] == rounds, "one probe per target per round"


def test_a_rate_limited_gateway_reads_as_loss_at_hop_1_on_every_target():
    # Ten probes a second reach a gateway that answers two time-exceeded a
    # second: about 80% of hop 1's probes go unanswered, on every target,
    # while the destinations answer every probe.
    net = SimNetwork(25, shared=4, own=3)
    sim = MultiSim(net, interval=2.5, share_hops=False)
    net.limit(router(1), 2)
    sim.run(10 * MINUTE)
    losses = [t.loss(1) for t in sim.targets]
    assert min(losses) > 0.6 and 0.75 < sum(losses) / len(losses) < 0.85
    assert all(t.loss(t.route_len) == 0 for t in sim.targets)


# --- probed once for every target that shares them (sharedhops) ---------------------

def _rounds(sim):
    return [len(t.lengths) for t in sim.targets]


def _mean(values):
    values = list(values)
    return sum(values) / len(values)


def _checks_next(t, ttl=1):
    """Whether target ``t``'s next round is its turn to probe hop ``ttl``
    itself."""
    m = t.m
    every, slot = m.hop_broker.turn(m._share_member, m._share_keys[ttl])
    return (m._round + 1 + slot) % every == 0


def test_shared_routers_get_about_a_probe_an_interval_and_every_target_its_sample():
    net = SimNetwork(25, shared=4, own=3)
    sim = MultiSim(net, interval=2.5)
    sim.run(MINUTE)                     # each target learns its route
    before = _rounds(sim)
    net.reset_counts()
    sim.run(10 * MINUTE)
    rounds = [after - b for after, b in zip(_rounds(sim), before)]
    for ttl in range(1, 5):
        # One a round would be sum(rounds); a tenth of that is every
        # target's own check every tenth round.
        assert net.probes[router(ttl)] < 0.15 * sum(rounds), ttl
    for t, n in zip(sim.targets, rounds):
        for own in net.paths[t.m.target_ip][4:]:
            assert net.probes[own] == n, "a target's own routers are its own to probe"
        for ttl in range(1, t.route_len + 1):
            samples = t.m.samples_for(ttl)
            assert len(samples) == len(t.lengths) + 1, "a sample every round, and the trace's"
            assert all(s.rtt is not None for s in samples)
    assert sim[0].m.shared_hops() == {1: 25, 2: 25, 3: 25, 4: 25}


def test_with_sharing_off_every_target_probes_every_hop_every_round():
    net = SimNetwork(5)
    sim = MultiSim(net, interval=2.5, share_hops=False)
    net.reset_counts()
    sim.run(5 * MINUTE)
    for t in sim.targets:
        n = len(t.lengths)
        assert [net.sent[(t.m.target_ip, ttl)] for ttl in range(1, 10)] == [n] * 8 + [0]
        assert t.m.shared_hops() == {}
    assert not sim.broker._members, "nor does it take part at all"


def test_a_rate_limited_gateway_stops_reading_as_loss_when_shared():
    # 25 targets every 2.5 s: ten probes a second at the gateway. Shared,
    # under one: the probe for all, and one target's own check a round. In
    # step, the own check goes out in the same moment as the probe for all.
    # With own checks every tenth round each, a gateway answering one a
    # second still showed 45% loss, two a second in step 7%.
    in_step = {"phases": [0.0] * 25, "drift": 0}
    for per_second, timing, unshared_above, shared_below in (
            (4, {}, 0.5, 0.02), (2, {}, 0.7, 0.05), (2, in_step, 0.85, 0.05), (1, {}, 0.85, 0.38)):
        loss = {}
        for share in (False, True):
            net = SimNetwork(25)
            sim = MultiSim(net, interval=2.5, share_hops=share, **timing)
            net.limit(router(1), per_second)
            sim.run(20 * MINUTE)
            loss[share] = _mean(t.loss(1) for t in sim.targets)
            assert all(t.loss(t.route_len) == 0 for t in sim.targets)
        assert loss[False] > unshared_above and loss[True] < shared_below, (per_second, timing, loss)


@pytest.mark.parametrize("targets, every", [(25, 25), (5, 10)])
def test_each_target_probes_its_shared_hops_itself_once_a_period_in_turns(targets, every):
    # Rounds in step. Every ten rounds each, 25 targets sent the gateway two
    # or three own checks a round on top of the probe for all; once a round
    # in all now, however many targets.
    net = SimNetwork(targets)
    sim = MultiSim(net, interval=2.5, phases=[0.0] * targets, drift=0)
    sim.run(MINUTE)
    of = {t.m._share_member: t.m for t in sim.targets}
    checks, probes = [], {}
    probe = sim.broker.probe

    def watched(member, key, address, send, **kw):
        if key[5] == 1 and kw["own"]:
            checks.append((net.now, of[member].target_ip, of[member]._round))
        return probe(member, key, address, send, **kw)
    sim.broker.probe = watched
    net.hold = lambda target, ttl: probes.__setitem__(net.now, probes.get(net.now, 0) + 1) if ttl == 1 else None
    sim.run(10 * MINUTE)
    moments = {}
    for now, _target, _round in checks:
        moments[now] = moments.get(now, 0) + 1
    assert max(moments.values()) == 1 and max(probes.values()) <= 2, "one own check, one probe for all"
    for target in net.targets:
        rounds = sorted(r for _now, t, r in checks if t == target)
        assert {b - a for a, b in zip(rounds, rounds[1:])} == {every}, target


def test_a_route_change_on_one_target_is_seen_by_that_target():
    net = SimNetwork(3)
    sim = MultiSim(net, interval=2.5)
    sim.run(MINUTE)
    a, b, c = sim.targets
    moved = "198.51.100.200"
    net.paths[b.m.target_ip][2] = moved         # hop 3, on b's path only
    sim.run(MINUTE)                             # its own check, then 3 rounds to confirm
    assert b.m.events_after(-1)[0][-1].text == f"Route changed at hop 3: {router(3)} -> {moved}"
    hops, *_ = b.m.snapshot()
    assert hops[2].address == moved and b.m.samples_for(3)[-1].rtt is not None
    assert b.m.shared_hops() == {1: 3, 2: 3}, "it still shares the hops before the change"
    for t in (a, c):
        assert t.m.events_after(-1)[0] == []
        assert t.m.snapshot()[0][2].address == router(3)
        assert t.m.shared_hops() == {1: 3, 2: 3, 3: 2, 4: 2}


def test_a_route_change_for_every_target_is_not_taken_from_the_first_to_see_it():
    net = SimNetwork(5)
    sim = MultiSim(net, interval=2.5, drift=0)
    sim.run(MINUTE)
    moved = "198.51.100.201"
    for path in net.paths.values():
        path[1] = moved
    before = {t: net.sent[(t, 2)] for t in net.targets}
    sim.run(2.5)                                # one round each
    assert {t: net.sent[(t, 2)] - before[t] for t in net.targets} == dict.fromkeys(net.targets, 1), \
        "each probed hop 2 itself: the first answer from the new router is nobody else's"
    sim.run(MINUTE)
    for t in sim.targets:
        assert any(e.text == f"Route changed at hop 2: {router(2)} -> {moved}"
                   for e in t.m.events_after(-1)[0])
    assert sim[0].m.shared_hops() == {1: 5, 2: 5, 3: 5, 4: 5}, "and share it again once it's known"


def test_targets_with_different_intervals_share_and_never_take_a_sample_twice():
    net = SimNetwork(3)
    sim = MultiSim(net, interval=2.5)
    fast, slow, _ = sim.targets
    for t, interval in ((fast, 1.0), (slow, 10.0)):
        t.m.interval = interval
        t.m._join_sharing(1)
    taken = []
    claim = sim.broker._claim

    def watched(member, key, max_age):
        kind, entry = claim(member, key, max_age)
        if kind in ("take", "wait"):
            taken.append((member, entry))
        return kind, entry
    sim.broker._claim = watched
    sim.run(MINUTE)
    net.reset_counts()
    before = _rounds(sim)
    sim.run(5 * MINUTE)                         # the fast one's 360 rounds fit its 600 samples
    assert len(taken) == len(set(taken)) and taken
    rounds = [after - b for after, b in zip(_rounds(sim), before)]
    assert net.probes[router(1)] < 0.7 * sum(rounds)
    assert net.sent[(slow.m.target_ip, 1)] <= rounds[1] / 10 + 2, "every 10 s: another's sample is always fresh"
    for t in sim.targets:
        assert len(t.m.samples_for(1)) == len(t.lengths) + 1


def test_a_paused_target_is_not_counted_and_shares_again_when_resumed():
    net = SimNetwork(3)
    sim = MultiSim(net, interval=2.5)
    sim.run(MINUTE)
    a, b, c = sim.targets
    a.m.pause()
    kept = len(a.m.samples_for(1))
    before = _rounds(sim)
    sim.run(MINUTE)
    assert len(a.m.samples_for(1)) == kept
    assert b.m.shared_hops() == {1: 2, 2: 2, 3: 2, 4: 2}
    for t in (b, c):
        assert len(t.m.samples_for(1)) == len(t.lengths) + 1
        assert all(s.rtt is not None for s in t.m.samples_for(1))
    assert _rounds(sim)[0] == before[0]
    a.m.resume()
    net.reset_counts()
    sim.run(MINUTE)
    assert b.m.shared_hops()[1] == 3
    assert net.sent[(a.m.target_ip, 1)] <= len(a.lengths) - before[0], "it takes the others' again"


def test_a_round_whose_own_probes_cannot_leave_takes_nothing_shared():
    # The hold for this computer's network being down (_held) looks at a
    # round's answers: another target's from a second ago would say the
    # path still answers, and the round would count as loss on the target.
    net = SimNetwork(2)
    sim = MultiSim(net, interval=2.5, phases=[0.0, 0.4], drift=0)
    a, b = sim.targets                          # a leads, b takes a's a second later
    sim.run(MINUTE - 1.0)
    while _checks_next(b):
        sim.run(2.5)                            # not a round b checks the hops itself anyway
    sim.run(1.5)                                # a's round
    dest = len(b.m.samples_for(b.route_len))
    net.cut_off = icmp.IP_GENERAL_FAILURE
    sim.run(1.0)                                # b's
    assert any("This computer's network is down" in e.text for e in b.m.events_after(-1)[0])
    assert len(b.m.samples_for(b.route_len)) == dest, "held: not a loss"


def test_a_sample_from_another_targets_probe_is_stamped_when_that_was_sent():
    net = SimNetwork(2)
    broker = SharedHops(clock=lambda: net.now, wall=lambda: 5000.0 + net.now)
    sim = MultiSim(net, interval=2.5, phases=[0.0, 0.4], drift=0, broker=broker)
    a, b = sim.targets
    sim.run(MINUTE - 1.0)
    while _checks_next(b):
        sim.run(2.5)
    sim.run(2.5)                                # a's round, then b's a second later
    assert b.m.samples_for(1)[-1].t == 5000.0 + net.now - 1.5
    assert b.m.samples_for(b.route_len)[-1].t > 1e9, "its own probes as ever: the wall clock"


# --- on real threads -------------------------------------------------------------------

def test_rounds_on_real_threads_share_and_lose_nothing():
    rounds = 20
    net = SimNetwork(8)
    net.hold = lambda target, ttl: time.sleep(0.002)
    sim = MultiSim(net, interval=2.5, threads=True, broker=SharedHops())
    try:
        sim.run(10.0)
        net.reset_counts()
        before = [len(t.m.samples_for(1)) for t in sim.targets]
        gate = threading.Barrier(len(sim.targets))
        errors = []

        def loop(t):
            try:
                for _ in range(rounds):
                    gate.wait(10)
                    t.round(net.now)
            except Exception as exc:    # reported below, with the others
                errors.append(exc)
        threads = [threading.Thread(target=loop, args=(t,), daemon=True) for t in sim.targets]
        for th in threads:
            th.start()
        for th in threads:
            th.join(30)
        assert not errors and not any(th.is_alive() for th in threads)
        for t, n in zip(sim.targets, before):
            samples = t.m.samples_for(1)
            assert len(samples) == n + rounds and all(s.rtt is not None for s in samples)
        assert net.probes[router(1)] < len(sim.targets) * rounds / 2
    finally:
        sim.shutdown()


def test_a_target_stopped_mid_round_does_not_hold_up_the_others():
    net = SimNetwork(2)
    sim = MultiSim(net, interval=2.5, threads=True, broker=SharedHops(), timeout_ms=3000)
    leader, follower = sim.targets
    held, release = threading.Event(), threading.Event()
    lead = None
    try:
        sim.run(10.0)

        while _checks_next(leader) or _checks_next(follower):
            leader.round(net.now)
            follower.round(net.now)

        def hold(target, ttl):
            if target == leader.m.target_ip and ttl == 1:
                held.set()
                release.wait(10)
        net.hold = hold
        own = net.sent[(follower.m.target_ip, 1)]
        lead = threading.Thread(target=leader.round, args=(net.now,), daemon=True)
        lead.start()
        assert held.wait(5)
        t0 = time.monotonic()
        follow = threading.Thread(target=follower.round, args=(net.now,), daemon=True)
        follow.start()
        for _ in range(500):                # until it waits for the leader's probe
            with sim.broker._lock:
                if any(follower.m._share_member in e.users and e.leader is leader.m._share_member
                       and not e.done.is_set() for e in sim.broker._entries.values()):
                    break
            time.sleep(0.005)
        else:
            raise AssertionError("the follower never waited")
        leader.m.request_stop()
        follow.join(5)
        assert not follow.is_alive() and time.monotonic() - t0 < 1.5, "not its 3 s reply timeout"
        assert net.sent[(follower.m.target_ip, 1)] == own + 1, "it probed hop 1 itself"
        assert follower.m.samples_for(1)[-1].rtt is not None
    finally:
        release.set()
        if lead is not None:
            lead.join(5)
        sim.shutdown()


# --- taking part ------------------------------------------------------------------------

def test_a_monitor_takes_part_while_an_icmp_run_with_sharing_on_lasts(monkeypatch):
    m = Monitor()
    m.hop_broker = broker = SharedHops()
    monkeypatch.setattr(m, "_run", lambda gen: None)
    try:
        m.start("203.0.113.9")
        first = m._share_member
        assert first is not None and first.gen == m._generation and m.start_options()["share_hops"]
        m.start("203.0.113.9")
        assert m._share_member is not first and broker._members == {m._share_member}, "a restart rejoins"
        m._leave_sharing(first.gen)
        assert m._share_member is not None, "an old run's worker ending leaves the new one in"
        m.stop()
        assert m._share_member is None and not broker._members
        for options in ({"packet_type": "tcp"}, {"packet_type": "udp"}, {"final_hop_only": True},
                        {"share_hops": False}):
            m.start("203.0.113.9", **options)
            assert m._share_member is None and not broker._members, options
        assert m.start_options()["share_hops"] is False
    finally:
        m.shutdown()
