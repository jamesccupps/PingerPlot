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
"""
from __future__ import annotations

import random
from collections import Counter
from typing import Iterable, List, Optional

from pingerplot import icmp
from pingerplot.monitor import Monitor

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
