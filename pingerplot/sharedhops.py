"""One probe for a hop that several targets share.

A computer watching many targets reaches most of them through the same first
routers: its gateway, then its ISP's. Each target's monitor probed those
routers itself every round, so with 25 targets the gateway got 25 probes a
round where one says the same thing: a quarter to two fifths of everything
sent. And gateways rate-limit the time-exceeded replies a traceroute reads
(one answered 2 of 47), so hop 1 showed loss on every target that was only
the gateway declining to answer that often.

Monitors in one process (the window, or the headless runner's targets) share
those probes here. A hop's key is the probe settings that change what a probe
measures, its TTL, and the router at every TTL up to it as the monitor's own
route knowledge has it; a hop that is silent or load-balanced ends the shared
part of a path, as it could be different routers for different targets. Per
key, one monitor sends the probe (the leader). Another that needs the hop
while it's out waits for it, never past its own reply timeout; one that comes
later takes the result if it's fresh for its own interval and it hasn't taken
it before. A result that isn't that router's time-exceeded or a plain timeout
(the leader's path moved, or a router spoke for the leader's destination, or
this computer couldn't send it) isn't taken: the monitor probes the hop
itself. A monitor also probes each shared hop itself once a period (see
period()), so a path that branches at a shared hop for one target is still
seen and each target's route knowledge stays its own.

ICMP only: a TCP or UDP round is one capture round (tcpudp.probe_path), and
splitting it isn't worth it yet.
"""
from __future__ import annotations

import threading
import time
from typing import Callable, Dict, Hashable, Optional, Set, Tuple

from . import icmp

# Each monitor probes a shared hop itself at least one round in this many
# (period()).
SELF_CHECK_ROUNDS = 10
# A result is fresh for a monitor for this share of its interval. Its rounds
# are an interval apart, so it never takes the same sample twice.
FRESH = 0.9
# How long past the leader's reply timeout a follower waits for it: the
# leader's thread hands the result over as soon as the probe returns.
WAIT_GRACE_S = 0.25
# Keys nobody has used for this long are forgotten: routes change, and the
# old keys would otherwise pile up for as long as the program runs.
FORGET_S = 600.0

_LEAD, _WAIT, _TAKE, _OWN = "lead", "wait", "take", "own"


def period(sharers: int) -> int:
    """How many of its rounds apart a monitor probes a hop that ``sharers``
    targets share itself: SELF_CHECK_ROUNDS, or one round per target when
    more share it. Every ten rounds each, 25 targets sent the hop 2.5 of
    their own checks a round between them, most of what a shared gateway
    still got: a gateway answering one time-exceeded a second still showed
    44% loss at hop 1. One a round in all, whatever the number of targets,
    costs a target that alone takes another path at a shared hop up to a
    round per target sharing it before its own check sees that."""
    return max(SELF_CHECK_ROUNDS, sharers)


def due(round_no: int, last: int, every: int, slot: int) -> bool:
    """Whether round ``round_no`` is a monitor's own check of a hop it
    last checked itself (or began sharing) in round ``last``: its turn
    (SharedHops.turn), or the period has passed since. The turn alone
    left a gap of up to two periods when the number of targets sharing
    the hop changed between checks."""
    return (round_no + slot) % every == 0 or round_no - last >= every


def usable(r: icmp.PingResult, address: str) -> bool:
    """Whether another target can take ``r`` as its own probe of the router
    at ``address``: that router's time-exceeded, or no reply at all (a loss
    for every target that takes it, which is what it is). Anything else
    spoke for the probe that got it: another router answering (the leader's
    path moved), a router saying the leader's destination can't be reached,
    or this computer failing to send it."""
    if r.address is None:
        return r.status == icmp.IP_REQ_TIMED_OUT
    return (r.status == icmp.IP_TTL_EXPIRED_TRANSIT and r.address == address
            and r.rtt_ms is not None)


class Member:
    """One monitor run taking part. A restarted monitor is a new member, so
    a worker that outlived its run can't lead or take for the new one."""

    __slots__ = ("gen", "interval", "timeout_s", "seq")

    def __init__(self, gen: int, interval: float, timeout_s: float, seq: int) -> None:
        self.gen = gen
        self.interval = interval
        self.timeout_s = timeout_s
        self.seq = seq          # the order it joined in: its place in the turns (SharedHops.turn)


class _Entry:
    """A key's latest probe: in flight until ``done`` is set. Done with no
    result, it was abandoned (its leader stopped, or the probe raised)."""

    __slots__ = ("leader", "sent", "sent_wall", "result", "done", "users")

    def __init__(self, leader: Member, sent: float, sent_wall: float,
                 result: Optional[icmp.PingResult] = None) -> None:
        self.leader = leader
        self.sent = sent                # the broker's clock
        self.sent_wall = sent_wall      # time.time(), for the samples
        self.result = result
        self.done = threading.Event()
        self.users: Set[Member] = {leader}
        if result is not None:
            self.done.set()


