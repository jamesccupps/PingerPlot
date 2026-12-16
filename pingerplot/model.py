"""Data model and per-hop statistics.

Pure standard-library, no Tk or ctypes here so it stays unit-testable on any
platform. A :class:`Hop` owns a bounded ring buffer of :class:`Sample`s and
derives all statistics from it. :class:`HopView` is an immutable snapshot the
GUI renders without touching the live (monitor-owned, lock-protected) Hop.
"""
from __future__ import annotations

import math
import time
from collections import deque
from itertools import islice
from dataclasses import dataclass
from typing import Deque, Dict, List, Optional

DEFAULT_HISTORY = 600  # samples kept per hop (~25 min at a 2.5 s interval)
MAX_ROUTERS_PER_HOP = 64   # routers whose best round trip a hop remembers (ECMP, reroutes)

# What a saved time or round trip can plausibly be. JSON as Python reads it
# allows NaN, Infinity and 1e300; a session file is someone else's, and a time
# like that made time.localtime() raise on every refresh of the tab showing it.
MAX_FILE_TIME = 4e9          # seconds since 1970: the year 2096
MAX_FILE_RTT_MS = 1e7


def plausible_time(t: float) -> bool:
    return math.isfinite(t) and 0 <= t < MAX_FILE_TIME


def plausible_rtt(rtt: Optional[float]) -> bool:
    return rtt is None or (math.isfinite(rtt) and 0 <= rtt < MAX_FILE_RTT_MS)


@dataclass(frozen=True)
class Sample:
    t: float                 # epoch seconds when recorded
    rtt: Optional[float]     # round-trip ms, or None for a lost probe


@dataclass(frozen=True)
class Event:
    """A timestamped notable occurrence: a route change or an alert."""

    seq: int                 # monotonic id, for "show me what's new" in the UI
    t: float                 # epoch seconds
    kind: str                # "route" | "alert" | "clear" | "info"
    text: str


