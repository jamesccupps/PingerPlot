"""Many targets behind the same first routers (sim_network.SimNetwork): how
many probes those routers get, and what a gateway that rate-limits its
replies does to every target's numbers."""
from sim_network import MultiSim, SimNetwork, router

MINUTE = 60.0


def test_every_target_probes_the_shared_routers_itself():
    # 25 targets, 4 routers in common, 3 of their own, every 2.5 s: each
    # round is 8 probes a target, 4 of them to routers every target shares.
    net = SimNetwork(25, shared=4, own=3)
    sim = MultiSim(net, interval=2.5, drift=0)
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
    sim = MultiSim(net, interval=2.5)
    net.limit(router(1), 2)
    sim.run(10 * MINUTE)
    losses = [t.loss(1) for t in sim.targets]
    assert min(losses) > 0.6 and 0.75 < sum(losses) / len(losses) < 0.85
    assert all(t.loss(t.route_len) == 0 for t in sim.targets)
