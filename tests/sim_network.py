"""A pretend path for driving a Monitor's rounds: no sockets, no threads, no clock.

The engine's tests used to script each case by hand (this round the hop
answers, the next it doesn't), which covers the case the author thought of.
What goes wrong in practice is statistical: a destination that loses one probe
in five, an outage that ends between two probes of the same round. ``SimPath``
answers probes the way a real path does, with seeded randomness, and ``Sim``
runs the worker's own round (``_probe_round``, ``_record_route``,
``_evaluate_alerts``) against it, so a test can say "an hour at 30% loss" and
count what the engine reported.

A real destination answers a probe with any TTL at or past its distance; that
one fact is what several of the bugs this was written for turned on, so it is
modelled exactly.

``SimNetwork`` and ``MultiSim`` do the same for many targets at once: targets
behind the same first routers, a monitor each on its own interval on one
clock, every probe counted by the router it reached, and routers that can
rate-limit their replies the way a home gateway does.
"""
from __future__ import annotations

import random
import threading
from collections import Counter
from concurrent.futures import Future
from typing import Callable, Dict, Iterable, List, Optional

from pingerplot import icmp
from pingerplot.monitor import Monitor
from pingerplot.sharedhops import SharedHops

TARGET = "203.0.113.9"          # TEST-NET-3


def router(ttl: int) -> str:
    return f"198.51.100.{ttl}"  # TEST-NET-2


def timeout() -> icmp.PingResult:
    return icmp.PingResult(icmp.IP_REQ_TIMED_OUT, None, None, False)


class SimPath:
    def __init__(self, distance: int, *, loss: float = 0.0, silent: Iterable[int] = (),
                 seed: int = 1, target: str = TARGET) -> None:
        self.distance = distance        # the TTL at which the destination answers
        self.loss = loss                # chance that a probe reaching it gets no reply
        self.silent = set(silent)       # router TTLs that never answer
        self.down = False               # the destination answers nothing
        # While down, the router at this TTL answers "host unreachable" for
        # every probe that gets as far as it (None: probes just time out).
        self.unreachable_from: Optional[int] = None
        # This computer's own network is down: every probe fails before it
        # leaves, with this status (None: it's up), from this address (None:
        # no reply at all; this computer's own for a failed ARP). TCP and UDP
        # report a timeout, and the route table has no route (`routed`).
        self.cut_off: Optional[int] = None
        self.cut_off_by: Optional[str] = None
        self.routed = True
        self.target = target
        self.rng = random.Random(seed)
        self.sent: Counter = Counter()  # probes sent, by TTL

    def probe(self, ttl: int) -> icmp.PingResult:
        self.sent[ttl] += 1
        if self.cut_off is not None:
            return icmp.PingResult(self.cut_off, None, self.cut_off_by, False)
        if ttl < self.distance:
            if self.down and self.unreachable_from is not None and ttl > self.unreachable_from:
                return icmp.PingResult(icmp.IP_DEST_HOST_UNREACHABLE, None,
                                       router(self.unreachable_from), False)
            if ttl in self.silent:
                return timeout()
            return icmp.PingResult(icmp.IP_TTL_EXPIRED_TRANSIT, 5.0 + ttl, router(ttl), False)
        if self.down:
            if self.unreachable_from is not None:
                return icmp.PingResult(icmp.IP_DEST_HOST_UNREACHABLE, None,
                                       router(self.unreachable_from), False)
            return timeout()
        if self.rng.random() < self.loss:
            return timeout()
        return icmp.PingResult(icmp.IP_SUCCESS, 20.0, self.target, True)

    def attach(self, m: Monitor) -> None:
        m._gather_range = lambda lo, hi, gen=None: {t: self.probe(t) for t in range(lo, hi + 1)}
        m._do_probe = lambda ttl, ip_ttl=None: self.probe(ttl if ip_ttl is None else ip_ttl)
        m._no_route = lambda: None if self.routed else f"no route to {self.target}: simulated"


