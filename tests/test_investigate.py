"""The History view's questions, answered from a hand-made history.

Ten minutes on route 1 (hop 2 = R2, destination 10 ms, no loss), then ten
on route 2 (hop 2 = R3, destination 40 ms, half the probes lost). Hop 1 is
load-balanced the whole time."""
import pytest

from pingerplot import investigate
from pingerplot.history import Reader, Recorder

T0 = 1_700_000_040.0           # a minute boundary
R1a, R1b, R2, R3 = "198.51.100.1", "198.51.100.11", "198.51.100.2", "198.51.100.3"
DEST = "203.0.113.9"


class Clock:
    def __init__(self):
        self.t = T0

    def __call__(self):
        return self.t


@pytest.fixture(scope="module")
def reader(tmp_path_factory):
    folder = tmp_path_factory.mktemp("hist")
    clock = Clock()
    rec = Recorder(folder, clock=clock).start()
    run = rec.begin_run("svc.example.com", "icmp", None, {})
    rec.set_target_ip(run, DEST)
    rec.route(run, T0, [[R1a, R1b], [R2], [DEST]])
    for i in range(1200):                         # 20 minutes, a round a second
        t = T0 + i
        clock.t = t
        second_half = i >= 600
        if i == 600:
            rec.route(run, t, [[R1a, R1b], [R3], [DEST]])
        rec.probe(run, t, i, 1, R1a if i % 2 else R1b, 1.0, 0)
        rec.probe(run, t, i, 2, R3 if second_half else R2, 5.0, 0)
        lost = second_half and i % 2 == 0
        rec.probe(run, t, i, 3, None if lost else DEST, None if lost else (40.0 if second_half else 10.0),
                  11010 if lost else 0)
    clock.t = T0 + 1300
    rec.end_run(run)
    rec.close()
    r = Reader(folder)
    yield r
    r.close()


def test_the_destination_series_shows_the_change(reader):
    pts = investigate.series(reader, "svc.example.com", T0, T0 + 1199, buckets=20)
    assert len(pts) == 20 and pts[0].t == T0
    assert [p.avg for p in pts[:10]] == [10.0] * 10
    assert [p.avg for p in pts[10:]] == [40.0] * 10
    assert pts[0].loss_pct == 0 and pts[15].loss_pct == 50.0


def test_buckets_merge_minutes(reader):
    pts = investigate.series(reader, "svc.example.com", T0, T0 + 1199, buckets=2)
    assert [p.avg for p in pts] == [10.0, 40.0]
    assert pts[0].sent == 600 and pts[1].recv == 300


def test_one_hops_series(reader):
    pts = investigate.series(reader, "svc.example.com", T0, T0 + 1199, buckets=1, ttl=1)
    (p,) = pts
    assert p.sent == 1200 and p.avg == 1.0 and p.jitter == 0.0


def test_hops_list_every_router_that_answered(reader):
    rows = investigate.hops(reader, "svc.example.com", T0, T0 + 1199)
    assert [h.ttl for h in rows] == [1, 2, 3]
    assert {r.addr for r in rows[0].routers} == {R1a, R1b}
    assert [r.addr for r in rows[1].routers] == [R2, R3] or [r.addr for r in rows[1].routers] == [R3, R2]
    dest = rows[2]
    assert dest.loss_pct == 25.0           # half the probes, for half the time
    assert dest.routers[0].addr == DEST


def test_routes_show_which_path_was_bad(reader):
    rows = investigate.routes(reader, "svc.example.com", T0, T0 + 1200, now=T0 + 1300)
    assert [r.hops[1] for r in rows] == [[R2], [R3]]
    good, bad = rows
    assert good.seconds == pytest.approx(600) and bad.seconds == pytest.approx(600)
    assert good.share == pytest.approx(0.5)
    assert good.dest_avg == 10.0 and good.dest_loss_pct == 0.0
    assert bad.dest_avg == 40.0 and bad.dest_loss_pct == 50.0


def test_a_range_before_anything_was_recorded_is_empty(reader):
    assert investigate.series(reader, "svc.example.com", 0, 1000) == []
    assert investigate.hops(reader, "svc.example.com", 0, 1000) == []
    assert investigate.routes(reader, "svc.example.com", 0, 1000) == []


def test_describe_route():
    assert investigate.describe_route([[R1a, R1b], [], [DEST]], {DEST: "svc"}) == \
        f"{R1a} / {R1b}  >  *  >  svc"


def test_named_routers_come_from_every_target_in_the_last_hour_of_the_range(tmp_path):
    clock = Clock()
    rec = Recorder(tmp_path, clock=clock).start()
    a = rec.begin_run("a.example.com", "icmp", None, {})
    b = rec.begin_run("b.example.com", "icmp", None, {})
    rec.name(R1a, "ae1.cr1.bos1.example.net")
    rec.name(R2, "ae2.cr1.nyc1.example.net")
    rec.name(R3, "ae3.cr1.chi1.example.net")
    for i in range(0, 3 * 3600, 30):
        clock.t = T0 + i
        rec.probe(a, clock.t, i, 1, R1a, 4.0 + (i % 60) / 30, 0)    # 4 and 5 ms
        rec.probe(b, clock.t, i, 2, R2, 9.0, 0)
        rec.probe(b, clock.t, i, 3, DEST, 12.0, 0)                    # no name: not an anchor
        if i < 3600:
            rec.probe(a, clock.t, i, 2, R3, 30.0, 0)                  # only in the first hour
    rec.end_run(a)
    rec.end_run(b)
    rec.close()
    r = Reader(tmp_path)
    try:
        got = sorted(investigate.named_routers(r, T0, T0 + 3 * 3600))
    finally:
        r.close()
    assert got == [("ae1.cr1.bos1.example.net", 4.0), ("ae2.cr1.nyc1.example.net", 9.0)]