class Hop:
    """One position along the path (a TTL). Mutable; lives inside the monitor."""

    def __init__(self, ttl: int, history: int = DEFAULT_HISTORY) -> None:
        self.ttl = ttl
        self.address: Optional[str] = None
        self.hostname: Optional[str] = None  # None=unresolved, ""=no PTR record
        self.last_status: Optional[int] = None
        self.resolving = False
        self.samples: Deque[Sample] = deque(maxlen=history)
        # Samples recorded since the current responder took this TTL. The
        # samples deque deliberately spans responders (the MTR per-TTL model),
        # but an alert judging the destination must not count a router that
        # held this TTL before a reroute -- its rate-limited TTL-exceeded
        # replies read as the destination's packet loss.
        self.since_change = 0
        # Whether anything has ever answered here, for as long as this hop
        # has existed. Not `received`: that counts the sample window, which
        # holds no reply at all once an outage has outlasted it.
        self.answered = False
        # Each router's own best round trip. The window's best spans every
        # router that held this TTL; a location check needs the router's own
        # (locating.py), or one quick router vouches for a slow one.
        self.best_by_addr: Dict[str, float] = {}

    def record(self, rtt: Optional[float], address: Optional[str], status: int,
               t: Optional[float] = None) -> None:
        """``t`` is when the probe was sent (now, when not given)."""
        self.last_status = status
        # ``address`` is this hop's own responder, or None: the engine leaves
        # out a router that only reported the destination unreachable.
        if address and address != self.address:
            # Path changed under this TTL (load balancing / reroute): adopt the
            # new responder and re-resolve its name.
            self.address = address
            self.hostname = None
            self.since_change = 0
        if rtt is not None:
            self.answered = True
        if address and rtt is not None:
            known = self.best_by_addr.get(address)
            if known is None or rtt < known:
                if known is None and len(self.best_by_addr) >= MAX_ROUTERS_PER_HOP:
                    del self.best_by_addr[next(iter(self.best_by_addr))]
                self.best_by_addr[address] = rtt
        self.samples.append(Sample(time.time() if t is None else t, rtt))
        self.since_change += 1

    # --- derived statistics, all computed over the current window ----------
    def _rtts(self) -> List[float]:
        return [s.rtt for s in self.samples if s.rtt is not None]

    def _recent(self, k: int) -> List[Sample]:
        """The last ``k`` samples (all of them when ``k`` is 0 or oversized)."""
        if not k or k >= len(self.samples):
            return list(self.samples)
        return list(self.samples)[-k:]

    def recent_loss_pct(self, k: int = 0) -> float:
        """Packet loss over the last ``k`` probes — the 'sustained' signal."""
        recent = self._recent(k)
        if not recent:
            return 0.0
        lost = sum(1 for s in recent if s.rtt is None)
        return 100.0 * lost / len(recent)

    def recent_received(self, k: int = 0) -> int:
        return sum(1 for s in self._recent(k) if s.rtt is not None)

    def recent_avg(self, k: int = 0) -> Optional[float]:
        rtts = [s.rtt for s in self._recent(k) if s.rtt is not None]
        return sum(rtts) / len(rtts) if rtts else None

    def recent_stats(self, k: int = 0) -> "tuple[float, Optional[float], Optional[float]]":
        """``(loss_pct, avg, jitter)`` over the last ``k`` samples, one pass.

        The window equivalent of :meth:`compute`. Alert evaluation needs all
        three — jitter because MOS is a function of latency, jitter and loss
        together — and scanning the deque three times for them would be silly
        when they come from the same accumulation.

        ``islice`` rather than ``list(...)[-k:]``: the deque holds 600 samples
        and the window is usually 20, so the slice copied 30x more than it
        needed. islice also avoids the trap of indexing a deque near its far
        end, which is O(n) per access.
        """
        samples = self.samples
        n = len(samples)
        if n == 0:
            return (0.0, None, None)
        start = 0 if (not k or k >= n) else n - k
        window = samples if start == 0 else islice(samples, start, None)
        count = n - start
        received = 0
        total = 0.0
        prev: Optional[float] = None
        jump_total = 0.0
        for s in window:
            r = s.rtt
            if r is None:
                continue
            received += 1
            total += r
            if prev is not None:
                jump_total += abs(r - prev)
            prev = r
        loss_pct = 100.0 * (count - received) / count
        if not received:
            return (loss_pct, None, None)
        avg = total / received
        if received < 2:
            return (loss_pct, avg, None)
        return (loss_pct, avg, jump_total / (received - 1))

    @property
    def sent(self) -> int:
        return len(self.samples)

    @property
    def received(self) -> int:
        return sum(1 for s in self.samples if s.rtt is not None)

    @property
    def lost(self) -> int:
        return self.sent - self.received

    @property
    def loss_pct(self) -> float:
        return (100.0 * self.lost / self.sent) if self.sent else 0.0

    @property
    def current(self) -> Optional[float]:
        """Most recent sample's RTT (None means the last probe was lost)."""
        return self.samples[-1].rtt if self.samples else None

    @property
    def avg(self) -> Optional[float]:
        r = self._rtts()
        return sum(r) / len(r) if r else None

    @property
    def best(self) -> Optional[float]:
        r = self._rtts()
        return min(r) if r else None

    @property
    def worst(self) -> Optional[float]:
        r = self._rtts()
        return max(r) if r else None

    @property
    def jitter(self) -> Optional[float]:
        """Mean absolute change in RTT between consecutive replies (lost probes
        skipped) -- packet-to-packet variation, RFC 3550's notion averaged
        rather than smoothed, and the quantity the MOS E-model's jitter term
        expects. Not the standard deviation, which it was until 1.3.3: that
        scores a clean latency step after a reroute as sustained jitter, and
        alternating 10/30 ms as only 10 ms when every packet moved 20."""
        r = self._rtts()
        if len(r) < 2:
            return None
        return sum(abs(b - a) for a, b in zip(r, r[1:])) / (len(r) - 1)

    def percentiles(self) -> "tuple[Optional[float], Optional[float]]":
        """``(median, 95th percentile)`` of the window's round trips. An
        average hides the shape: a path at 20 ms with one probe in ten at
        400 ms averages 58 ms, which is neither. From a sorted copy, about
        30 us for a full window."""
        rtts = sorted(s.rtt for s in self.samples if s.rtt is not None)
        if not rtts:
            return (None, None)
        return (quantile(rtts, 0.5), quantile(rtts, 0.95))

    def compute(self):
        """All window stats in a *single* pass — much cheaper than the
        individual properties above, each of which re-scans the deque. Returns
        ``(sent, received, loss_pct, current, avg, best, worst, jitter)``. This
        is the per-tick hot path (see :meth:`HopView.of`)."""
        samples = self.samples
        n = len(samples)
        if n == 0:
            return (0, 0, 0.0, None, None, None, None, None)
        received = 0
        total = 0.0
        prev: Optional[float] = None
        jump_total = 0.0          # sum of |rtt - previous rtt|; see jitter
        best: Optional[float] = None
        worst: Optional[float] = None
        for s in samples:
            r = s.rtt
            if r is None:
                continue
            received += 1
            total += r
            if prev is not None:
                jump_total += abs(r - prev)
            prev = r
            if best is None or r < best:
                best = r
            if worst is None or r > worst:
                worst = r
        current = samples[-1].rtt
        loss_pct = 100.0 * (n - received) / n
        if received:
            avg = total / received
            jitter = jump_total / (received - 1) if received >= 2 else None
        else:
            avg = jitter = None
        return (n, received, loss_pct, current, avg, best, worst, jitter)