class Sim:
    """One Monitor on one SimPath, traced and ready for rounds."""

    def __init__(self, path: SimPath, **options) -> None:
        self.path = path
        m = self.m = Monitor()
        m.target_input = m.target_ip = path.target
        m.running = True
        m._generation = 1
        m.alert_sound = False
        m.resolve_names = False
        for key, value in options.items():
            setattr(m, key, value)
        path.attach(m)
        if m.final_hop_only:            # as the worker does: no trace, one row
            m._ensure_hop(1)
            m.route_len = self.route_len = 1
        else:
            self.route_len = m._trace(1)
        self.lengths: List[int] = []    # route_len after each round
        self.clock = 0.0                # the time _remind is told; a round is an interval

    def rounds(self, n: int = 1) -> "Sim":
        """What the worker's loop does each round, minus the sleep."""
        m = self.m
        for _ in range(n):
            self.route_len = m._probe_round(self.route_len, 1)
            m._record_route(self.route_len, 1)
            m._evaluate_alerts(self.route_len)
            m._remind(self.clock)
            self.clock += m.interval
            self.lengths.append(self.route_len)
        return self

    def events(self, kind: Optional[str] = None, containing: str = "") -> List[str]:
        return [e.text for e in self.m.events_after(-1)[0]
                if (kind is None or e.kind == kind) and containing in e.text]

    def alerting(self) -> bool:
        return bool(self.m.active_alerts())


# --- several targets on one network ----------------------------------------------

class InlinePool:
    """A probe pool that runs each probe as it's submitted, on the caller's
    thread: a round's probes go out one after another, with no threads, so
    a run of many monitors is the same every time."""

    def submit(self, fn, *args, **kwargs) -> Future:
        fut: Future = Future()
        try:
            fut.set_result(fn(*args, **kwargs))
        except BaseException as exc:    # as a pool would: the caller's result() raises it
            fut.set_exception(exc)
        return fut

    def shutdown(self, wait: bool = True, cancel_futures: bool = False) -> None:
        pass


class SimNetwork:
    """Many targets behind the same first routers, on one clock.

    Target i goes through ``shared`` routers every target goes through
    (TTL 1 up), then ``own`` routers of its own, then answers itself. Every
    probe is counted by the router (or destination) it reached, and by
    which target sent it at which TTL. A router can be rate-limited: it
    answers at most ``per_second`` time-exceeded a second (a token bucket
    holding a second's worth, on ``now``), as home gateways and many
    routers do; the probes past that go unanswered.

    Thread-safe, for tests that run monitors' rounds on real threads;
    ``hold(target, ttl)``, when set, runs before a probe is answered (a test
    can make one probe slow)."""

    def __init__(self, targets: int = 25, shared: int = 4, own: int = 3) -> None:
        if targets > 200 or 10 + targets * own > 255:
            raise ValueError("too many targets or routers for one /24 each")
        self.now = 0.0
        self.paths: Dict[str, List[str]] = {}
        for i in range(targets):
            mine = [f"198.51.100.{10 + i * own + j}" for j in range(own)]
            self.paths[f"203.0.113.{10 + i}"] = [router(t) for t in range(1, shared + 1)] + mine
        self.silent: set = set()                    # routers that never answer
        # This computer's network is down: every probe fails before it
        # leaves, with this status (None: it's up).
        self.cut_off: Optional[int] = None
        self.hold: Optional[Callable[[str, int], None]] = None
        self.probes: Counter = Counter()            # by the address the probe reached
        self.sent: Counter = Counter()              # by (target, ttl)
        self._limits: Dict[str, List[float]] = {}   # router -> [per second, tokens, at]
        self._lock = threading.Lock()

    @property
    def targets(self) -> List[str]:
        return list(self.paths)

    def limit(self, address: str, per_second: float) -> None:
        self._limits[address] = [per_second, per_second, self.now]

    def reset_counts(self) -> None:
        with self._lock:
            self.probes.clear()
            self.sent.clear()

    def total(self) -> int:
        with self._lock:
            return sum(self.probes.values())

    def _allowed(self, address: str) -> bool:
        bucket = self._limits.get(address)
        if bucket is None:
            return True
        rate, tokens, at = bucket
        tokens = min(rate, tokens + (self.now - at) * rate)
        bucket[2] = self.now
        if tokens < 1.0:
            bucket[1] = tokens
            return False
        bucket[1] = tokens - 1.0
        return True

    def probe(self, target: str, ttl: int) -> icmp.PingResult:
        if self.hold is not None:
            self.hold(target, ttl)
        with self._lock:
            self.sent[(target, ttl)] += 1
            if self.cut_off is not None:
                return icmp.PingResult(self.cut_off, None, None, False)
            path = self.paths[target]
            if ttl <= len(path):
                addr = path[ttl - 1]
                self.probes[addr] += 1
                if addr in self.silent or not self._allowed(addr):
                    return timeout()
                return icmp.PingResult(icmp.IP_TTL_EXPIRED_TRANSIT, 1.0 + ttl, addr, False)
            self.probes[target] += 1
            return icmp.PingResult(icmp.IP_SUCCESS, 20.0, target, True)


