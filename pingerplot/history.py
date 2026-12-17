"""The long-term record: everything a run measures, kept on disk.

Until 1.5 the only durable record was an opt-in CSV per target, set up by
typing a path, and everything else (the event list, which router answered at
which hop, the route a reroute replaced) lived in memory for about 25 minutes.
"What did the path do at 3 a.m. Tuesday?" had no answer.

This keeps one SQLite database (standard library ``sqlite3``) in the settings
folder, shared by every target and by the GUI and headless runner alike:

* ``probes``  -- every probe: when, which hop, which router answered, the RTT.
  The heaviest table (about 25 MB a day for a 15-hop target at 2.5 s), so it
  has the shortest retention.
* ``minutes`` -- one row per minute per hop per responding router: sent,
  received, min/avg/max RTT and jitter. Enough to answer "which router, which
  minute" long after the probes are gone, but 25 targets write about 40 MB of
  them a day.
* ``hours``   -- the same, one row per hour: rolled up from the minutes as
  each hour is a couple of hours old (see Recorder._roll_up). A year of a
  target is tens of MB, and the History page reads a long range from here
  in a fraction of the time the minutes take.
* ``events``  -- every event the run logged: alerts, clears, route changes,
  warnings, notes.
* ``routes``  -- each distinct path to a target (the routers known at every
  hop), and ``segments``: when a run was on which route. A route that comes
  back is recognised as the same one, so "it flips between these two paths"
  shows as two routes taking turns.
* ``runs``    -- what was monitored, how, and when.

Writes go through one background thread that batches them into transactions,
so a probe never waits on the disk. The database runs in WAL mode, so a crash
loses at most the last batch and readers (the History view) never block the
writer. Trouble (a damaged file, a full disk, a folder that can't be written)
is reported through :attr:`Recorder.problem` for the monitors to put in their
Events, never raised into the probing.
"""
from __future__ import annotations

import itertools
import json
import logging
import os
import queue
import sqlite3
import stat
import threading
import time
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

from .routes import compatible

# meta 'schema' is what a copy checks before it writes: a file whose number
# is higher than its own SCHEMA_VERSION was written by a newer PingerPlot,
# and it records nothing there (Recorder._open). So it goes up only for a
# change an older copy would write wrongly. A change older copies live with
# (a table they don't know) is counted in meta 'layout' instead: marked
# schema 2, the file would have turned off the recording of every 1.8 copy
# sharing it (a headless runner not yet updated beside an updated window).
SCHEMA_VERSION = 1
# 2: the hourly roll-up (``hours``, meta 'hours_until').
LAYOUT_VERSION = 2
DB_NAME = "history.sqlite3"

DEFAULTS = {
    "enabled": True,
    "probes": True, "probe_days": 7,
    "summaries": True, "summary_days": 365, "hour_days": 3650,
    "events": True, "event_days": 365,
    "routes": True,
    "max_mb": 1024,
}
# (key, lowest, highest): the Settings page's own limits.
_LIMITS = {"probe_days": (1, 365), "summary_days": (1, 3650), "hour_days": (1, 3650),
           "event_days": (1, 3650), "max_mb": (50, 100_000)}

_BATCH = 2000             # items per transaction at most
_BUSY_S = 10.0            # how long a statement waits for the other program's lock
_SET_UP_PAUSE_S = 0.05    # between tries at setting up a file another connection is busy with
# close() and flush() wait this much longer than a statement may wait for a
# lock: for the last batch after a wait that took all of _BUSY_S.
_LAST_BATCH_S = 5.0
_RETRY_S = 1.0            # a batch whose transaction couldn't begin is tried again after
_KEEP_MINUTES = 60        # minute summaries held in memory while writes fail
_MAX_NAMES = 10_000       # router names held while the file can't be written
_RUN_ITEMS = ("begin", "target_ip", "route", "end", "name", "clear",   # never dropped: see note()
              "retention")
# How long each kind is kept, and the size limit: one setting for the file,
# shared by the window and the headless runner (see Recorder's ``follow``).
RETENTION = ("probe_days", "summary_days", "hour_days", "event_days", "max_mb")
_REOPEN_S = (20.0, 300.0)  # a file that can't be opened is tried again: first after, at most every
_MAINTAIN_EVERY_S = 3600  # retention and the size cap, hourly (and at open)
_CLOCK_AHEAD_S = 86400.0  # the clock this far ahead of the time that passed: nothing deleted by age
_CAP_TABLES = (("probes", "t"), ("minutes", "minute"), ("hours", "hour"), ("events", "t"))
# What a row takes on disk, its index entries included, as measured on a
# real history (2026-12; hours, 76, on a synthetic year, rounded up): what
# the size cap weighs the tables by. Events vary with their text; they are
# rarely the bulk.
_ROW_BYTES = {"probes": 54, "minutes": 95, "hours": 80, "events": 150}
# The hourly roll-up: an hour is rolled up once it has been over this long,
# so that minutes written late (kept in memory while the file couldn't be
# written, up to _KEEP_MINUTES) are in it.
ROLL_LAG_S = 2 * 3600
_ROLL_HOURS = 24          # hours of minutes rolled up per transaction, to start with
_ROLL_TARGET_S = 0.5      # ... adjusted so that one takes about this long
NO_REPLY = 0              # addrs id for a probe nobody answered
MAX_QUEUED = 100_000      # probes/events waiting for the writer (~4 h of one 15-hop target)


class _Damaged(sqlite3.DatabaseError):
    """Damage this module found by itself, not SQLite."""


def _schema(value) -> int:
    """The file's schema number; anything else is a damaged file."""
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise _Damaged(f"its schema version reads {value!r}") from exc


def _is_damage(exc: BaseException) -> bool:
    """Whether an error says the file itself is damaged, so that keeping it
    aside and starting a new one is the way on. SQLite's "malformed" and
    "not a database" only: a read-only or locked file, a full disk and an
    I/O error are a healthy history that can't be written just now."""
    if isinstance(exc, _Damaged):
        return True
    if type(exc) is not sqlite3.DatabaseError:
        return False                 # OperationalError and the rest
    code = getattr(exc, "sqlite_errorcode", None)        # Python 3.11 on
    if code is not None:
        return code & 0xFF in (11, 26)                   # SQLITE_CORRUPT, SQLITE_NOTADB
    text = str(exc).lower()
    return "malformed" in text or "not a database" in text


def _is_busy(exc: BaseException) -> bool:
    """Whether an error is another connection holding the file (SQLITE_BUSY,
    SQLITE_LOCKED): one to wait out, not to give up on."""
    if not isinstance(exc, sqlite3.OperationalError):
        return False
    code = getattr(exc, "sqlite_errorcode", None)        # Python 3.11 on
    if code is not None:
        return code & 0xFF in (5, 6)                     # SQLITE_BUSY, SQLITE_LOCKED
    text = str(exc).lower()
    return "locked" in text or "busy" in text


def _wrong_shape(exc: BaseException) -> bool:
    """At open only: the file is a database, but its tables aren't a
    history's (SQLite's plain "SQL error": no such column, no such table).
    It will never open, so it is set aside like a damaged one."""
    if not isinstance(exc, sqlite3.OperationalError):
        return False
    code = getattr(exc, "sqlite_errorcode", None)        # Python 3.11 on
    if code is not None:
        return code & 0xFF == 1                          # SQLITE_ERROR
    text = str(exc).lower()
    return "no such" in text or "has no column" in text


