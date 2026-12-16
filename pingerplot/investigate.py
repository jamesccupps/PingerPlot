"""Questions asked of the history, for the History view and exports.

"Which route was slow?", "which router at hop 7 dropped probes on Tuesday?",
"what did the destination do while we were on the other path?" -- each is a
query over the per-minute summaries (kept a year by default) plus the route
segments, answered here as plain data. No Tk: the History page draws what
these return, the tests check them against hand-made histories, and an
export writes them out.

Loss at a hop in the middle of the path is usually that router ignoring
pings it has no reason to answer, not a fault: what matters is loss that
carries through to the destination. The numbers here are the measurements;
the page says which ones to trust.
"""
from __future__ import annotations

import json
import math
import threading
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from . import trouble
from .history import Reader


@dataclass
class Point:
    """One bucket of a time series."""
    t: float                    # bucket start, epoch seconds
    sent: int
    recv: int
    avg: Optional[float]        # mean RTT of the replies, ms
    rtt_min: Optional[float]
    rtt_max: Optional[float]
    jitter: Optional[float]

    @property
    def loss_pct(self) -> float:
        return 100.0 * (self.sent - self.recv) / self.sent if self.sent else 0.0


@dataclass
class Router:
    addr: str
    recv: int
    avg: Optional[float]
    rtt_min: Optional[float]
    rtt_max: Optional[float]
    jitter: Optional[float]
    name: Optional[str] = None      # its DNS name, if it was resolved while recorded


@dataclass
class HopRow:
    ttl: int
    sent: int
    recv: int
    routers: List[Router] = field(default_factory=list)   # busiest first

    @property
    def loss_pct(self) -> float:
        return 100.0 * (self.sent - self.recv) / self.sent if self.sent else 0.0


@dataclass
class RouteRow:
    id: int
    hops: List[List[str]]
    seconds: float              # time on it within the range
    share: float                # of the range's recorded time, 0..1
    first_seen: float
    spans: List[tuple]          # (start, end) within the range
    dest_sent: int = 0
    dest_recv: int = 0
    dest_rtt_sum: float = 0.0

    @property
    def dest_avg(self) -> Optional[float]:
        return self.dest_rtt_sum / self.dest_recv if self.dest_recv else None

    @property
    def dest_loss_pct(self) -> Optional[float]:
        if not self.dest_sent:
            return None
        return 100.0 * (self.dest_sent - self.dest_recv) / self.dest_sent


def _point(t, sent, recv, rtt_sum, rtt_min, rtt_max, jit_sum, jit_n) -> Point:
    return Point(t, sent, recv, rtt_sum / recv if recv else None, rtt_min, rtt_max,
                 jit_sum / jit_n if jit_n else None)


@dataclass
class End:
    """The far end of the path over a range, as History shows it: the
    destination where the target's own address answered, otherwise the last
    hop that answers (a host that ignores pings, or was down all along: its
    numbers are a router's, never the destination's)."""
    destination: bool
    point: Optional[Point] = None    # the whole range in one
    ttls: Tuple[int, ...] = ()       # the hop it was at; the nearest and farthest, if it moved
    silent: bool = False             # probes were recorded and nothing answered at all


class _Facts:
    """What a run's whole record says about its path: the hops at which the
    target's own address answered (None: the run has no address recorded,
    so its last hop is taken for the destination, as History always did),
    and the deepest hop at which anything answered."""
    __slots__ = ("dest", "deepest", "through")

    def __init__(self, known: bool) -> None:
        self.dest: Optional[set] = set() if known else None
        self.deepest = 0
        self.through: Optional[int] = None    # the last minute read


# By file, run and start (a run id is reused once its row is deleted). A
# finished run's facts never change and a running one's only grow, so each
# load reads only the minutes since the last: read whole, a month-long run
# costs a third of a second every time the page refreshes.
_FACTS: Dict[tuple, _Facts] = {}
_FACTS_LOCK = threading.Lock()
_FACTS_MAX = 5000


