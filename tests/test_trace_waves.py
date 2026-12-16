"""The first trace probes TRACE_WAVE TTLs at once.

One TTL at a time, every hop that doesn't answer cost a whole reply timeout
in series: a target that filters pings took 20 to 30 s to start (90 s in TCP,
where the timeout is at least 3 s), and so did a followed DNS move and a
headless --report. In waves it costs one timeout a wave.
"""
import time

from pingerplot import icmp, monitor as monitor_mod
from pingerplot.monitor import Monitor
from sim_network import TARGET, Sim, SimPath, router, timeout


def _sim_with_waves(path, **options):
    waves = []
    real_attach = path.attach

    def attach(m):
        real_attach(m)
        inner = m._gather_range

        def gather(lo, hi, gen=None):
            waves.append((lo, hi))
            return inner(lo, hi, gen)
        m._gather_range = gather
    path.attach = attach
    return Sim(path, **options), waves


def test_the_wave_is_eight_ttls():
    assert monitor_mod.TRACE_WAVE == 8


def test_a_trace_stops_at_the_wave_that_reaches_the_destination():
    sim, waves = _sim_with_waves(SimPath(11))
    assert waves == [(1, 8), (9, 16)]
    assert sim.route_len == 11
    hops, *_ = sim.m.snapshot()
    # The destination answered 12 to 16 as well: those aren't hops.
    assert [h.address for h in hops] == [router(t) for t in range(1, 11)] + [TARGET]
    assert all(h.sent == 1 for h in hops)


def test_a_destination_that_never_answers_costs_one_wave_per_eight_hops():
    path = SimPath(12, silent={9, 10, 11})
    path.down = True
    sim, waves = _sim_with_waves(path, max_hops=30)
    assert waves == [(1, 8), (9, 16), (17, 24), (25, 30)]
    assert sim.route_len == 8, "the deepest hop that answered"
    assert not sim.m.reached_target


def test_the_route_is_the_lowest_ttl_that_reached_it():
    # Its reply at its own distance was lost; one TTL farther answered. Same
    # rule as one at a time: the round logic corrects it (_shrink_route).
    path = SimPath(6)
    real = path.probe
    lost = [6]

    def lose_one(ttl):
        if ttl in lost:
            lost.remove(ttl)
            return timeout()
        return real(ttl)
    path.probe = lose_one
    sim, waves = _sim_with_waves(path)
    assert sim.route_len == 7 and waves == [(1, 8)]
    sim.rounds(2)
    assert sim.route_len == 6


def test_a_router_reporting_unreachable_mid_wave_ends_the_trace():
    path = SimPath(12)
    path.down, path.unreachable_from = True, 3
    sim, waves = _sim_with_waves(path)
    assert waves == [(1, 8)]
    hops, *_ = sim.m.snapshot()
    assert [h.address for h in hops] == [router(1), router(2), router(3)]
    assert sim.events("warn") == [f"{router(3)} reports that {TARGET} can't be reached (host unreachable)"]


def test_the_status_says_which_hops_are_being_traced():
    statuses = []
    path = SimPath(11)
    m = Monitor()
    m.target_input = m.target_ip = TARGET
    m.running, m._generation, m.resolve_names = True, 1, False
    path.attach(m)
    real = m._set_status
    m._set_status = lambda text, gen=None: (statuses.append(text), real(text, gen))
    m._trace(1)
    assert statuses[0] == "Tracing route... hops 1-8"
    assert statuses[8] == f"Tracing route... hop 8: {router(8)}"
    assert statuses[9] == "Tracing route... hops 9-16"
    assert statuses[-1] == f"Tracing route... hop 11: {TARGET}"
    m.shutdown()


def test_silent_hops_cost_a_timeout_a_wave_not_a_timeout_each():
    """Through the real probe pool. Fourteen silent hops at 0.25 s each took
    3.5 s one at a time; two waves take about 0.5 s."""
    m = Monitor()
    m.target_input = m.target_ip = TARGET
    m.running, m._generation, m.resolve_names = True, 1, False
    m.max_hops = 16
    m._ensure_pools()

    def probe(ttl, ip_ttl=None):
        if ttl <= 2:
            return icmp.PingResult(icmp.IP_TTL_EXPIRED_TRANSIT, 1.0, router(ttl), False)
        time.sleep(0.25)
        return timeout()
    m._do_probe = probe
    began = time.perf_counter()
    assert m._trace(1) == 2
    took = time.perf_counter() - began
    m.shutdown()
    assert took < 2.0, f"the trace took {took:.1f} s"


def test_a_tcp_trace_shares_one_capture_a_wave(monkeypatch):
    """TCP and UDP went through probe() per TTL: a capture socket opened and
    a 3 s timeout waited out for each one. Now probe_path, once a wave."""
    calls = []

    def probe_path(dest, ttls, *a, **k):
        ttls = list(ttls)
        calls.append((ttls[0], ttls[-1]))
        return {t: (icmp.PingResult(icmp.IP_SUCCESS, 9.0, dest, True) if t >= 10
                    else icmp.PingResult(icmp.IP_TTL_EXPIRED_TRANSIT, 1.0, router(t), False))
                for t in ttls}

    def single(*a, **k):
        raise AssertionError("probed one TTL at a time")
    monkeypatch.setattr(monitor_mod.tcpudp, "probe_path", probe_path)
    monkeypatch.setattr(monitor_mod.tcpudp, "probe", single)
    monkeypatch.setattr(monitor_mod.tcpudp, "local_ip_for", lambda dest: "192.0.2.5")
    m = Monitor()
    m.target_input = m.target_ip = TARGET
    m.running, m._generation, m.resolve_names = True, 1, False
    m.packet_type, m.timeout_ms = "tcp", 3000
    assert m._trace(1) == 10
    assert calls == [(1, 8), (9, 16)]
    m.shutdown()