class SimTarget:
    """One monitor in a MultiSim, with the time its next round is due."""

    def __init__(self, m: Monitor, route_len: int, next_at: float) -> None:
        self.m = m
        self.route_len = route_len
        self.next_at = next_at
        self.order = 0.0                # breaks a tie with another target due at the same time
        self.lengths: List[int] = []

    def round(self, now: float) -> None:
        m = self.m
        self.route_len = m._probe_round(self.route_len, 1)
        m._record_route(self.route_len, 1)
        m._evaluate_alerts(self.route_len)
        m._remind(now)
        self.lengths.append(self.route_len)

    def loss(self, ttl: int) -> float:
        samples = self.m.samples_for(ttl)
        return sum(1 for s in samples if s.rtt is None) / len(samples) if samples else 0.0


class MultiSim:
    """A monitor per target on one SimNetwork, each running the worker's own
    round (``_probe_round`` and what follows it) at its own interval on the
    network's clock. Probes go through the monitor's real ``_gather_range``
    with ``_do_probe`` answered by the network, on an InlinePool by default
    (deterministic: one round at a time, in time order) or on real thread
    pools (``threads=True``; drive the rounds from threads yourself).

    The monitors share hops through ``broker`` (by default their own, on the
    network's clock), as a process's monitors do; ``share_hops=False`` among
    the options turns that off.

    ``phases``: when each target's first round is due, as a fraction of its
    interval; by default seeded random, as monitors started together drift
    apart over a few rounds. ``drift``: each round starts up to this
    fraction of the interval late (seeded): a real round lasts as long as
    its slowest reply, so monitors never stay in step. Without it the same
    few targets would always find a rate-limited router's tokens there.
    Targets due at the same moment go in a random (seeded) order each time,
    as threads racing do."""

    def __init__(self, net: SimNetwork, targets: Optional[Iterable[str]] = None, *,
                 phases: Optional[Iterable[float]] = None, seed: int = 1, drift: float = 0.1,
                 threads: bool = False, broker: Optional[SharedHops] = None, **options) -> None:
        self.net = net
        self.broker = broker if broker is not None else SharedHops(clock=lambda: net.now)
        names = list(net.targets if targets is None else targets)
        self.rng = rng = random.Random(seed)
        self.drift = drift
        phases = list(phases) if phases is not None else [rng.random() for _ in names]
        self.targets: List[SimTarget] = []
        for name, phase in zip(names, phases):
            m = Monitor()
            m.target_input = m.target_ip = name
            m.running = True
            m._generation = 1
            m.alert_sound = False
            m.resolve_names = False
            for key, value in options.items():
                setattr(m, key, value)
            m._do_probe = lambda ttl, ip_ttl=None, t=name: net.probe(t, ttl if ip_ttl is None else ip_ttl)
            m._no_route = lambda: None
            if threads:
                m._ensure_pools()
            else:
                m._ping_pool = InlinePool()
            m.hop_broker = self.broker
            m._join_sharing(1)              # as start() does
            self.targets.append(SimTarget(m, m._trace(1), net.now + phase * m.interval))

    def __getitem__(self, i: int) -> SimTarget:
        return self.targets[i]

    def run(self, seconds: float) -> "MultiSim":
        """Every round due in the next ``seconds`` of the network's clock, in
        time order. A paused monitor's rounds are skipped, as its worker
        skips them."""
        end = self.net.now + seconds
        while True:
            t = min(self.targets, key=lambda s: (s.next_at, s.order))
            if t.next_at >= end:
                break
            self.net.now = t.next_at
            if not t.m.paused:
                t.round(self.net.now)
            t.next_at += t.m.interval * (1.0 + self.drift * self.rng.random())
            t.order = self.rng.random()
        self.net.now = end
        return self

    def shutdown(self) -> None:
        for t in self.targets:
            t.m.shutdown()