# --- route segments nothing closed (2026-12 review, B1) ------------------------

HOUR = 3600.0


def _crashed(rec, tmp_path):
    """The history as a crash leaves it: what was on disk at that moment,
    with nothing flushed, ended or closed (a copy; the recorder itself is
    then closed in the ordinary way, in its own folder)."""
    import shutil
    assert rec.flush()
    after = tmp_path / "after-the-crash"
    after.mkdir()
    for suffix in ("", "-wal"):
        src = rec.folder / ("history.sqlite3" + suffix)
        if src.exists():
            shutil.copy(src, after / src.name)
    rec.close()
    return after


def _an_hour(rec, clock, run, start, router, rtt, lose_every=0, step=10):
    rec.route(run, start, [[R1a], [router], [DEST]])
    for i in range(0, int(HOUR), step):
        clock.t = start + i
        lost = lose_every and (i // step) % lose_every == 0
        rec.probe(run, clock.t, i, 3, None if lost else DEST, None if lost else rtt,
                  11010 if lost else 0)
    clock.t = start + HOUR + 1
    assert rec.flush()


def test_a_route_whose_run_never_ended_isnt_in_use_until_now(tmp_path):
    """The program was killed on route 1 (Task Scheduler ended it, Windows
    restarted) and came back on route 2. Route 1's open segment used to read
    as "until now": half of every later range, with route 2's numbers."""
    now = T0 + 6 * HOUR
    clock = Clock()
    first = Recorder(tmp_path / "h", clock=clock, program="headless").start()
    _an_hour(first, clock, first.begin_run("t", "icmp", None, {}), T0, R2, 10.0)
    folder = _crashed(first, tmp_path)
    # The window, so that nothing ends the runner's run: reading must cope.
    second = Recorder(folder, clock=clock, program="gui").start()
    run = second.begin_run("t", "icmp", None, {})
    _an_hour(second, clock, run, now - HOUR, R3, 200.0, lose_every=5)
    reader = Reader(folder)
    try:
        (row,) = investigate.routes(reader, "t", now - 4 * HOUR, now, now=now)
        assert row.hops[1] == [R3] and row.share == 1.0
        assert row.seconds == pytest.approx(HOUR)
        assert row.dest_avg == 200.0 and row.dest_loss_pct == pytest.approx(20.0)
        old, new = investigate.routes(reader, "t", T0, now, now=now)
        assert old.hops[1] == [R2] and old.seconds == pytest.approx(HOUR - 10), "ends with its record"
        assert old.dest_avg == 10.0 and old.dest_loss_pct == 0.0
        assert new.spans[0][1] == now, "the run that is recording is on its route until now"
    finally:
        reader.close()
        second.end_run(run)
        second.close()


def test_an_ended_runs_open_segment_ends_with_the_run(tmp_path):
    clock = Clock()
    rec = Recorder(tmp_path, clock=clock).start()
    run = rec.begin_run("t", "icmp", None, {})
    _an_hour(rec, clock, run, T0, R2, 10.0)
    rec.end_run(run)
    rec.close()
    import sqlite3
    db = sqlite3.connect(tmp_path / "history.sqlite3", isolation_level=None)
    db.execute("UPDATE segments SET end = NULL")          # as files written before the fix have them
    db.close()
    reader = Reader(tmp_path)
    try:
        (row,) = investigate.routes(reader, "t", T0, T0 + 9 * HOUR, now=T0 + 9 * HOUR)
        assert row.spans == [(T0, T0 + HOUR + 1)]
    finally:
        reader.close()


def test_an_open_segment_ends_where_the_runs_next_one_begins(tmp_path):
    clock = Clock()
    rec = Recorder(tmp_path, clock=clock).start()
    run = rec.begin_run("t", "icmp", None, {})
    _an_hour(rec, clock, run, T0, R2, 10.0)
    _an_hour(rec, clock, run, T0 + HOUR, R3, 40.0)
    rec.end_run(run)
    rec.close()
    import sqlite3
    db = sqlite3.connect(tmp_path / "history.sqlite3", isolation_level=None)
    db.execute("UPDATE segments SET end = NULL WHERE start = ?", (T0,))
    db.close()
    reader = Reader(tmp_path)
    try:
        first, second = investigate.routes(reader, "t", T0, T0 + 9 * HOUR, now=T0 + 9 * HOUR)
        assert first.spans == [(T0, T0 + HOUR)] and first.dest_avg == 10.0
        assert second.dest_avg == 40.0
    finally:
        reader.close()


def test_a_slow_target_still_counts_as_recording(tmp_path):
    """Probed every five minutes, a run summarizes one minute in five."""
    clock = Clock()
    rec = Recorder(tmp_path, clock=clock).start()
    run = rec.begin_run("t", "icmp", None, {"interval": 300.0})
    rec.route(run, T0, [[R1a], [DEST]])
    for i in range(0, 1800, 300):
        clock.t = T0 + i
        rec.probe(run, clock.t, i, 2, DEST, 10.0, 0)
    clock.t = now = T0 + 1500 + 290                      # the next probe is 10 s away
    assert rec.flush()
    reader = Reader(tmp_path)
    try:
        (row,) = investigate.routes(reader, "t", T0, now, now=now)
        assert row.spans == [(T0, now)]
        # Hours later with nothing more recorded, it isn't.
        (row,) = investigate.routes(reader, "t", T0, now + 5 * HOUR, now=now + 5 * HOUR)
        assert row.spans[0][1] < now
    finally:
        reader.close()
        rec.end_run(run)
        rec.close()