def _why(exc: BaseException) -> str:
    """What stops the file being written, in words (SQLite's own follow)."""
    text = str(exc)
    low = text.lower()
    # SQLite gives the -wal and -shm files it makes the database's own
    # permissions on Linux and macOS: making the database writable again
    # leaves them read-only, and the same error.
    for sign, words in (("readonly", "it, or the -wal or -shm file beside it, is read-only"),
                        ("locked", "another program has it locked"),
                        ("full", "the disk is full"), ("i/o", "the disk reported an error")):
        if sign in low:
            return f"{words} ({text})"
    return text

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS runs(
    id INTEGER PRIMARY KEY,
    target TEXT NOT NULL,
    target_ip TEXT,
    mode TEXT NOT NULL,
    port INTEGER,
    options TEXT NOT NULL,
    started REAL NOT NULL,
    ended REAL,
    program TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS runs_target ON runs(target, started);
CREATE TABLE IF NOT EXISTS addrs(id INTEGER PRIMARY KEY, addr TEXT NOT NULL UNIQUE, name TEXT);
CREATE TABLE IF NOT EXISTS probes(
    run INTEGER NOT NULL,
    t REAL NOT NULL,
    round INTEGER NOT NULL,
    ttl INTEGER NOT NULL,
    addr INTEGER NOT NULL,
    rtt REAL,
    status INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS probes_t ON probes(t);
CREATE TABLE IF NOT EXISTS minutes(
    run INTEGER NOT NULL,
    minute INTEGER NOT NULL,
    ttl INTEGER NOT NULL,
    addr INTEGER NOT NULL,
    sent INTEGER NOT NULL,
    recv INTEGER NOT NULL,
    rtt_sum REAL NOT NULL,
    rtt_min REAL,
    rtt_max REAL,
    jit_sum REAL NOT NULL,
    jit_n INTEGER NOT NULL,
    UNIQUE(run, minute, ttl, addr)
);
CREATE INDEX IF NOT EXISTS minutes_minute ON minutes(minute);
CREATE TABLE IF NOT EXISTS events(
    run INTEGER,
    t REAL NOT NULL,
    kind TEXT NOT NULL,
    text TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS events_t ON events(t);
CREATE TABLE IF NOT EXISTS routes(
    id INTEGER PRIMARY KEY,
    target TEXT NOT NULL,
    dest TEXT,
    hops TEXT NOT NULL,
    first REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS routes_target ON routes(target);
CREATE TABLE IF NOT EXISTS segments(
    run INTEGER NOT NULL,
    route INTEGER NOT NULL,
    start REAL NOT NULL,
    end REAL
);
CREATE INDEX IF NOT EXISTS segments_start ON segments(start);
CREATE TABLE IF NOT EXISTS hours(
    run INTEGER NOT NULL,
    hour INTEGER NOT NULL,
    ttl INTEGER NOT NULL,
    addr INTEGER NOT NULL,
    sent INTEGER NOT NULL,
    recv INTEGER NOT NULL,
    rtt_sum REAL NOT NULL,
    rtt_min REAL,
    rtt_max REAL,
    jit_sum REAL NOT NULL,
    jit_n INTEGER NOT NULL,
    UNIQUE(run, hour, ttl, addr)
);
CREATE INDEX IF NOT EXISTS hours_hour ON hours(hour);
"""


def normalize(raw) -> dict:
    """Recording options from settings.json, every value present and in range.

    A hand-edited or older settings file must not be able to stop the app or
    turn retention into "delete everything": anything unusable falls back to
    its default."""
    out = dict(DEFAULTS)
    if not isinstance(raw, dict):
        return out
    for key, default in DEFAULTS.items():
        value = raw.get(key, default)
        if isinstance(default, bool):
            out[key] = value if isinstance(value, bool) else default
            continue
        try:
            value = int(value)
        except (TypeError, ValueError, OverflowError):
            continue
        lo, hi = _LIMITS[key]
        out[key] = max(lo, min(value, hi))
    return out


def default_dir() -> Path:
    from . import settings
    return settings.config_dir() / "history"


def _is_link(path: Path) -> bool:
    """A symlink, or on Windows any reparse point (a junction too, which
    os.path.islink misses before Python 3.12)."""
    try:
        st = os.lstat(path)
    except OSError:
        return False
    if stat.S_ISLNK(st.st_mode):
        return True
    return bool(getattr(st, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))


def disk_bytes(folder: Optional[os.PathLike] = None) -> int:
    """What the history takes on disk, its write-ahead log included."""
    base = (Path(folder) if folder is not None else default_dir()) / DB_NAME
    total = 0
    for suffix in ("", "-wal", "-shm"):
        try:
            total += os.stat(str(base) + suffix).st_size
        except OSError:
            pass
    return total


def age_text(seconds: float) -> str:
    """How far back, in the unit that reads best: hours under two days."""
    minutes = max(0.0, seconds) / 60
    if minutes < 60:
        n = max(1, round(minutes))
        return f"{n} minute{'s' if n != 1 else ''}"
    if minutes < 48 * 60:
        n = round(minutes / 60)
        return f"{n} hour{'s' if n != 1 else ''}"
    days = minutes / 1440
    return f"{days:.1f} days" if days < 10 else f"{days:.0f} days"


def _steady() -> float:
    """Time that has passed, to check the wall clock against: the clock
    that counts a suspend too where there is one (Linux's boot time; its
    monotonic clock stops while suspended), else the monotonic clock."""
    boot = getattr(time, "CLOCK_BOOTTIME", None)
    if boot is not None:
        try:
            return time.clock_gettime(boot)
        except OSError:
            pass
    return time.monotonic()


def _recorded_until(db: sqlite3.Connection, run: int, started: float,
                    recent: Optional[float] = None, whole: bool = False) -> float:
    """Where a run's record ends: its last probe where probes are kept,
    else the end of the last minute it summarized (its start, with neither).
    For a run nothing ended: the program crashed, or was stopped under it.

    Without summaries (turned off, or the run didn't live a minute) probes
    are all there is, and they are only indexed by time: the search is the
    run's first three minutes, plus everything from ``recent`` on (enough
    to tell that it is still recording), or with ``whole`` all of it."""
    def last_probe(lo: float, hi: float = 1e18) -> Optional[float]:
        return db.execute("SELECT max(t) FROM probes WHERE run = ? AND t >= ? AND t < ?",
                          (run, lo, hi)).fetchone()[0]

    minute = db.execute("SELECT max(minute) FROM minutes WHERE run = ?", (run,)).fetchone()[0]
    if minute is not None:
        # Probes are written at once, a minute's summary when it ends: the
        # probes of the minute that was cut short follow the last summary.
        return last_probe(minute * 60.0, (minute + 3) * 60.0) or (minute + 1) * 60.0
    if recent is not None and recent > started:
        t = last_probe(recent)
        if t is not None:
            return t
    return last_probe(started, 1e18 if whole else started + 180.0) or started


def open_recorder(saved: dict, program: str) -> Optional["Recorder"]:
    """The recorder the GUI or headless runner should use, from its saved
    settings' ``recording`` section, or None when recording is turned off.

    The headless runner keeps the history as long as the window's Settings
    say (published in the file), except for what its own config sets: with
    its defaults it deleted everything past 7 days from a window set to
    keep 90."""
    raw = saved.get("recording") if isinstance(saved, dict) else None
    options = normalize(raw)
    if not options["enabled"]:
        return None
    follow = () if program == "gui" else [k for k in RETENTION
                                          if not (isinstance(raw, dict) and k in raw)]
    return Recorder(options=options, program=program, follow=follow).start()


class _Backoff:
    """When to try something again: after ``first`` seconds, doubling to
    ``most``."""

    def __init__(self, first: float, most: float) -> None:
        self.first, self.most = first, most
        self.wait = 0.0
        self.at = 0.0

    def failed(self) -> None:
        self.wait = min(self.most, self.wait * 2) if self.wait else self.first
        self.at = time.monotonic() + self.wait

    def reset(self) -> None:
        self.wait = 0.0

    def due(self) -> bool:
        return time.monotonic() >= self.at


class _Run:
    """A run in progress as the writer knows it: enough to write its row
    and its route again, in a file that hasn't got them."""
    __slots__ = ("target", "mode", "port", "options", "started", "target_ip", "hops", "hops_t",
                 "ended", "row", "seg", "dirty", "rerouted")

    def __init__(self, target: str, mode: str, port: Optional[int], options: str,
                 started: float) -> None:
        self.target, self.mode, self.port = target, mode, port
        self.options = options               # as JSON
        self.started = started
        self.target_ip: Optional[str] = None
        self.hops: Optional[List[List[str]]] = None     # the route it is on, since hops_t
        self.hops_t = 0.0
        self.ended: Optional[float] = None   # set once it has ended, until that is on disk
        self.row: Optional[int] = None       # its runs.id, when the file has the row
        self.seg: Optional[Tuple[int, int]] = None      # its open segment: (rowid, route id)
        self.dirty = True                    # the file may not match the above
        self.rerouted = False                # ... nor the segment it is on, its route


class _Minute:
    """Accumulates one (run, minute, ttl, responder) row."""
    __slots__ = ("sent", "recv", "rtt_sum", "rtt_min", "rtt_max", "jit_sum", "jit_n")

    def __init__(self) -> None:
        self.sent = self.recv = self.jit_n = 0
        self.rtt_sum = self.jit_sum = 0.0
        self.rtt_min: Optional[float] = None
        self.rtt_max: Optional[float] = None


class Recorder:
    """Owns the database and the one thread that writes to it.

    Every public method is safe to call from any thread and returns at once.
    If the database cannot be opened the recorder stays usable and records
    nothing; :attr:`problem` says why.
    """

    def __init__(self, folder: Optional[os.PathLike] = None, options: Optional[dict] = None,
                 program: str = "gui", clock=time.time, follow: Iterable[str] = ()) -> None:
        self.folder = Path(folder) if folder is not None else default_dir()
        self.path = self.folder / DB_NAME
        self.options = normalize(options)
        self.program = program
        # Retention is one setting for the file, which both programs clean
        # up: whichever did last decided it. The window's Settings are the
        # place it's set, so the window publishes its choice in the file
        # (meta 'retention'), and ``follow`` names the keys a headless runner
        # takes from there, at each clean-up, rather than from its config.
        self._publish = program == "gui"
        self._follow = tuple(k for k in follow if k in RETENTION)
        self._clock = clock
        self._q: "queue.Queue[tuple]" = queue.Queue()
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self.problem = ""          # the latest trouble, for the monitors' Events
        self.problem_kind = "warn"  # its event kind ("info" for a recovery)
        self.problem_seq = 0       # bumped with each new problem
        self._closed = False
        self._dropping = False     # probes are being dropped (see _put_bulk)
        self._off_reason = ""      # why the file couldn't be opened, while it can't
        self._damage: Optional[BaseException] = None   # a damaged file not yet set aside
        self._capped_told: set = set()   # kinds of data the size limit was said to be deleting
        self._steady = _steady
        self._aged_at: Optional[Tuple[float, float]] = None   # the last age clean-up: (clock, _steady)
        self._clock_told = False         # the clean-up is held for a clock that jumped, and said so
        self._rolling = False            # hours of minutes still to roll up (see _roll_up)
        self._roll_hours = _ROLL_HOURS   # hours rolled up in one transaction
        self._roll_told = False          # a roll-up failed, and that was said
        # A run's handle is issued here, not by the database: waiting for a
        # row id would block the monitor whenever the writer is busy (an
        # hourly clean-up of a large file), and a run that gave up waiting
        # would go unrecorded without a word. The writer maps handles to ids.
        self._handles = itertools.count(1)

    # --- life cycle ---------------------------------------------------------
    def start(self) -> "Recorder":
        if self._thread is None:
            self._thread = threading.Thread(target=self._writer, name="history", daemon=True)
            self._thread.start()
        return self

    def close(self, timeout: Optional[float] = None) -> None:
        """Write everything queued, the open minutes included, then stop.

        By default it waits long enough for a write that has to wait out the
        other program's lock (_BUSY_S) and then do the last batch. It waited
        10 s, as long as that wait alone: a writer that got the file at 9 s
        was cut off, and the window, exiting, lost its last minutes. SQLite
        on Windows sometimes takes 10 s over a statement or a close that
        nothing else is holding up (seen on the development PC, with one
        connection and no PingerPlot code), and the tests then read the file
        before the writer was done (the 2026-12 flakes)."""
        if self._thread is None or self._closed:
            return
        self._closed = True
        self._q.put(("close",))
        self._thread.join(_BUSY_S + _LAST_BATCH_S if timeout is None else timeout)

    def flush(self, timeout: Optional[float] = None) -> bool:
        """Wait until everything queued so far is on disk (for tests and for
        reads that must see the latest data), by default as long as close()."""
        if self._thread is None or self._closed:
            return False
        done = threading.Event()
        self._q.put(("flush", done))
        return done.wait(_BUSY_S + _LAST_BATCH_S if timeout is None else timeout)

    def save_now(self, timeout: float = 2.0) -> bool:
        """Put everything measured so far on disk, the minute in progress
        included, and wait (briefly) for it. For when Windows ends the
        session: the process is about to be stopped without close() ever
        running. Not a close, because a shutdown can be called off and the
        targets must then still be recording."""
        if self._thread is None or self._closed:
            return False
        done = threading.Event()
        self._q.put(("flush", done, True))
        return done.wait(timeout)

    def _report(self, text: str, kind: str = "warn") -> None:
        logging.getLogger("pingerplot.history").log(logging.WARNING if kind == "warn" else logging.INFO, text)
        with self._lock:
            self.problem = text
            self.problem_kind = kind
            self.problem_seq += 1

    @property
    def follows(self) -> Tuple[str, ...]:
        """The retention keys taken from what the window published."""
        return self._follow

    # --- what monitors call -------------------------------------------------
    def set_options(self, options) -> None:
        """New recording options from the Settings page; they apply from the
        next write (and retention from the next clean-up, the other
        program's too)."""
        self.options = normalize(options)
        if self._publish and self._thread is not None and not self._closed:
            self._q.put(("retention",))

    def begin_run(self, target: str, mode: str, port: Optional[int],
                  options: dict) -> Optional[int]:
        """Register a run and return its handle for the calls below, or None
        when nothing is being recorded."""
        if self._thread is None or self._closed:
            return None
        run = next(self._handles)
        self._q.put(("begin", run, target, mode, port, options, self._clock()))
        return run

    def set_target_ip(self, run: Optional[int], ip: Optional[str]) -> None:
        if run is not None:
            self._q.put(("target_ip", run, ip))

    def probe(self, run: Optional[int], t: float, round_no: int, ttl: int,
              addr: Optional[str], rtt: Optional[float], status: int) -> None:
        if run is not None:
            self._put_bulk(("probe", run, t, round_no, ttl, addr, rtt, status))

    def event(self, run: Optional[int], t: float, kind: str, text: str) -> None:
        if self.options["events"] and not self._closed:
            self._put_bulk(("event", run, t, kind, text))

    def _put_bulk(self, item: tuple) -> None:
        """Queue a probe or an event, unless MAX_QUEUED are already waiting:
        then the writer has stopped or can't keep up, and an unbounded queue
        would only grow (about half a million probes a day per target) until
        memory ran out. Runs, routes and names are never dropped."""
        waiting = self._q.qsize()
        if waiting >= MAX_QUEUED:
            if not self._dropping:
                self._dropping = True
                self._report("History recording is falling behind: some probes and events "
                             "aren't being recorded.")
            return
        if self._dropping and waiting < MAX_QUEUED // 2:
            self._dropping = False
            self._report("History recording has caught up.", kind="info")
        self._q.put(item)

    def route(self, run: Optional[int], t: float, hops: List[List[str]]) -> None:
        """The run is on this route from ``t`` (each hop's known routers)."""
        if run is not None and self.options["routes"]:
            self._q.put(("route", run, t, [list(h) for h in hops]))

    def clear(self) -> None:
        """Delete everything recorded (the file stays, empty). Runs in
        progress carry on into the emptied history."""
        if self._thread is not None and not self._closed:
            self._q.put(("clear",))

    def name(self, addr: Optional[str], name: Optional[str]) -> None:
        """A router's DNS name ("" for none), so the history can say what
        and where it was long after the run."""
        if addr and name is not None and self._thread is not None and not self._closed:
            self._q.put(("name", None, addr, name))

    def end_run(self, run: Optional[int]) -> None:
        if run is not None:
            self._q.put(("end", run, self._clock()))

    # --- the writer thread --------------------------------------------------
    def _off(self, text: str) -> None:
        """Say why nothing is being recorded, once: the open is tried again
        every few minutes, and the same reason each time is no news."""
        if text != self._off_reason:
            self._off_reason = text
            self._report(text)

    def _open(self, damaged: Optional[BaseException] = None) -> Optional[sqlite3.Connection]:
        """The database, ready to write, or None with the reason reported
        (the write loop then tries again later). ``damaged``: the error that
        showed the file to be damaged, when a write met it."""
        again = "PingerPlot will try again every few minutes"
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            self._off(f"History recording is off: can't create {self.folder} ({exc})")
            return None
        # Never write through a link. Run as administrator (which full TCP/UDP
        # traceroute needs), PingerPlot would otherwise create and rewrite
        # files wherever a link that any program running as you can plant
        # here points: the reason the elevated app ignores a saved log path.
        for path in (self.folder, self.path):
            if _is_link(path):
                self._off(f"History recording is off: {path} is a link or junction, "
                          f"and PingerPlot won't write through one")
                return None
        damaged = damaged or self._damage
        kept = ""               # what became of a damaged file, for the report
        for attempt in (1, 2):
            if damaged is not None:
                # Damaged: keep it for whoever wants to recover it, start afresh.
                self._damage = damaged
                aside = self._set_aside()
                if aside is None:
                    self._off(f"The history database is damaged ({damaged}) and can't be moved "
                              f"aside while another program has it open. Recording is off; "
                              f"{again}.")
                    return None
                kept = f"The history database was damaged ({damaged}). It was kept as {aside.name}"
                damaged = self._damage = None
            try:
                db = self._set_up()
            except sqlite3.Error as exc:
                if (attempt == 1 and not kept and (_is_damage(exc) or _wrong_shape(exc))
                        and self.path.exists()):
                    damaged = exc
                    continue
                # Anything else is a history that can't be written just now:
                # read-only, locked by the other program for longer than a
                # statement waits, on a full or failing disk. Set aside as
                # "damaged", a healthy file's whole record vanished from the
                # History page (2026-12 review, B2).
                if kept:
                    self._off(f"{kept}, but a new one couldn't be started: {_why(exc)}. {again}.")
                else:
                    self._off(f"History recording is off: can't open {self.path}: {_why(exc)}. "
                              f"The file was left as it is, and {again}.")
                return None
            if db is None:
                return None          # a newer PingerPlot's file: _set_up said so
            if kept:
                self._report(f"{kept} and a new one started.")
            elif self._off_reason:
                self._report("History recording is on again.", kind="info")
            self._off_reason = ""
            return db
        return None

    def _set_up(self) -> Optional[sqlite3.Connection]:
        """Connect, and make the file ready to write: WAL, the tables, the
        marks. None for a file a newer PingerPlot wrote (said why); raises
        sqlite3.Error, with nothing left open, for a file that can't be.

        Another connection holding the file is waited out here for as long
        as a statement waits for it (_BUSY_S). SQLite waits by itself for
        most locks, but not for one it can't wait for without risking a
        deadlock: a switch to WAL meets a connection that is writing in the
        old mode, which is what the other program is doing while it creates
        the file, and fails at once. The window and the headless runner
        starting together on a new file then left one of them recording
        nothing for 20 s (_REOPEN_S), and what it measured meanwhile was
        lost (CI, 2026-12: test_a_minute_in_two_overlapping_spans_counts_once)."""
        deadline = time.monotonic() + _BUSY_S
        while True:
            db = None
            try:
                db = sqlite3.connect(self.path, timeout=_BUSY_S, isolation_level=None,
                                     check_same_thread=False)
                # No integrity check here: on a 1 GB file it takes seconds. A
                # file that isn't a database fails on the first statement
                # below; damage found later is handled where it's met.
                # auto_vacuum only takes effect on a database with no tables
                # yet, which is exactly when it's needed: retention deletes
                # then give pages back instead of the file only ever growing.
                # A database file is data, not code: no schema-defined
                # function with side effects may run on our behalf.
                db.execute("PRAGMA trusted_schema = OFF")
                db.execute("PRAGMA auto_vacuum = INCREMENTAL")
                db.execute("PRAGMA journal_mode = WAL")
                db.execute("PRAGMA synchronous = NORMAL")
                # Before anything is made in it: a newer PingerPlot's file
                # gets none of this version's tables (and is never taken for
                # a damaged one because they don't fit it).
                version = None
                if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                              "AND name='meta'").fetchone():
                    version = db.execute("SELECT value FROM meta WHERE key='schema'").fetchone()
                if version is not None and _schema(version[0]) > SCHEMA_VERSION:
                    db.close()
                    self._off(f"History recording is off: {self.path} was written by a newer "
                              f"PingerPlot (schema {version[0]})")
                    return None
                db.executescript(_SCHEMA)
                if version is None:
                    db.execute("INSERT OR IGNORE INTO meta VALUES('schema', ?)",
                               (str(SCHEMA_VERSION),))
                # The hourly table is made above in a file from before it
                # (1.8 and older, which go on writing to it unharmed). Its
                # roll-up starts from the oldest minute (_roll_up), so the
                # hours of the history already recorded fill in too.
                layout = db.execute("SELECT value FROM meta WHERE key='layout'").fetchone()
                try:
                    layout = int(layout[0]) if layout is not None else 1
                except ValueError:
                    layout = 1           # not a number this program wrote: written again
                if layout < LAYOUT_VERSION:
                    db.execute("INSERT OR REPLACE INTO meta VALUES('layout', ?)",
                               (str(LAYOUT_VERSION),))
                db.execute("INSERT OR IGNORE INTO addrs(id, addr) VALUES(?, '')", (NO_REPLY,))
                # Router names came after the first files were made: add the
                # column to a file that doesn't have it.
                cols = {row[1] for row in db.execute("PRAGMA table_info(addrs)")}
                if "name" not in cols:
                    db.execute("ALTER TABLE addrs ADD COLUMN name TEXT")
                self._close_abandoned(db)
                return db
            except sqlite3.Error as exc:
                if db is not None:
                    try:
                        db.close()
                    except sqlite3.Error:
                        pass
                if not _is_busy(exc) or time.monotonic() >= deadline:
                    raise
            time.sleep(_SET_UP_PAUSE_S)

    def _close_abandoned(self, db: sqlite3.Connection) -> None:
        """End the runs this program left open: it crashed, Windows restarted
        with it in the tray, Task Scheduler ended the runner. Each ends where
        its record does, and the route segment it was on with it. Left open
        they read as "still on that route", for as long as the file lives.

        Only this program's: the other one (the window, or the headless
        runner) may be running, with runs of its own in progress. A second
        copy of this same program that is running gets its runs back (see
        ``revive`` in the write loop)."""
        try:
            stale = db.execute("SELECT id, started FROM runs WHERE ended IS NULL AND program = ?",
                               (self.program,)).fetchall()
            if not stale:
                return
            now = self._clock()
            db.execute("BEGIN IMMEDIATE")
            for run, started in stale:
                end = _recorded_until(db, run, started, whole=not self.options["summaries"])
                end = max(started, min(now, end))
                # A segment before the run's last one (left open by a write
                # that failed) ends where the next one began.
                db.execute(
                    "UPDATE segments SET end = coalesce("
                    "(SELECT min(n.start) FROM segments n WHERE n.run = segments.run "
                    "AND n.start > segments.start), max(start, ?)) WHERE run = ? AND end IS NULL",
                    (end, run))
                db.execute("UPDATE runs SET ended = ? WHERE id = ?", (end, run))
            db.execute("COMMIT")
        except sqlite3.Error as exc:
            # Not worth losing the recording over: reading copes with a run
            # nothing ended, and the next start tries again.
            try:
                db.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            logging.getLogger("pingerplot.history").warning(
                "couldn't close the runs left open last time (%s)", exc)

    def _set_aside(self) -> Optional[Path]:
        """Move the damaged file out of the way, its write-ahead log with
        it. None when it can't be moved: on Windows, for as long as any
        program has it open."""
        stamp = time.strftime("%Y%m%d-%H%M%S")
        aside = self.path.with_name(f"{DB_NAME}.damaged-{stamp}")
        try:
            os.replace(self.path, aside)
        except FileNotFoundError:
            pass
        except OSError:
            return None
        for suffix in ("-wal", "-shm"):
            src = Path(str(self.path) + suffix)
            if src.exists():
                try:
                    os.replace(src, Path(str(aside) + suffix))
                except OSError:
                    pass
        return aside

    def _writer(self) -> None:
        try:
            self._write_loop()
        except Exception as exc:
            self._report(f"History recording stopped ({type(exc).__name__}: {exc}); "
                         f"restart PingerPlot to record again.")
            raise

    def _write_loop(self) -> None:
        db = self._open()
        reopen = _Backoff(*_REOPEN_S)      # for a file that couldn't be opened
        if db is None:
            reopen.failed()
        addr_ids: Dict[str, int] = {"": NO_REPLY}
        live: Dict[int, _Run] = {}         # handle -> the run, until its end is on disk
        # (handle, minute, ttl, router). By handle and address, not their
        # ids in the file: a row made in a transaction that failed isn't
        # there afterwards, and its id goes to the next one made.
        minutes: Dict[Tuple[int, int, int, str], _Minute] = {}
        last_rtt: Dict[Tuple[int, int, str], float] = {}   # (handle, ttl, router): its last reply
        names: Dict[str, str] = {}         # router names not on disk yet
        flushed: set = set()               # minutes the transaction in progress wrote
        finished: List[int] = []           # runs whose end it wrote
        clear_due = False                  # a Clear history not on disk yet
        publish_due = self._publish        # the retention to put in the file (see __init__)
        resync = False                     # what the file has of each run must be read back
        next_maint = 0.0
        write_failing = False

        def addr_id(addr: Optional[str]) -> int:
            if not addr:
                return NO_REPLY
            aid = addr_ids.get(addr)
            if aid is None:
                db.execute("INSERT OR IGNORE INTO addrs(addr) VALUES(?)", (addr,))
                aid = db.execute("SELECT id FROM addrs WHERE addr=?", (addr,)).fetchone()[0]
                addr_ids[addr] = aid
            return aid

        def note(item: tuple) -> None:
            """What a run's own item (begin, address, route, end), a router
            name or a Clear changes in what the writer knows. No file
            involved: this also happens while it can't be written, so that
            a target started, rerouted or stopped meanwhile is recorded as
            that once it can."""
            nonlocal clear_due, publish_due
            op = item[0]
            if op == "retention":
                publish_due = self._publish
                return
            if op == "begin":
                _, handle, target, mode, port, options, t = item
                if handle not in live:
                    live[handle] = _Run(target, mode, port,
                                        json.dumps(options, sort_keys=True, default=str), t)
                return
            if op == "clear":
                clear_due = True
                return
            if op == "name":
                if item[2] in names or len(names) < _MAX_NAMES:
                    names[item[2]] = item[3]
                return
            run = live.get(item[1])
            if run is None or run.ended is not None:
                return               # its run has ended, or was never known
            if op == "target_ip":
                run.target_ip = item[2]
            elif op == "route":
                run.hops, run.hops_t = item[3], item[2]
                run.rerouted = True
            elif op == "end":
                run.ended = item[2]
            run.dirty = True

        def remember(items: Iterable[tuple], count_probes: bool = False) -> None:
            """Take in what a batch says without writing any of it."""
            for item in items:
                if item[0] in _RUN_ITEMS:
                    try:
                        note(item)
                    except Exception:  # an item that can't even be noted is that run's loss alone
                        pass
                elif count_probes and item[0] == "probe":
                    tally(item)

        def write_route(run: _Run) -> None:
            """Put the run on its route in the file: the stored route this
            one matches (widened, if this one shows more load balancing) or
            a new one, and a segment on it from when the run took it."""
            hops, t = run.hops, run.hops_t
            route_id = None
            known = db.execute("SELECT id, hops FROM routes WHERE target=? AND dest IS ? ORDER BY id",
                               (run.target, run.target_ip)).fetchall()
            if run.seg is not None:
                # The route it is on first: written again after a failed
                # batch, the run must not move to an older route that has
                # since widened to match.
                known.sort(key=lambda row: row[0] != run.seg[1])
            for rid, stored in known:
                try:
                    old = json.loads(stored)
                    same = compatible(old, hops)
                except (ValueError, TypeError):
                    continue             # not a route as this program writes them
                if same:
                    route_id = rid
                    merged = [sorted(set(a) | set(b)) for a, b in zip(old, hops)]
                    if merged != old:    # more load balancing seen: widen it
                        db.execute("UPDATE routes SET hops=? WHERE id=?",
                                   (json.dumps(merged), rid))
                    break
            if route_id is None:
                route_id = db.execute(
                    "INSERT INTO routes(target, dest, hops, first) VALUES(?,?,?,?)",
                    (run.target, run.target_ip, json.dumps(hops), t)).lastrowid
            if run.seg is None or run.seg[1] != route_id:
                if run.seg is not None:
                    db.execute("UPDATE segments SET end=? WHERE rowid=?", (t, run.seg[0]))
                seg = db.execute("INSERT INTO segments(run, route, start) VALUES(?,?,?)",
                                 (run.row, route_id, t)).lastrowid
                run.seg = (seg, route_id)

        def settle(handle: int, run: _Run) -> None:
            """Bring the file in line with what is known of a run: its row
            (written now if the file doesn't have it: the run began while it
            couldn't be written, or the file is a new one), its address, the
            route it is on, its end."""
            if run.row is None:
                run.row = db.execute(
                    "INSERT INTO runs(target, target_ip, mode, port, options, started, program) "
                    "VALUES(?,?,?,?,?,?,?)",
                    (run.target, run.target_ip, run.mode, run.port, run.options, run.started,
                     self.program)).lastrowid
                run.seg = None
            else:
                db.execute("UPDATE runs SET target_ip=? WHERE id=?", (run.target_ip, run.row))
            if run.hops is not None and (run.rerouted or run.seg is None):
                write_route(run)
                run.rerouted = False
            run.dirty = False
            if run.ended is not None:
                if run.seg is not None:
                    db.execute("UPDATE segments SET end=? WHERE rowid=?", (run.ended, run.seg[0]))
                    run.seg = None
                flush_minutes(handle=handle)
                db.execute("UPDATE runs SET ended=? WHERE id=?", (run.ended, run.row))
                finished.append(handle)      # it leaves ``live`` once this is on disk

        def verify(run: _Run) -> None:
            """After a batch that failed: is the run's row in the file, and
            which segment is it on there? What the failed batch wrote of
            either is gone. (Taken on trust, a route change then opened a
            second segment and the first was never closed.)"""
            if run.row is None:
                return
            if not db.execute("SELECT 1 FROM runs WHERE id=?", (run.row,)).fetchone():
                run.row = run.seg = None
                return
            seg = db.execute("SELECT rowid, route FROM segments WHERE run=? AND end IS NULL "
                             "ORDER BY start DESC LIMIT 1", (run.row,)).fetchone()
            run.seg = None if seg is None else (seg[0], seg[1])

        def flush_minutes(before: Optional[int] = None, handle: Optional[int] = None) -> None:
            """Write the minute summaries (those before minute ``before``,
            those of one run). They stay in memory until the transaction is
            committed: a minute whose write failed is written again, not
            lost."""
            rows = []
            for key, m in minutes.items():
                if (key in flushed or (before is not None and key[1] >= before)
                        or (handle is not None and key[0] != handle)):
                    continue
                flushed.add(key)
                run = live.get(key[0])
                if run is None:
                    continue
                if run.row is None:
                    settle(key[0], run)
                rows.append((run.row, key[1], key[2], addr_id(key[3]), m.sent, m.recv, m.rtt_sum,
                             m.rtt_min, m.rtt_max, m.jit_sum, m.jit_n))
            if rows and self.options["summaries"]:
                # Upsert: a minute already written (at save_now, or before a
                # late probe of the same minute) is added to, not replaced.
                db.executemany(
                    "INSERT INTO minutes VALUES(?,?,?,?,?,?,?,?,?,?,?) "
                    "ON CONFLICT(run, minute, ttl, addr) DO UPDATE SET "
                    "sent=sent+excluded.sent, recv=recv+excluded.recv, "
                    "rtt_sum=rtt_sum+excluded.rtt_sum, "
                    "rtt_min=min(coalesce(rtt_min, excluded.rtt_min), coalesce(excluded.rtt_min, rtt_min)), "
                    "rtt_max=max(coalesce(rtt_max, excluded.rtt_max), coalesce(excluded.rtt_max, rtt_max)), "
                    "jit_sum=jit_sum+excluded.jit_sum, jit_n=jit_n+excluded.jit_n", rows)

        def clear() -> None:
            # Everything goes except what keeps runs in progress recording:
            # their run rows and the route each is on. Every program's: the
            # other one (the window, or the headless runner) may be recording
            # too. Its rows deleted, their ids went to the next runs made, and
            # its probes were recorded under another target.
            for table in ("probes", "minutes", "hours", "events"):
                db.execute(f"DELETE FROM {table}")
            # What the size limit deleted is gone with the rest: no longer its
            # doing. The roll-up starts again from whatever minutes come next.
            db.execute("DELETE FROM meta WHERE key IN ('capped_probes', 'capped_minutes', "
                       "'capped_hours', 'capped_events', 'hours_until')")
            db.execute("DELETE FROM segments WHERE end IS NOT NULL "
                       "OR run NOT IN (SELECT id FROM runs WHERE ended IS NULL)")
            db.execute("DELETE FROM routes WHERE id NOT IN (SELECT route FROM segments)")
            db.execute("DELETE FROM runs WHERE ended IS NOT NULL")
            minutes.clear()
            flushed.clear()
            last_rtt.clear()

        def apply(item: tuple) -> None:
            op = item[0]
            if op not in ("probe", "event"):
                note(item)
                if op == "clear":
                    clear()
                elif op not in ("name", "retention"):   # those are written with the batch
                    run = live.get(item[1])
                    if run is not None and run.dirty:
                        settle(item[1], run)
                return
            handle, run = item[1], None
            if handle is not None:
                run = live.get(handle)
                if run is None or run.ended is not None:
                    return           # its run has ended, or was never known
            if op == "probe":
                tally(item)
            if run is not None and run.row is None:
                settle(handle, run)
            if op == "event":
                _, _, t, kind, text = item
                db.execute("INSERT INTO events VALUES(?,?,?,?)",
                           (None if run is None else run.row, t, kind, text))
            elif self.options["probes"]:
                _, _, t, round_no, ttl, addr, rtt, status = item
                db.execute("INSERT INTO probes VALUES(?,?,?,?,?,?,?)",
                           (run.row, t, round_no, ttl, addr_id(addr), rtt, status))

        def tally(item: tuple) -> None:
            """Count a probe in its minute's summary. In memory, and first:
            the summary is then whole even if the probe's own row is lost
            with a batch that fails."""
            _, handle, t, _round, ttl, addr, rtt, _status = item
            run = live.get(handle)
            if run is None or run.ended is not None:
                return
            key = (handle, int(t // 60), ttl, addr or "")
            m = minutes.get(key)
            if m is None:
                m = minutes[key] = _Minute()
            m.sent += 1
            if rtt is not None:
                m.recv += 1
                m.rtt_sum += rtt
                m.rtt_min = rtt if m.rtt_min is None else min(m.rtt_min, rtt)
                m.rtt_max = rtt if m.rtt_max is None else max(m.rtt_max, rtt)
                # Each router's jitter from its own replies: keyed by hop
                # alone, two steady routers taking turns (10 and 30 ms) each
                # showed the 20 ms between them.
                router = (handle, ttl, addr or "")
                prev = last_rtt.get(router)
                if prev is not None:
                    m.jit_sum += abs(rtt - prev)
                    m.jit_n += 1
                last_rtt[router] = rtt

        def release(items: Iterable[tuple]) -> None:
            # Nobody may be left waiting on a write that won't happen.
            for item in items:
                if item[0] == "flush":
                    item[1].set()

        def revive() -> None:
            """Check that the file still has each of our runs in progress, as
            ours. One deleted under us (Clear history in the other program,
            or in a version before this one) is written again in a row of its
            own: its id may already be another run's, and writing on under it
            put our probes under that run's target. One the file says has
            ended was closed by another copy of this program as it started
            (_close_abandoned takes every open run of the program's for one
            that died): open it again, and the segment it is on."""
            ours = {run.row: run for run in live.values()
                    if run.row is not None and run.ended is None}
            if not ours:
                return
            marks = ",".join("?" * len(ours))
            found = {row: (target, started, ended) for row, target, started, ended in db.execute(
                f"SELECT id, target, started, ended FROM runs WHERE id IN ({marks})", tuple(ours))}
            for row, run in ours.items():
                target, started, ended = found.get(row, (None, None, None))
                if target != run.target or started != run.started:
                    run.row = run.seg = None
                    run.dirty = True             # settle() writes it again, now
                elif ended is not None:
                    db.execute("UPDATE runs SET ended = NULL WHERE id = ?", (row,))
                    if run.seg is not None:
                        db.execute("UPDATE segments SET end = NULL WHERE rowid = ? AND run = ?",
                                   (run.seg[0], row))

        def new_file() -> None:
            # Nothing of any run is in the file that is (or will be) open
            # now, nor the retention.
            nonlocal publish_due
            publish_due = self._publish
            for run in live.values():
                run.row = run.seg = None
                run.dirty = True

        def maintain_if_due() -> None:
            nonlocal next_maint
            now = time.monotonic()
            if now >= next_maint:
                next_maint = now + _MAINTAIN_EVERY_S
                self._maintain(db)
            elif self._rolling:
                # A file's history from before the hourly table, rolled up a
                # transaction at a time between the batches; once it's done,
                # the clean-up it held back runs.
                self._roll_up(db, self._clock())
                if not self._rolling:
                    next_maint = now

        closing = False
        held: List[tuple] = []     # a batch whose transaction couldn't begin
        retry_at = 0.0
        while not closing:
            if held:
                # The same batch again, a moment later (an error that comes
                # at once must not turn this into a busy loop).
                time.sleep(max(0.0, min(_RETRY_S, retry_at - time.monotonic())))
                batch, held = held, []
            else:
                try:
                    batch = [self._q.get(timeout=0.01 if self._rolling else 1.0)]
                except queue.Empty:
                    batch = []
                while len(batch) < _BATCH:
                    try:
                        batch.append(self._q.get_nowait())
                    except queue.Empty:
                        break
            if db is None:
                # Nothing is written while the file can't be opened, but
                # which targets start, stop and change route is followed:
                # once it opens, the ones running then are recorded.
                release(batch)
                closing = any(item[0] == "close" for item in batch)
                remember(batch)
                for handle in [h for h, run in live.items() if run.ended is not None]:
                    del live[handle]
                if not closing and reopen.due():
                    db = self._open()
                    reopen.failed() if db is None else reopen.reset()
                continue
            this_minute = int(self._clock() // 60)
            if not (batch or names or clear_due or publish_due
                    or any(k[1] < this_minute for k in minutes)
                    or any(run.dirty for run in live.values())):
                # Nothing to write. Don't take the write lock, which the
                # other program may be waiting for, only to give it back.
                maintain_if_due()
                continue
            waiting = []
            everything = False       # write the minute in progress too (save_now)
            at = None                # the item being applied; None: the transaction hasn't begun
            try:
                # IMMEDIATE: the batch reads before it writes (revive, a
                # route's stored routes), and a transaction that turns from
                # reading to writing fails at once if the other program
                # wrote in between.
                db.execute("BEGIN IMMEDIATE")
                at = -1
                if resync:
                    for run in live.values():
                        verify(run)
                    resync = False
                revive()
                if clear_due:
                    clear()
                for handle, run in list(live.items()):
                    if run.dirty:
                        try:
                            settle(handle, run)
                        except sqlite3.Error:
                            raise
                        except Exception:
                            # Tried again with every batch, one run's trouble
                            # would stop every run's recording.
                            run.dirty = False
                            logging.getLogger("pingerplot.history").exception(
                                "couldn't bring the history in line for %s", run.target)
                for at, item in enumerate(batch):
                    if item[0] == "close":
                        closing = True
                    elif item[0] == "flush":
                        waiting.append(item[1])
                        everything = everything or len(item) > 2
                    else:
                        apply(item)
                at = len(batch)
                for addr, name in names.items():
                    db.execute("UPDATE addrs SET name=? WHERE id=?", (name, addr_id(addr)))
                if publish_due:
                    db.execute("INSERT OR REPLACE INTO meta VALUES('retention', ?)", (json.dumps(
                        {k: self.options[k] for k in RETENTION}, sort_keys=True),))
                # Minutes that have ended (by the clock, so a quiet target's
                # last minute isn't held forever) go to disk with the batch.
                flush_minutes(before=int(self._clock() // 60))
                if closing or everything:
                    flush_minutes()
                db.execute("COMMIT")
            except Exception as exc:  # any other type ended this thread, and all recording, unseen
                try:
                    db.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                release(batch)
                # The writer must stop when asked, whatever became of the batch.
                closing = closing or any(item[0] == "close" for item in batch)
                if at is None:
                    # The transaction never began (the other program held
                    # the file for longer than a statement waits): nothing
                    # of the batch was looked at. Keep it, whole, and write
                    # it at the next try. Meanwhile the queue holds what
                    # is measured, up to MAX_QUEUED.
                    held = [item for item in batch if item[0] not in ("flush", "close")]
                    retry_at = time.monotonic() + _RETRY_S
                else:
                    # Nothing the batch wrote is in the file: no minute was
                    # flushed, no run ended, and ids handed out inside it no
                    # longer exist. Its probes' and events' rows are lost.
                    # What it says of its runs still holds, also in the
                    # items it never got to, and its probes still count in
                    # their minutes; the next transaction brings the file
                    # in line (settle, flush_minutes).
                    flushed.clear()
                    del finished[:]
                    addr_ids.clear()
                    addr_ids[""] = NO_REPLY
                    resync = True
                    for run in live.values():
                        run.dirty = run.rerouted = True
                    remember(batch[max(at, 0):at + 1])       # the one it failed at
                    remember(batch[at + 1:], count_probes=True)
                    # The summaries wait in memory to be written again, but
                    # not without end: an hour of them, if writing keeps
                    # failing.
                    oldest = int(self._clock() // 60) - _KEEP_MINUTES
                    for key in [k for k in minutes if k[1] < oldest]:
                        del minutes[key]
                if _is_damage(exc):
                    # The file itself is damaged ("malformed", "not a
                    # database"): every batch would fail from now on. Keep it
                    # aside for recovery and carry on in a new one.
                    try:
                        db.close()
                    except sqlite3.Error:
                        pass
                    db = self._open(damaged=exc)
                    reopen.failed() if db is None else reopen.reset()
                    new_file()
                    resync = write_failing = False
                    if db is None:
                        minutes.clear()
                    continue
                if not write_failing:
                    write_failing = True
                    why = (_why(exc) if isinstance(exc, sqlite3.Error)
                           else f"{type(exc).__name__}: {exc}")
                    if at is None:
                        self._report(f"The history can't be written just now: {why}. What is "
                                     f"measured meanwhile is kept and written when it can be. "
                                     f"Retrying.")
                    else:
                        self._report(f"History recording failed: {why}. Probes and events "
                                     f"aren't recorded until it works again; their minute "
                                     f"summaries are, for up to an hour. Retrying.")
            else:
                for key in flushed:
                    minutes.pop(key, None)
                flushed.clear()
                for handle in finished:
                    live.pop(handle, None)
                    for key in [k for k in last_rtt if k[0] == handle]:
                        del last_rtt[key]
                del finished[:]
                names.clear()
                clear_due = publish_due = False
                if write_failing:
                    write_failing = False
                    self._report("History recording has recovered.", kind="info")
            for done in waiting:
                done.set()
            maintain_if_due()
        if db is not None:
            try:
                db.close()
            except sqlite3.Error:
                pass

    # --- retention and the size cap ----------------------------------------
    def _retention(self, db: sqlite3.Connection) -> dict:
        """The options to clean up by: this program's own, with the keys it
        follows (see __init__) as the window last published them."""
        if not self._follow:
            return self.options
        row = db.execute("SELECT value FROM meta WHERE key = 'retention'").fetchone()
        try:
            published = json.loads(row[0]) if row is not None else {}
        except (TypeError, ValueError):
            published = {}
        if not isinstance(published, dict):
            published = {}
        return normalize({**self.options, **{k: published[k] for k in self._follow if k in published}})

    def _clock_agrees(self, now: float) -> bool:
        """Whether the clock has moved no further than the time that passed
        since the last clean-up by age (give or take a day). Cleaned up by a
        clock that was 400 days ahead for a moment, the history lost
        everything. Until it agrees again (or the program restarts: the
        time that passed is only known within one run of it), nothing is
        deleted for its age; the size limit still applies."""
        steady = self._steady()
        mark = self._aged_at
        ahead = 0.0 if mark is None else (now - mark[0]) - (steady - mark[1])
        if ahead <= _CLOCK_AHEAD_S:
            self._aged_at = (now, steady)
            if self._clock_told:
                self._clock_told = False
                self._report("The clock agrees again with the time that has passed: the history is "
                             "cleaned up as usual.", kind="info")
            return True
        if not self._clock_told:
            self._clock_told = True
            self._report(f"The clock moved {age_text(ahead)} further than the time that has passed "
                         f"since the history was last cleaned up. Nothing is deleted for its age until "
                         f"the clock is right again, or PingerPlot restarts.")
        return False

    def _maintain(self, db: sqlite3.Connection) -> None:
        now = self._clock()
        # First: what is deleted below may be minutes not rolled up yet.
        self._roll_up(db, now)
        try:
            o = self._retention(db)
            if self._clock_agrees(now):
                db.execute("BEGIN")
                db.execute("DELETE FROM probes WHERE t < ?", (now - o["probe_days"] * 86400,))
                if not self._rolling:
                    db.execute("DELETE FROM minutes WHERE minute < ?",
                               (int((now - o["summary_days"] * 86400) // 60),))
                db.execute("DELETE FROM hours WHERE hour < ?",
                           (int((now - o["hour_days"] * 86400) // 3600),))
                db.execute("DELETE FROM events WHERE t < ?", (now - o["event_days"] * 86400,))
                # Route history is tiny; it lives as long as the events about it.
                db.execute("DELETE FROM segments WHERE end IS NOT NULL AND end < ?",
                           (now - o["event_days"] * 86400,))
                db.execute("DELETE FROM routes WHERE id NOT IN (SELECT route FROM segments)")
                keep = max(o["probe_days"], o["summary_days"], o["hour_days"], o["event_days"]) * 86400
                db.execute("DELETE FROM runs WHERE ended IS NOT NULL AND ended < ?", (now - keep,))
                db.execute("COMMIT")
            # Not while an older file's history is being rolled up: the size
            # limit's first cut is the oldest minutes, the ones not in hours yet.
            if not self._rolling:
                self._say_capped(db, self._cap(db, o["max_mb"] * 1024 * 1024), o)
            db.execute("PRAGMA incremental_vacuum")
        except sqlite3.Error as exc:
            try:
                db.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            self._report(f"History clean-up failed ({exc}); it will try again in an hour.")

    def _roll_up(self, db: sqlite3.Connection, now: float) -> None:
        """Roll the minute summaries of whole hours up into ``hours``: from
        where the last roll-up stopped (meta 'hours_until', a minute) to
        ROLL_LAG_S before now, ``_roll_hours`` of them in one transaction.
        A file opened by this version for the first time has its whole
        history rolled up, from its oldest minute: ``_rolling`` says there
        is more, and the write loop carries on between batches.

        Made from the minutes at clean-up, not written with each minute as
        it's flushed: so every minute is counted once, whichever program
        wrote it (a 1.8 headless runner beside this window writes minutes,
        never hours) and however late it reached the file within
        ROLL_LAG_S. Both programs roll up; the mark is read and moved in one
        IMMEDIATE transaction, so no hour is rolled up twice.

        Never past the newest minute's hour: a clock a year ahead would
        move the mark a year on, and nothing recorded once the clock was
        put right would ever be rolled up."""
        def due() -> Tuple[int, int, int]:
            """(start, stop, end): roll up minutes start to stop now, and
            up to end in all."""
            # Two queries: SQLite looks up a lone min() or max() in the
            # index, but both in one statement read all of it (8 s on a 2 GB file).
            newest = db.execute("SELECT max(minute) FROM minutes").fetchone()[0]
            oldest = db.execute("SELECT min(minute) FROM minutes").fetchone()[0]
            if newest is None:
                return 0, 0, 0
            row = db.execute("SELECT value FROM meta WHERE key = 'hours_until'").fetchone()
            try:
                mark = int(row[0]) if row is not None else None
            except (TypeError, ValueError):
                mark = None              # not this program's: rolled again, the same hours result
            end = min(int((now - ROLL_LAG_S) // 3600) * 60, (newest // 60 + 1) * 60)
            start = (oldest // 60) * 60 if mark is None else max(mark, (oldest // 60) * 60)
            return start, min(end, start + self._roll_hours * 60), end

        began = time.monotonic()
        try:
            # Looked at first, outside a transaction: most clean-ups find
            # nothing due, and the write lock is the other program's to wait for.
            start, stop, end = due()
            if stop <= start:
                self._rolling = False
                return
            db.execute("BEGIN IMMEDIATE")
            start, stop, end = due()
            if stop > start:
                # A run id used again (Clear history in a 1.8 copy deletes
                # runs, not their hours): what the old run left isn't this one's.
                # CROSS JOIN: run by run, not every hour row in the file.
                db.execute("DELETE FROM hours WHERE rowid IN (SELECT h.rowid FROM runs r "
                           "CROSS JOIN hours h ON h.run = r.id "
                           "AND h.hour < CAST(r.started / 3600 AS INTEGER) "
                           "WHERE r.started >= ?)", ((start - 1440) * 60.0,))
                db.execute(
                    "INSERT INTO hours(run, hour, ttl, addr, sent, recv, rtt_sum, rtt_min, rtt_max, "
                    "jit_sum, jit_n) SELECT run, minute / 60, ttl, addr, sum(sent), sum(recv), "
                    "sum(rtt_sum), min(rtt_min), max(rtt_max), sum(jit_sum), sum(jit_n) FROM minutes "
                    "WHERE minute >= ? AND minute < ? GROUP BY run, minute / 60, ttl, addr "
                    # Rolled again (a mark that couldn't be read), an hour is replaced, not added to.
                    "ON CONFLICT(run, hour, ttl, addr) DO UPDATE SET sent=excluded.sent, "
                    "recv=excluded.recv, rtt_sum=excluded.rtt_sum, rtt_min=excluded.rtt_min, "
                    "rtt_max=excluded.rtt_max, jit_sum=excluded.jit_sum, jit_n=excluded.jit_n",
                    (start, stop))
                db.execute("INSERT OR REPLACE INTO meta VALUES('hours_until', ?)", (str(stop),))
            db.execute("COMMIT")
        except sqlite3.Error as exc:
            try:
                db.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            # Off until the next clean-up, which tries again; meanwhile the
            # size limit isn't held back for it.
            self._rolling = False
            if not self._roll_told:
                self._roll_told = True
                self._report(f"The history's hourly summaries couldn't be brought up to date ({exc}); "
                             f"PingerPlot will try again in an hour.")
            return
        self._roll_told = False
        self._rolling = stop < end
        if stop > start:
            took = max(1e-3, time.monotonic() - began)
            self._roll_hours = max(1, min(24 * 31, int(self._roll_hours * _ROLL_TARGET_S / took)))

    @staticmethod
    def used_bytes(db: sqlite3.Connection) -> int:
        pages = db.execute("PRAGMA page_count").fetchone()[0]
        free = db.execute("PRAGMA freelist_count").fetchone()[0]
        size = db.execute("PRAGMA page_size").fetchone()[0]
        return (pages - free) * size

    def _cap(self, db: sqlite3.Connection, limit: int) -> List[str]:
        """Over the size limit, give up the oldest tenth of whichever kind of
        data takes the most room, until under it: probes while they are the
        bulk, then minute summaries as well. Probes first, always, deleted
        every probe once the summaries alone came near the limit (25 targets
        write about 40 MB of summaries a day), for the sake of a few percent.

        Returns the tables it deleted from. Each is noted in ``meta``
        (``capped_<table>``: when), for Settings to say that the size limit,
        not the days set, decides how far back that kind goes."""
        trimmed: List[str] = []
        for _ in range(60):
            if self.used_bytes(db) <= limit:
                break
            size = {}
            for table, _col in _CAP_TABLES:
                # Rows are appended in time order and deleted from the oldest:
                # the rowid span counts them without reading them all. Two
                # statements: SQLite answers a lone min() or max() of the rowid
                # from the ends of the table's b-tree, but asked for both at
                # once it reads every row: 1.5 s a pass on a 2 GB file of
                # 23.6 million minutes.
                lo = db.execute(f"SELECT min(rowid) FROM {table}").fetchone()[0]
                hi = db.execute(f"SELECT max(rowid) FROM {table}").fetchone()[0]
                size[table] = 0 if lo is None else (hi - lo + 1) * _ROW_BYTES[table]
            for table, col in sorted(_CAP_TABLES, key=lambda tc: -size[tc[0]]):
                if not size[table]:
                    continue
                n = size[table] // _ROW_BYTES[table]
                cut = db.execute(f"SELECT {col} FROM {table} ORDER BY {col} LIMIT 1 OFFSET ?",
                                 (max(1, n // 10),)).fetchone()
                if cut is None:          # fewer rows than the span says
                    n = db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                    cut = db.execute(f"SELECT {col} FROM {table} ORDER BY {col} LIMIT 1 OFFSET ?",
                                     (max(1, n // 10),)).fetchone()
                if cut is None:
                    continue
                db.execute("BEGIN")
                deleted = db.execute(f"DELETE FROM {table} WHERE {col} < ?", (cut[0],)).rowcount
                if deleted:
                    db.execute("INSERT OR REPLACE INTO meta VALUES(?, ?)",
                               (f"capped_{table}", repr(self._clock())))
                db.execute("COMMIT")
                db.execute("PRAGMA incremental_vacuum")
                if deleted:
                    if table not in trimmed:
                        trimmed.append(table)
                    break
            else:
                break                    # nothing left that can go
        return trimmed

    def _say_capped(self, db: sqlite3.Connection, trimmed: List[str], o: dict) -> None:
        """Say, once a session for each kind, that the size limit is deleting
        it sooner than the days set for it: Settings showed 7 days of probes
        while the default 1 GB held 2.5 days of 25 targets' (2026-12 review,
        B3)."""
        days = {"probes": "probe_days", "minutes": "summary_days", "hours": "hour_days",
                "events": "event_days"}
        what = {"probes": "probes", "minutes": "minute summaries", "hours": "hourly summaries",
                "events": "events"}
        for table in trimmed:
            if table in self._capped_told:
                continue
            self._capped_told.add(table)
            col = {"minutes": "minute * 60.0", "hours": "hour * 3600.0"}.get(table, "t")
            oldest = db.execute(f"SELECT min({col}) FROM {table}").fetchone()[0]
            back = f", and now go back {age_text(self._clock() - oldest)}" if oldest is not None else ""
            self._report(f"The history is at its size limit ({o['max_mb']:,} MB): its oldest "
                         f"{what[table]} are deleted before their {o[days[table]]:,} days"
                         f"{back}. Raise the limit (Settings, Recording; max_mb in a headless "
                         f"config) to keep more.", kind="info")


# --- reading ----------------------------------------------------------------
class Reader:
    """Read-only queries for the History view, reports and exports.

    Opens its own connection (WAL lets it read while the recorder writes) and
    never creates the database: a missing file reads as empty."""

    def __init__(self, folder: Optional[os.PathLike] = None) -> None:
        self.path = (Path(folder) if folder is not None else default_dir()) / DB_NAME
        self._db: Optional[sqlite3.Connection] = None
        self._hours = False          # the file has the hourly table

    def _conn(self) -> Optional[sqlite3.Connection]:
        if self._db is None:
            if not self.path.exists():
                return None
            # Not mode=ro: a read-only connection to a WAL database fails when
            # no writer has left its -shm file behind. query_only refuses writes.
            db = sqlite3.connect(self.path, timeout=10, check_same_thread=False)
            db.execute("PRAGMA query_only = ON")
            # As the writer: the file is data, and no function its schema
            # defines (a view's, a trigger's) may run on our behalf.
            db.execute("PRAGMA trusted_schema = OFF")
            # A recorder that has only just created the file may not have made
            # its tables yet (a first run: the History page opens while the
            # writer is still starting). Read that as empty and look again
            # next time, rather than fail with "no such table". The last table
            # the schema makes, so a half-made file counts as not made.
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                              "AND name='segments'").fetchone():
                db.close()
                return None
            db.row_factory = sqlite3.Row
            # A file no copy of this version has written to yet has none.
            self._hours = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                                     "AND name='hours'").fetchone() is not None
            self._db = db
        return self._db

    def close(self) -> None:
        if self._db is not None:
            self._db.close()
            self._db = None

    def interrupt(self) -> None:
        """Stop the query running on this reader, from another thread: what
        it is for is no longer wanted (a year of minutes takes many seconds)."""
        db = self._db
        if db is not None:
            try:
                db.interrupt()
            except sqlite3.ProgrammingError:
                pass                 # closed meanwhile: nothing left to stop

    def _rows(self, sql: str, args=(), lazy: bool = False):
        """The rows as a list, or with ``lazy`` the cursor itself, read as
        it's iterated: an export of a week of every probe is millions of rows
        and must not have to fit in memory."""
        db = self._conn()
        if db is None:
            return iter(()) if lazy else []
        cur = db.execute(sql, args)
        return cur if lazy else cur.fetchall()

    def targets(self) -> List[sqlite3.Row]:
        """Every target ever recorded, most recently monitored first."""
        return self._rows("SELECT target, count(*) AS runs, min(started) AS first, "
                          "max(coalesce(ended, started)) AS last FROM runs "
                          "GROUP BY target ORDER BY last DESC")

    def runs(self, target: Optional[str] = None) -> List[sqlite3.Row]:
        if target is None:
            return self._rows("SELECT * FROM runs ORDER BY started")
        return self._rows("SELECT * FROM runs WHERE target=? ORDER BY started", (target,))

    def events(self, since: float = 0.0, until: float = float("inf"),
               target: Optional[str] = None, kinds: Optional[Iterable[str]] = None,
               text: str = "", limit: Optional[int] = 100_000,
               lazy: bool = False) -> Iterable[sqlite3.Row]:
        sql = ("SELECT e.t, e.kind, e.text, r.target FROM events e LEFT JOIN runs r ON r.id = e.run "
               "WHERE e.t >= ? AND e.t <= ?")
        args: list = [since, until if until != float("inf") else 1e18]
        if target is not None:
            sql += " AND r.target = ?"
            args.append(target)
        kinds = list(kinds or [])
        if kinds:
            sql += f" AND e.kind IN ({','.join('?' * len(kinds))})"
            args += kinds
        if text:
            sql += " AND e.text LIKE ? ESCAPE '\\'"
            args.append("%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%")
        sql += " ORDER BY e.t"
        if limit is not None:
            sql += " LIMIT ?"
            args.append(limit)
        return self._rows(sql, args, lazy)

    def probes(self, target: str, since: float, until: float,
               lazy: bool = False) -> Iterable[sqlite3.Row]:
        return self._rows(
            "SELECT p.t, p.round, p.ttl, a.addr, p.rtt, p.status FROM probes p "
            "JOIN runs r ON r.id = p.run JOIN addrs a ON a.id = p.addr "
            "WHERE p.t >= ? AND p.t <= ? AND r.target = ? ORDER BY p.t, p.ttl",
            (since, until, target), lazy)

    def routes(self, target: str) -> List[sqlite3.Row]:
        """Every route recorded to ``target`` (``hops`` is JSON: each hop's
        routers), oldest first."""
        return self._rows("SELECT id, dest, hops, first FROM routes WHERE target=? ORDER BY id",
                          (target,))

    def segments(self, target: str, since: float = 0.0,
                 until: float = 1e18) -> List[sqlite3.Row]:
        """When the target was on which route: start, end, route id.

        ``end`` None is a segment nothing closed: the run is still on it, or
        the program stopped without saying so. Such a row also carries what
        investigate.segment_end needs to tell the two apart: the run's own
        start, end and options, and where the run's next segment began."""
        return self._rows(
            "SELECT s.start, s.end, s.route, r.target_ip AS dest, s.run, "
            "r.started AS run_started, r.ended AS run_ended, "
            "CASE WHEN s.end IS NULL THEN r.options END AS options, "
            "CASE WHEN s.end IS NULL THEN (SELECT min(n.start) FROM segments n "
            "WHERE n.run = s.run AND n.start > s.start) END AS next_start "
            "FROM segments s JOIN runs r ON r.id = s.run WHERE r.target = ? AND s.start <= ? "
            "AND coalesce(s.end, r.ended, 1e18) >= ? ORDER BY s.start", (target, until, since))

    def extent(self) -> Dict[str, dict]:
        """How far back each kind of data goes, and whether the size limit
        is what decided it: per kind ("probes", "minutes", "events"),
        ``oldest`` (epoch seconds, None for none) and ``capped`` (when the
        size limit last deleted some, None for never). Indexed: instant on
        any size of file."""
        out = {table: {"oldest": None, "capped": None} for table, _col in _CAP_TABLES}
        db = self._conn()
        if db is None:
            return out
        for table, col in _CAP_TABLES:
            if table == "hours" and not self._hours:
                continue
            oldest = db.execute(f"SELECT min({col}) FROM {table}").fetchone()[0]
            if oldest is not None:
                out[table]["oldest"] = oldest * {"minutes": 60.0, "hours": 3600.0}.get(table, 1.0)
        for key, value in db.execute("SELECT key, value FROM meta"):
            table = key[len("capped_"):] if key.startswith("capped_") else ""
            if table in out:
                try:
                    out[table]["capped"] = float(value)
                except ValueError:
                    pass             # not one this program wrote
        return out

    def hours_until(self) -> Optional[int]:
        """How far the hourly roll-up reaches: every minute summary before
        this minute (a whole hour) is in ``hours``, none after it is. None
        for a file without the roll-up (yet)."""
        db = self._conn()
        if db is None or not self._hours:
            return None
        row = db.execute("SELECT value FROM meta WHERE key = 'hours_until'").fetchone()
        try:
            return int(row[0]) if row is not None else None
        except (TypeError, ValueError):
            return None

    def recorded_until(self, run: int, started: float, recent: float) -> float:
        """Where the record of a run that never ended stops (``recent``: how
        far back to look for probes when it has no summaries)."""
        db = self._conn()
        return started if db is None else _recorded_until(db, run, started, recent=recent)

    def names(self, addrs: Iterable[str]) -> Dict[str, str]:
        """The DNS names recorded for these routers (those that have one)."""
        addrs = [a for a in set(addrs) if a]
        out: Dict[str, str] = {}
        for i in range(0, len(addrs), 500):
            chunk = addrs[i:i + 500]
            for row in self._rows(f"SELECT addr, name FROM addrs WHERE name IS NOT NULL AND name != '' "
                                  f"AND addr IN ({','.join('?' * len(chunk))})", chunk):
                out[row["addr"]] = row["name"]
        return out

    def minutes(self, target: str, since: float, until: float,
                lazy: bool = False) -> Iterable[sqlite3.Row]:
        return self._rows(
            "SELECT m.minute, m.ttl, a.addr, m.sent, m.recv, m.rtt_sum, m.rtt_min, m.rtt_max, "
            "m.jit_sum, m.jit_n FROM minutes m JOIN runs r ON r.id = m.run "
            "JOIN addrs a ON a.id = m.addr "
            "WHERE m.minute >= ? AND m.minute <= ? AND r.target = ? ORDER BY m.minute, m.ttl",
            (int(since // 60), int(until // 60), target), lazy)