def quantile(ordered: List[float], q: float) -> float:
    """The ``q`` quantile of ``ordered`` (sorted, not empty), interpolated
    between the two nearest ranks: the usual median for q = 0.5, and the
    same as statistics.quantiles(method="inclusive") and numpy's default."""
    pos = (len(ordered) - 1) * q
    lo = int(pos)
    hi = min(lo + 1, len(ordered) - 1)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (pos - lo)


def opt_str(value) -> Optional[str]:
    """``value`` if it is a string, else None -- for fields read from a file
    that is not necessarily ours, where a list or object would otherwise reach
    code that formats or hashes it."""
    return value if isinstance(value, str) else None


MAX_NAME = 253     # the longest a DNS name can be


def host_name(value) -> Optional[str]:
    """A router's name as it may be shown, printed and saved: text only,
    without control or formatting characters, at most MAX_NAME long. A PTR
    record says whatever its owner likes, escape sequences and line breaks
    included, and the headless reports print names straight to a console
    (2026-11 review); a session file's names are someone else's too."""
    if not isinstance(value, str):
        return None
    return "".join(ch for ch in value if ch.isprintable())[:MAX_NAME]


def hop_from_session(hd, max_history: Optional[int] = None) -> Optional[Hop]:
    """Rebuild a :class:`Hop` from one entry of a saved session's ``hops``
    list, or None if the entry is unusable.

    Shared by Load session and baseline comparison, so a malformed entry is
    handled identically by both: skipped, never raised. ``max_history`` caps
    the ring buffer (most recent samples kept) against a crafted file.
    """
    if not isinstance(hd, dict):
        return None
    try:
        samples = hd.get("samples") or []
        if not isinstance(samples, list):
            return None
        history = max(DEFAULT_HISTORY, len(samples))
        if max_history:
            history = min(history, max_history)
        hop = Hop(int(hd["ttl"]), history=history)
        hop.address = opt_str(hd.get("address"))
        hop.hostname = host_name(hd.get("hostname"))
        status = hd.get("last_status")
        hop.last_status = status if isinstance(status, int) else None
        for pair in samples[-history:]:
            t, rtt = float(pair[0]), (None if pair[1] is None else float(pair[1]))
            if plausible_time(t) and plausible_rtt(rtt):
                hop.samples.append(Sample(t, rtt))
        # A session records no per-sample responder, so all of it is
        # attributed to the address the file names.
        hop.since_change = len(hop.samples)
        rtts = [s.rtt for s in hop.samples if s.rtt is not None]
        hop.answered = bool(rtts)
        if hop.address and rtts:
            hop.best_by_addr[hop.address] = min(rtts)
        return hop
    except (KeyError, ValueError, TypeError, IndexError, OverflowError):
        return None