def _run_facts(reader: Reader, target: str, lo: int, hi: int) -> Dict[int, _Facts]:
    """The facts of each of the target's runs with minutes ``lo``..``hi``.

    From the whole run, not the range: a destination that was down for all
    of the range is still the destination, and a router that went quiet is
    still the last hop."""
    db = reader._conn()
    runs = db.execute(
        "SELECT r.id, r.started, r.target_ip IS NOT NULL, a.id FROM runs r "
        "LEFT JOIN addrs a ON a.addr = r.target_ip "
        "WHERE r.target = ? AND r.started < ? AND coalesce(r.ended, 1e18) >= ?",
        (target, (hi + 1) * 60.0, lo * 60.0)).fetchall()
    out: Dict[int, _Facts] = {}
    with _FACTS_LOCK:
        if len(_FACTS) > _FACTS_MAX:
            _FACTS.clear()
        for run, started, known, addr in runs:
            key = (str(reader.path), run, started)
            facts = _FACTS.get(key)
            if facts is None or (facts.dest is None and known):
                # (Read before its address was: a run that had only just begun.)
                facts = _FACTS[key] = _Facts(bool(known))
            # An address that never answered has no addrs row: -1 matches nothing.
            target_addr = -1 if addr is None else addr
            # The last minute read is read again: it may have had rows added
            # since. All read before any is taken in: a query stopped halfway
            # (the page asked for something else) must leave nothing half-read.
            for ttl, dest, answered, last in db.execute(
                    "SELECT ttl, max(addr = ?), max(recv > 0 OR addr = ?), max(minute) FROM minutes "
                    "WHERE run = ? AND minute >= ? GROUP BY ttl",
                    (target_addr, target_addr, run,
                     facts.through if facts.through is not None else -1)).fetchall():
                if dest and facts.dest is not None:
                    facts.dest.add(ttl)
                if answered:
                    facts.deepest = max(facts.deepest, ttl)
                facts.through = last if facts.through is None else max(facts.through, last)
            out[run] = facts
    return out


def _facts_cte(facts: Dict[int, _Facts]) -> Tuple[str, list]:
    """The facts as two tables a query can join: f(run, deepest, anyend) and
    d(run, ttl), the hops at which each run's destination answered."""
    f_rows = [(run, x.deepest, int(x.dest is None)) for run, x in facts.items()]
    d_rows = [(run, ttl) for run, x in facts.items() for ttl in sorted(x.dest or ())]
    sql = "WITH f(run, deepest, anyend) AS (VALUES " + ",".join(["(?,?,?)"] * len(f_rows)) + ")"
    args = [v for row in f_rows for v in row]
    if d_rows:
        sql += ", d(run, ttl) AS (VALUES " + ",".join(["(?,?)"] * len(d_rows)) + ")"
        args += [v for row in d_rows for v in row]
    else:
        sql += ", d(run, ttl) AS (SELECT 0, 0 WHERE 0)"
    return sql, args