class SharedHops:
    """The process's shared probes. Thread-safe: every monitor's probe
    threads call ``probe`` at once. ``clock`` is monotonic seconds (a test's
    simulated clock), ``wall`` the time a sample is stamped with."""

    def __init__(self, clock: Callable[[], float] = time.monotonic,
                 wall: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._wall = wall
        self._lock = threading.Lock()
        self._members: Set[Member] = set()
        self._entries: Dict[Hashable, _Entry] = {}
        self._used: Dict[Hashable, Dict[Member, float]] = {}    # key -> member -> last use
        self._next_seq = 0
        self._tidied = clock()

    def register(self, gen: int, interval: float, timeout_s: float) -> Member:
        with self._lock:
            member = Member(gen, interval, timeout_s, self._next_seq)
            self._next_seq += 1
            self._members.add(member)
            return member

    def unregister(self, member: Member) -> None:
        """``member`` stopped. A probe it was leading is abandoned now, so the
        monitors waiting on it probe the hop themselves straight away instead
        of waiting out their reply timeout."""
        with self._lock:
            self._members.discard(member)
            for entry in self._entries.values():
                if entry.leader is member and not entry.done.is_set():
                    entry.done.set()
            for users in self._used.values():
                users.pop(member, None)

    def probe(self, member: Member, key: Hashable, address: str,
              send: Callable[[], icmp.PingResult], *, max_age: float, timeout_s: float,
              own: bool = False) -> Tuple[icmp.PingResult, Optional[float]]:
        """The result of probing the hop ``key`` names, whose router is
        ``address``: another monitor's probe, or ``send()`` (this monitor's
        own). Returns the result and, when it is another monitor's, when that
        probe was sent (``wall``); None when it's this monitor's. ``own``:
        probe it regardless, and offer the result to the others (the self
        check). ``max_age``: how old another's result may be, for this
        monitor (FRESH of its interval)."""
        if not own:
            kind, entry = self._claim(member, key, max_age)
            if kind == _LEAD:
                try:
                    r = send()
                except BaseException:
                    self._settle(entry, None)
                    raise
                self._settle(entry, r)
                return r, None
            if kind == _WAIT:
                # The leader's probe returns within the reply timeout, which
                # is this monitor's too (it's part of the key).
                entry.done.wait(max(0.0, entry.sent + timeout_s + WAIT_GRACE_S - self._clock()))
            if entry is not None:
                r = entry.result
                if r is not None and usable(r, address):
                    return r, entry.sent_wall
        sent, wall = self._clock(), self._wall()
        r = send()
        self._offer(member, key, address, r, sent, wall, max_age)
        return r, None

    def sharers(self, key: Hashable) -> int:
        """How many monitors have used ``key`` lately: whose own rounds would
        each probe that hop without this."""
        with self._lock:
            return len(self._sharing(key))

    def turn(self, member: Member, key: Hashable) -> Tuple[int, int]:
        """When ``member`` probes the hop ``key`` names itself: in its rounds
        r where (r + slot) % period == 0, returned as (period, slot). The
        targets sharing the hop take turns in the order they joined, spread
        evenly over the period, so in step they send it one own check a
        round or fewer. The turns used to be ten slots dealt out as monitors
        joined, which a longer period would bunch into its first ten rounds.
        A turn moves when a target joins or leaves; due() keeps own checks
        no further apart than the longest period in force between them."""
        with self._lock:
            sharing = sorted(self._sharing(key) | {member}, key=lambda m: m.seq)
        n = len(sharing)
        every = period(n)
        return every, sharing.index(member) * every // n

    # --- under the lock ---------------------------------------------------------------
    def _sharing(self, key: Hashable) -> Set[Member]:
        now = self._clock()
        return {m for m, t in self._used.get(key, {}).items()
                if m in self._members and now - t <= 2 * (m.interval + m.timeout_s)}

    def _claim(self, member: Member, key: Hashable, max_age: float) -> Tuple[str, Optional[_Entry]]:
        with self._lock:
            if member not in self._members:
                return _OWN, None
            now = self._clock()
            self._tidy(now)
            self._used.setdefault(key, {})[member] = now
            entry = self._entries.get(key)
            if entry is not None and not entry.done.is_set():
                if member in entry.users or now - entry.sent > max_age:
                    return _OWN, None
                entry.users.add(member)
                return _WAIT, entry
            if (entry is not None and entry.result is not None and member not in entry.users
                    and now - entry.sent <= max_age):
                entry.users.add(member)
                return _TAKE, entry
            entry = _Entry(member, now, self._wall())
            self._entries[key] = entry
            return _LEAD, entry

    def _settle(self, entry: _Entry, result: Optional[icmp.PingResult]) -> None:
        with self._lock:
            if entry.done.is_set():
                return              # abandoned when its leader stopped
            entry.result = result
            entry.done.set()

    def _offer(self, member: Member, key: Hashable, address: str, result: icmp.PingResult,
               sent: float, sent_wall: float, max_age: float) -> None:
        """A probe a monitor sent itself becomes the key's latest when the
        latest is no use: abandoned, not that router's answer, or too old for
        this monitor (``max_age``). Not while one is out (others are waiting
        on it), not over a later one, and not over a fresh one: a target's
        own check goes out beside the probe for everyone, and finding a
        rate-limited router's replies used up by it, its loss put in place
        of that answer read as loss on every target that took it."""
        with self._lock:
            if member not in self._members:
                return
            self._used.setdefault(key, {})[member] = sent
            entry = self._entries.get(key)
            if entry is not None and not entry.done.is_set():
                return
            if entry is not None and entry.result is not None and (
                    entry.sent > sent or (usable(entry.result, address)
                                          and self._clock() - entry.sent <= max_age)):
                return
            self._entries[key] = _Entry(member, sent, sent_wall, result)

    def _tidy(self, now: float) -> None:
        if now - self._tidied < FORGET_S / 10:
            return
        self._tidied = now
        for key in [k for k, e in self._entries.items()
                    if e.done.is_set() and now - e.sent > FORGET_S]:
            del self._entries[key]
        for key, users in list(self._used.items()):
            for m in [m for m, t in users.items() if now - t > FORGET_S]:
                del users[m]
            if not users:
                del self._used[key]


# The window's and the headless runner's monitors all share this one.
BROKER = SharedHops()