@dataclass(frozen=True)
class HopView:
    """Immutable snapshot of a :class:`Hop` for the UI thread."""

    ttl: int
    address: Optional[str]
    hostname: Optional[str]
    last_status: Optional[int]
    sent: int
    received: int
    loss_pct: float
    current: Optional[float]
    avg: Optional[float]
    best: Optional[float]
    worst: Optional[float]
    jitter: Optional[float]
    best_here: Optional[float] = None   # the current router's own best (best spans them all)
    p50: Optional[float] = None         # median round trip over the window
    p95: Optional[float] = None         # 95th percentile

    @classmethod
    def of(cls, hop: Hop) -> "HopView":
        sent, received, loss_pct, current, avg, best, worst, jitter = hop.compute()
        p50, p95 = hop.percentiles()
        return cls(
            ttl=hop.ttl,
            address=hop.address,
            hostname=hop.hostname,
            last_status=hop.last_status,
            sent=sent,
            received=received,
            loss_pct=loss_pct,
            current=current,
            avg=avg,
            best=best,
            worst=worst,
            jitter=jitter,
            best_here=hop.best_by_addr.get(hop.address) if hop.address else None,
            p50=p50,
            p95=p95,
        )


def mos(avg_ms: Optional[float], jitter_ms: Optional[float], loss_pct: float) -> Optional[float]:
    """Estimated Mean Opinion Score (1.0–5.0) for a VoIP-style call over this
    path, from the simplified ITU-T G.107 E-model used by most ping/traceroute
    tools. Needs a latency measurement; returns None without one.

    ~4.4 is a clean LAN/broadband path; <3.1 is poor. It is only meaningful for
    the *end-to-end* path (the destination hop), not an intermediate router."""
    if avg_ms is None:
        return None
    effective_latency = avg_ms + (jitter_ms or 0.0) * 2.0 + 10.0
    if effective_latency < 160.0:
        r = 93.2 - effective_latency / 40.0
    else:
        r = 93.2 - (effective_latency - 120.0) / 10.0
    r -= loss_pct * 2.5  # each 1% loss costs ~2.5 R-factor points
    if r < 0.0:
        return 1.0
    r = min(r, 100.0)
    score = 1.0 + 0.035 * r + r * (r - 60.0) * (100.0 - r) * 7e-6
    return max(1.0, min(5.0, score))


def mos_label(score: Optional[float]) -> str:
    if score is None:
        return "—"
    if score >= 4.3:
        return "Excellent"
    if score >= 4.0:
        return "Good"
    if score >= 3.6:
        return "Fair"
    if score >= 3.1:
        return "Poor"
    return "Bad"


def draw_version(active_name, monitor, selected_ttl, theme, geo_count: int):
    """Everything a canvas redraw depends on, as one comparable tuple.

    The GUI's refresh timer ticks faster than probes arrive, so a canvas is
    only redrawn when this changes. ``geo_count`` belongs in it because geo
    lookups land asynchronously, roughly a second apart, and touch none of the
    other four — so without it the Map tab drew its coastlines, fired off the
    lookups and then never plotted the answers. A live monitor hid that behind
    the next round's redraw; a *loaded session* has no next round, so its map
    stayed empty until the window happened to be resized.

    Here rather than in gui.py so it is testable on any platform, like the
    other pure presentation helpers below.
    """
    # The monitor's data version: it moves when results are recorded. The
    # round number moves when a round *starts*, up to a reply timeout before
    # its results land, so a redraw keyed on it drew the previous round and
    # the graph ran one behind the table (and stayed behind through a pause).
    version = getattr(monitor, "data_version", getattr(monitor, "_round", -1))
    return (active_name, version if monitor is not None else -1, selected_ttl, theme, geo_count)


# --- CSV hardening ---------------------------------------------------------
_CSV_TRIGGERS = ("=", "+", "-", "@")


def csv_safe(value: str) -> str:
    """Neutralise spreadsheet formula injection (CWE-1236) in a CSV cell.

    Reverse-DNS hostnames are attacker-influenced — a hop's PTR record can be
    anything its operator chooses — and a saved session's address/hostname come
    from a file that may not be ours. A value like ``=cmd|'/c calc'!A1`` (or one
    starting ``+ - @``) is run as a formula when the export is opened in
    Excel/Sheets. Prefix any such cell with a single quote, the conventional
    defang; plain values (IPv4 addresses, normal hostnames) pass through
    untouched. ``csv.writer`` quoting handles delimiters but not this. Leading
    whitespace is defanged too (some importers strip it before evaluating)."""
    if value and (value[0] in _CSV_TRIGGERS or value[0].isspace()):
        return "'" + value
    return value