def bucket_minutes(since: float, until: float, buckets: int = 600) -> int:
    """How many minutes each point of series() stands for."""
    lo, hi = int(since // 60), int(until // 60)
    return max(1, math.ceil((hi - lo + 1) / max(1, buckets)))


def _end_series(reader: Reader, target: str, since: float, until: float,
                buckets: int) -> Tuple[bool, List[Point], Tuple[int, ...], bool]:
    """The far end of the path, minute by minute: in each run's minute, the
    deepest hop probed, short of the hops past where anything ever answered
    (the first trace's one probe at each TTL out to the limit). That hop is
    the destination when the target's own address answered there.

    Returns (destination, points, (first hop, last hop), anything recorded).
    The destination's minutes when it has any in the range: the last hop's
    are a router's, and mixed in they would pass for the destination's."""
    db = reader._conn()
    if db is None:
        return False, [], (), False
    lo, hi = int(since // 60), int(until // 60)
    facts = _run_facts(reader, target, lo, hi)
    if not facts:
        return False, [], (), False
    width = bucket_minutes(since, until, buckets)
    cte, args = _facts_cte(facts)
    sql = (f"{cte}, e AS (SELECT m.run, m.minute, max(m.ttl) AS ttl FROM f "
           f"JOIN minutes m ON m.run = f.run AND m.minute BETWEEN ? AND ? "
           f"WHERE m.ttl <= f.deepest GROUP BY m.run, m.minute), "
           f"k AS (SELECT e.run, e.minute, e.ttl, (f.anyend OR EXISTS(SELECT 1 FROM d "
           f"WHERE d.run = e.run AND d.ttl = e.ttl)) AS dest FROM e JOIN f ON f.run = e.run) "
           f"SELECT k.dest, (m.minute - ?) / ? AS b, sum(m.sent), sum(m.recv), sum(m.rtt_sum), "
           f"min(m.rtt_min), max(m.rtt_max), sum(m.jit_sum), sum(m.jit_n), min(k.ttl), max(k.ttl) "
           f"FROM k JOIN minutes m ON m.run = k.run AND m.minute = k.minute AND m.ttl = k.ttl "
           f"GROUP BY k.dest, b ORDER BY k.dest, b")
    rows = db.execute(sql, args + [lo, hi, lo, width]).fetchall()
    if not rows:
        marks = ",".join("?" * len(facts))
        recorded = db.execute(f"SELECT 1 FROM minutes WHERE run IN ({marks}) AND minute BETWEEN ? AND ? "
                              f"LIMIT 1", [*facts, lo, hi]).fetchone() is not None
        return False, [], (), recorded
    dest = any(row[0] for row in rows)
    rows = [row for row in rows if bool(row[0]) == dest]
    points = [_point((lo + b * width) * 60.0, *rest[:7]) for _d, b, *rest in rows]
    first, last = min(row[-2] for row in rows), max(row[-1] for row in rows)
    return dest, points, (first,) if first == last else (first, last), True


def path_end(reader: Reader, target: str, since: float, until: float) -> End:
    """What the far end of the path did over the whole range, and what it
    was: the destination, or the last hop that answers."""
    dest, points, ttls, recorded = _end_series(reader, target, since, until, 1)
    if not points:
        return End(False, silent=recorded)
    return End(dest, points[0], ttls)


def series(reader: Reader, target: str, since: float, until: float,
           buckets: int = 600, ttl: Optional[int] = None) -> List[Point]:
    """One hop's latency and loss over the range, in at most ``buckets``
    points. ``ttl`` None means the far end of the path, whichever hop it was
    at the time, so a route that got longer or shorter is followed: the
    destination, or where it never answered the last hop that does (see
    path_end, which says which)."""
    db = reader._conn()
    if db is None:
        return []
    if ttl is None:
        return _end_series(reader, target, since, until, buckets)[1]
    lo, hi = int(since // 60), int(until // 60)
    width = bucket_minutes(since, until, buckets)
    sql = ("SELECT (m.minute - ?) / ? AS b, sum(m.sent), sum(m.recv), sum(m.rtt_sum), "
           "min(m.rtt_min), max(m.rtt_max), sum(m.jit_sum), sum(m.jit_n) "
           "FROM minutes m JOIN runs r ON r.id = m.run "
           "WHERE r.target = ? AND m.minute BETWEEN ? AND ? AND m.ttl = ? GROUP BY b ORDER BY b")
    return [_point((lo + b * width) * 60.0, *rest)
            for b, *rest in db.execute(sql, (lo, width, target, lo, hi, ttl))]


def hops(reader: Reader, target: str, since: float, until: float,
         trim: bool = False) -> List[HopRow]:
    """Every hop position in the range, with each router that answered there
    and how it did. A hop whose router changed (a reroute, load balancing)
    lists them all: the question "which router?" is answered here.

    ``trim``: without the hops past the deepest one at which anything ever
    answered in each run. The first trace sends one probe to every TTL out
    to the limit, and to a destination that never answers those are 18 to
    26 rows of one lost probe each, there only because nothing replied."""
    db = reader._conn()
    if db is None:
        return []
    lo, hi = int(since // 60), int(until // 60)
    if trim:
        facts = _run_facts(reader, target, lo, hi)
        if not facts:
            return []
        cte, args = _facts_cte(facts)
        rows = db.execute(
            f"{cte} SELECT m.ttl, a.addr, sum(m.sent), sum(m.recv), sum(m.rtt_sum), min(m.rtt_min), "
            f"max(m.rtt_max), sum(m.jit_sum), sum(m.jit_n), max(a.name) FROM f "
            f"JOIN minutes m ON m.run = f.run AND m.minute BETWEEN ? AND ? "
            f"JOIN addrs a ON a.id = m.addr WHERE m.ttl <= f.deepest "
            f"GROUP BY m.ttl, a.addr ORDER BY m.ttl", args + [lo, hi]).fetchall()
    else:
        rows = db.execute(
            "SELECT m.ttl, a.addr, sum(m.sent), sum(m.recv), sum(m.rtt_sum), min(m.rtt_min), "
            "max(m.rtt_max), sum(m.jit_sum), sum(m.jit_n), max(a.name) FROM minutes m "
            "JOIN runs r ON r.id = m.run JOIN addrs a ON a.id = m.addr "
            "WHERE r.target = ? AND m.minute BETWEEN ? AND ? GROUP BY m.ttl, a.addr ORDER BY m.ttl",
            (target, lo, hi)).fetchall()
    out: Dict[int, HopRow] = {}
    for ttl, addr, sent, recv, rtt_sum, rmin, rmax, jsum, jn, name in rows:
        hop = out.setdefault(ttl, HopRow(ttl, 0, 0))
        hop.sent += sent
        hop.recv += recv
        if addr:
            hop.routers.append(Router(addr, recv, rtt_sum / recv if recv else None, rmin, rmax,
                                      jsum / jn if jn else None, name))
    for hop in out.values():
        hop.routers.sort(key=lambda r: -r.recv)
    return [out[t] for t in sorted(out)]


@dataclass
class HopStat:
    """One hop of a range as trouble.rank and a Locator read a hop: its
    figures over the range, and its busiest router as the one at it."""
    ttl: int
    sent: int
    loss_pct: float
    avg: Optional[float]
    address: Optional[str]
    hostname: Optional[str]
    best_here: Optional[float]


def hop_stats(rows: List[HopRow]) -> List[HopStat]:
    """hops()'s rows as trouble.rank takes them. A hop's average is over
    all its routers' replies, as the live table's is."""
    out = []
    for hop in rows:
        recv = sum(r.recv for r in hop.routers if r.avg is not None)
        total = sum(r.avg * r.recv for r in hop.routers if r.avg is not None)
        first = hop.routers[0] if hop.routers else None
        out.append(HopStat(hop.ttl, hop.sent, hop.loss_pct, total / recv if recv else None,
                           first.addr if first else None, first.name if first else None,
                           first.rtt_min if first else None))
    return out


def where_trouble(rows: List[HopRow], where, reached: bool) -> str:
    """Where the trouble was over the range: the live Map's verdict
    (trouble.py), from the range's hop rows placed by ``where`` (a
    locating.Locator). ``reached``: the target's own address answered in
    the range (End.destination); otherwise the last row is a router. ""
    when nothing answered."""
    def place(v):
        w = where.view(v)
        return w.text, w.point

    stats = hop_stats(rows)
    ranked = trouble.rank(stats, place, reached)
    if ranked and ranked.probes < trouble.MIN_PROBES:
        # Its own words: the live text's "so far" reads oddly of a range that has ended.
        return (f"Too few probes in this range to say where the trouble was ({ranked.probes} at "
                f"the quietest hop; it takes {trouble.MIN_PROBES}).")
    return trouble.verdict(ranked, trouble.destination_silent(stats, reached))


ANCHOR_WINDOW = 3600.0      # seconds, at the end of a range: see named_routers


def named_routers(reader: Reader, since: float, until: float) -> List[tuple]:
    """Every target's routers that had a name, as ``(name, best round
    trip)``, over the last hour of the range: what locating.anchors checks
    the IP database's answers against. An hour, because a week of every
    target's minutes is millions of rows, and the anchors that matter are
    the quick ones near this computer, seen in any hour."""
    db = reader._conn()
    if db is None:
        return []
    lo = int(max(since, until - ANCHOR_WINDOW) // 60)
    return [tuple(r) for r in db.execute(
        "SELECT max(a.name), min(m.rtt_min) FROM minutes m JOIN addrs a ON a.id = m.addr "
        "WHERE m.minute BETWEEN ? AND ? AND m.rtt_min IS NOT NULL AND a.name IS NOT NULL "
        "AND a.name != '' GROUP BY m.addr", (lo, int(until // 60)))]


LIVE_S = 150.0      # nothing recorded for this long: the run isn't recording now


def _live_grace(options: Optional[str]) -> float:
    """How long a run may have recorded nothing and still be running: a
    minute's summary is written when the minute ends, and a target probed
    every five minutes only has one every five."""
    try:
        interval = float(json.loads(options or "{}").get("interval", 0.0))
    except (TypeError, ValueError, AttributeError):
        interval = 0.0
    return max(LIVE_S, 2 * interval + 60.0) if math.isfinite(interval) else LIVE_S


def segment_end(reader: Reader, seg, now: float) -> float:
    """When a route segment ended. One the recorder closed says so. One it
    never closed ended with whatever came next: the run's next segment, the
    run's end or, for a run that has no end either (the program crashed, or
    Windows restarted under it), the end of what it recorded. Only a run
    that is still recording is on its route until now: read as that, every
    open segment was, and a route last used a week ago took the credit for
    whatever the destination has done since."""
    if seg["end"] is not None:
        return seg["end"]
    ends = [t for t in (seg["next_start"], seg["run_ended"]) if t is not None]
    if ends:
        return max(seg["start"], min(ends))
    return max(seg["start"], _open_run_end(reader, seg["run"], seg["run_started"], seg["options"], now))


def _open_run_end(reader: Reader, run: int, started: float, options: Optional[str],
                  now: float) -> float:
    """Where a run nothing ended stops: now, while it is still recording,
    else the end of what it recorded."""
    grace = _live_grace(options)
    recorded = reader.recorded_until(run, started, now - grace)
    return now if now - recorded <= grace else max(started, recorded)


def monitored(reader: Reader, target: str, since: float, until: float,
              now: Optional[float] = None) -> List[Tuple[float, float]]:
    """When some run of ``target`` was recording within the range, as
    (start, end) spans in time order, overlaps merged (the window and the
    headless runner can both run one). Everything else in the range is time
    nobody was monitoring: no line belongs across it, and a chart that
    leaves it blank looks the same as a target that answered nothing.

    A run ends where it said it did; one nothing ended (the program
    crashed, Windows restarted under it) where its record does, unless it
    is still recording (segment_end's rule). Its end is never made up."""
    import time as _time
    now = _time.time() if now is None else now
    spans = []
    for run in reader.runs(target):
        start = run["started"]
        if start >= until:
            break                    # in time order: the rest began later still
        end = run["ended"]
        if end is None:
            end = _open_run_end(reader, run["id"], start, run["options"], now)
        start, end = max(start, since), min(end, until)
        if end > start:
            spans.append((start, end))
    merged: List[Tuple[float, float]] = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def not_monitored(spans: List[Tuple[float, float]], since: float,
                  until: float) -> List[Tuple[float, float]]:
    """The rest of the range: before the first span, between spans, after
    the last (``spans`` as monitored() returns them)."""
    out, at = [], since
    for start, end in spans:
        if start > at:
            out.append((at, start))
        at = max(at, end)
    if at < until:
        out.append((at, until))
    return out


def routes(reader: Reader, target: str, since: float, until: float,
           now: Optional[float] = None) -> List[RouteRow]:
    """Each route the target was on within the range: how long, what share,
    and how the destination did meanwhile, so a bad path stands out."""
    import time as _time
    now = _time.time() if now is None else now
    stored = {r["id"]: r for r in reader.routes(target)}
    rows: Dict[int, RouteRow] = {}
    for seg in reader.segments(target, since, until):
        start = max(since, seg["start"])
        end = min(until, segment_end(reader, seg, now))
        if end <= start or seg["route"] not in stored:
            continue
        r = stored[seg["route"]]
        row = rows.get(seg["route"])
        if row is None:
            row = rows[seg["route"]] = RouteRow(seg["route"], json.loads(r["hops"]), 0.0, 0.0,
                                                r["first"], [])
        row.seconds += end - start
        row.spans.append((start, end))
    total = sum(r.seconds for r in rows.values())
    for row in rows.values():
        row.share = row.seconds / total if total else 0.0
    if rows:
        # The end of the path, minute by minute (series' line), credited to
        # the route in use. Both are in time order, so one pass over each:
        # testing every minute against every span took 9.5 s for 30 days of
        # a path that flips every 5 minutes. Spans can overlap (two programs
        # on one target); a minute in more than one goes, as it always did,
        # to the route met first.
        rank = {rid: i for i, rid in enumerate(rows)}
        spans = sorted(((a, b, rank[rid]) for rid, row in rows.items() for a, b in row.spans))
        by_rank = list(rows.values())
        active: list = []
        nxt = 0
        for p in series(reader, target, since, until, buckets=10 ** 6):
            mid = p.t + 30
            while nxt < len(spans) and spans[nxt][0] <= mid:
                active.append(spans[nxt])
                nxt += 1
            active = [s for s in active if s[1] > mid]
            if active:
                row = by_rank[min(s[2] for s in active)]
                row.dest_sent += p.sent
                row.dest_recv += p.recv
                row.dest_rtt_sum += (p.avg or 0.0) * p.recv
    return sorted(rows.values(), key=lambda r: r.spans[0][0])


def describe_route(hops_: List[List[str]], names: Optional[Dict[str, str]] = None) -> str:
    """A route on one line: routers in hop order, "/" between load-balanced
    ones, "*" for a hop that never answered."""
    names = names or {}
    return "  >  ".join(" / ".join(names.get(a, a) for a in hop) or "*" for hop in hops_)
