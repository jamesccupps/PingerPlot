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


def _names_only():
    from pingerplot import locating
    return locating.Locator(None)


def test_where_the_trouble_was_over_a_range(reader):
    """The live Map's verdict, from the range's hops: the destination lost a
    quarter of its probes, and nothing before it lost any."""
    rows = investigate.hops(reader, "svc.example.com", T0, T0 + 1199)
    stats = investigate.hop_stats(rows)
    # 600 replies at 10 ms and 300 at 40: 20 on average.
    assert [(s.ttl, s.sent, s.avg) for s in stats] == [(1, 1200, 1.0), (2, 1200, 5.0), (3, 1200, 20.0)]
    assert stats[2].address == DEST and stats[2].loss_pct == 25.0
    text = investigate.where_trouble(rows, _names_only(), reached=True)
    assert text.startswith(f"Loss reaching the destination starts at {DEST} (hop 3, 25%)")
    assert text.endswith(f"the most delay is added at {DEST} (+15 ms).")
    # The second half alone: the same loss, now at 50%.
    text = investigate.where_trouble(investigate.hops(reader, "svc.example.com", T0 + 600, T0 + 1199),
                                     _names_only(), reached=True)
    assert f"starts at {DEST} (hop 3, 50%)" in text


def test_where_the_trouble_was_needs_enough_probes():
    def hop(ttl, addr, sent, recv):
        return investigate.HopRow(ttl, sent, recv, [investigate.Router(addr, recv, 5.0, 4.0, 6.0, 0.5)])
    rows = [hop(1, R1a, 40, 40), hop(2, R2, 11, 11), hop(3, DEST, 40, 30)]
    assert investigate.where_trouble(rows, _names_only(), reached=True) == (
        "Too few probes in this range to say where the trouble was (11 at the quietest hop; "
        "it takes 20).")


def _rerouted(hop2):
    """Loss from hop 2 on, where two routers answered over the range (named
    ``hop2``): one before a reroute, one after it."""
    def router(addr, name, recv, avg):
        return investigate.Router(addr, recv, avg, avg - 1, avg + 1, 0.5, name)
    return [investigate.HopRow(1, 200, 200, [router(R1a, None, 200, 2.0)]),
            investigate.HopRow(2, 200, 188, [router(R2, hop2[0], 120, 5.0),
                                              router(R3, hop2[1], 68, 30.0)]),
            investigate.HopRow(3, 200, 188, [router(DEST, None, 188, 31.0)])]


def test_where_the_trouble_was_at_a_hop_two_routers_took_turns_at(reader):
    """Hop 2 was Chicago's router before a reroute and Denver's after, with
    the loss: placed by the busier one, the verdict blamed Chicago."""
    text = investigate.where_trouble(_rerouted(("ae1.cr1.chi1.example.net", "ae1.cr1.den1.example.net")),
                                     _names_only(), reached=True)
    assert text.startswith("Loss reaching the destination starts at the 2 routers at hop 2 (hop 2, 6%)")
    assert "Chicago" not in text
    text = investigate.where_trouble(_rerouted(("ae1.cr1.chi1.example.net", "ae2.cr2.chi1.example.net")),
                                     _names_only(), reached=True)
    assert text.startswith("Loss reaching the destination starts in Chicago, US (hop 2, 6%)"), \
        "both in one place: that place"


def test_where_the_trouble_was_with_a_destination_that_never_answered(reader):
    rows = investigate.hops(reader, "svc.example.com", T0, T0 + 1199)[:2]
    text = investigate.where_trouble(rows, _names_only(), reached=False)
    assert text.startswith("The destination doesn't answer, so where loss starts can't be told")
    assert investigate.where_trouble([], _names_only(), reached=True) == ""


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


# --- long ranges, from the hourly roll-up (F9) -------------------------------------

DAY = 86400.0
H_START = (int(T0 // 3600) + 1) * 3600.0          # an hour's start
MONTH_MINUTES = 30 * 1440 + 120                    # 30 days and two hours


@pytest.fixture
def month(tmp_path):
    """30 days and two hours of one target, a minute row each a minute: hop
    1 R1a at 1 ms, hop 2 the destination at 10 ms with one probe in 12
    lost and a 500 ms worst once an hour; route 1 for the first 15 days,
    route 2 after. Rolled up into hours as the clean-up does: all but the
    last two hours."""
    import sqlite3
    Recorder(tmp_path).start().close()
    m0, end = int(H_START // 60), H_START + MONTH_MINUTES * 60
    db = sqlite3.connect(tmp_path / "history.sqlite3", isolation_level=None)
    db.execute("BEGIN")
    db.execute("INSERT INTO runs(id, target, target_ip, mode, options, started, ended, program) "
               "VALUES(1, 't', ?, 'icmp', '{}', ?, ?, 'gui')", (DEST, H_START, end))
    db.executemany("INSERT INTO addrs(id, addr) VALUES(?, ?)", [(1, R1a), (2, DEST)])
    for rid, hop in ((1, R2), (2, R3)):
        db.execute("INSERT INTO routes(id, target, dest, hops, first) VALUES(?, 't', ?, ?, ?)",
                   (rid, DEST, f'[["{hop}"], ["{DEST}"]]', H_START))
    db.execute("INSERT INTO segments(run, route, start, end) VALUES(1, 1, ?, ?)",
               (H_START, H_START + 15 * DAY))
    db.execute("INSERT INTO segments(run, route, start, end) VALUES(1, 2, ?, ?)",
               (H_START + 15 * DAY, end))
    db.executemany("INSERT INTO minutes VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                   (row for m in range(m0, m0 + MONTH_MINUTES)
                    for row in ((1, m, 1, 1, 12, 12, 12.0, 1.0, 1.0, 0.0, 11),
                                (1, m, 2, 2, 12, 11, 110.0, 9.0, 500.0 if m % 60 == 30 else 11.0,
                                 11.0, 10))))
    db.execute("COMMIT")
    now = end + 60
    rec = Recorder(tmp_path, clock=lambda: now)
    rec._roll_hours = 24 * 40
    rec._roll_up(db, now)
    db.close()
    investigate._FACTS.clear()
    reader = Reader(tmp_path)
    assert reader.hours_until() == m0 + 30 * 1440, "all but the last two hours"
    yield reader, now
    reader.close()


def _readings(reader, since, until):
    pts = investigate.series(reader, "t", since, until)
    end = investigate.path_end(reader, "t", since, until)
    rows = investigate.hops(reader, "t", since, until, trim=True)
    return ((sum(p.sent for p in pts), sum(p.recv for p in pts), min(p.rtt_min for p in pts),
             max(p.rtt_max for p in pts)),
            (end.destination, end.point.sent, end.point.recv, end.point.avg, end.point.rtt_max),
            [(h.ttl, h.sent, h.recv,
              [(r.addr, r.avg, r.rtt_min, r.rtt_max, r.jitter) for r in h.routers]) for h in rows])


def test_a_long_range_reads_the_same_from_the_hours_as_from_the_minutes(month, monkeypatch):
    reader, now = month
    since, until = H_START, H_START + MONTH_MINUTES * 60 - 1
    hourly = _readings(reader, since, until)
    monkeypatch.setattr(investigate, "HOURS_FROM_S", float("inf"))
    investigate._FACTS.clear()
    assert _readings(reader, since, until) == hourly
    assert hourly[0] == (12 * MONTH_MINUTES, 11 * MONTH_MINUTES, 9.0, 500.0)


def test_a_long_range_still_reads_what_only_the_hours_have(month):
    """The size limit deletes the oldest minutes first; a month's range is
    whole from the hours, and the last two hours from the minutes."""
    import sqlite3
    reader, now = month
    db = sqlite3.connect(reader.path, isolation_level=None)
    db.execute("DELETE FROM minutes WHERE minute < ?", (reader.hours_until(),))
    db.close()
    investigate._FACTS.clear()
    (sent, recv, best, worst), end, rows = _readings(reader, H_START, now)
    assert (sent, recv, best, worst) == (12 * MONTH_MINUTES, 11 * MONTH_MINUTES, 9.0, 500.0)
    assert end[:3] == (True, 12 * MONTH_MINUTES, 11 * MONTH_MINUTES), \
        "the destination, known from the hours"
    assert [r[0] for r in rows] == [1, 2]
    first, second = investigate.routes(reader, "t", H_START, now, now=now)
    assert first.dest_sent + second.dest_sent == 12 * MONTH_MINUTES
    assert first.dest_sent == 12 * 15 * 1440, "each hour to the route in use at its middle"
    # A short range reads the minutes, and there are none before the last two hours
    # (its first 3-minute bucket may start before them).
    assert investigate.series(reader, "t", now - DAY, now)[0].t >= now - 2 * 3600 - 60 - 180


def test_a_long_ranges_points_are_whole_hours(month):
    reader, now = month
    since = now - 30 * DAY
    width = investigate.bucket_minutes(since, now)
    pts = investigate.series(reader, "t", since, now)
    assert width == 120 and len(pts) <= 600
    assert all(p.t % 3600 == 0 for p in pts)
    assert investigate.bucket_minutes(now - 7 * DAY, now) == 17, "a week: the minutes, as before"


# --- when nothing was monitoring (F9) ---------------------------------------------

def test_the_time_between_runs_is_not_monitored(tmp_path):
    """Two runs an hour apart, a range from before the first to after the
    second: the chart is to shade before, between and after."""
    clock = Clock()
    rec = Recorder(tmp_path, clock=clock).start()
    for start in (T0, T0 + 2 * HOUR):
        clock.t = start
        run = rec.begin_run("t", "icmp", None, {})
        rec.route(run, start, [[R1a], [DEST]])
        rec.probe(run, start, 1, 2, DEST, 10.0, 0)
        clock.t = start + HOUR
        rec.end_run(run)
    rec.close()
    reader = Reader(tmp_path)
    try:
        since, until = T0 - HOUR, T0 + 4 * HOUR
        spans = investigate.monitored(reader, "t", since, until, now=until)
        assert spans == [(T0, T0 + HOUR), (T0 + 2 * HOUR, T0 + 3 * HOUR)]
        assert investigate.not_monitored(spans, since, until) == [
            (since, T0), (T0 + HOUR, T0 + 2 * HOUR), (T0 + 3 * HOUR, until)]
        assert investigate.monitored(reader, "other", since, until, now=until) == []
        assert investigate.not_monitored([], since, until) == [(since, until)]
    finally:
        reader.close()


def test_a_run_nothing_ended_was_monitoring_until_its_record_stops(tmp_path):
    """Killed an hour in (B1): it monitored for that hour, not until now.
    A run that is still recording monitors until now."""
    now = T0 + 6 * HOUR
    clock = Clock()
    first = Recorder(tmp_path / "h", clock=clock, program="headless").start()
    _an_hour(first, clock, first.begin_run("t", "icmp", None, {}), T0, R2, 10.0)
    folder = _crashed(first, tmp_path)
    clock.t = now - HOUR
    second = Recorder(folder, clock=clock, program="gui").start()
    run = second.begin_run("t", "icmp", None, {})
    _an_hour(second, clock, run, now - HOUR, R3, 20.0)
    reader = Reader(folder)
    try:
        spans = investigate.monitored(reader, "t", T0, now, now=now)
        assert spans[0] == (T0, pytest.approx(T0 + HOUR - 10)), "ends with its record"
        assert spans[1] == (now - HOUR, now), "the run that is recording, until now"
    finally:
        reader.close()
        second.end_run(run)
        second.close()


def test_two_programs_monitoring_at_once_is_one_span(tmp_path):
    clock = Clock()
    gui = Recorder(tmp_path, clock=clock, program="gui").start()
    head = Recorder(tmp_path, clock=clock, program="headless").start()
    a = gui.begin_run("t", "icmp", None, {})
    clock.t = T0 + 600
    b = head.begin_run("t", "icmp", None, {})
    clock.t = T0 + 1200
    gui.end_run(a)
    clock.t = T0 + 1800
    head.end_run(b)
    gui.close()
    head.close()
    reader = Reader(tmp_path)
    try:
        assert investigate.monitored(reader, "t", T0 - 60, T0 + HOUR, now=T0 + HOUR) == [
            (T0, T0 + 1800)]
        assert investigate.monitored(reader, "t", T0 + 300, T0 + 900, now=T0 + HOUR) == [
            (T0 + 300, T0 + 900)], "clipped to the range"
    finally:
        reader.close()


# --- a destination that never answers (2026-12 review, A5) -----------------------

def _silent(rec, clock, run, start, minutes=20, last_lost_every=0):
    """A run to a host that never answers pings, as the engine records it:
    the first trace probes every TTL to 30 once (routers at 1 to 11, nothing
    past them), then each round probes hops 1 to 11, a second apart."""
    rec.set_target_ip(run, DEST)
    clock.t = start
    for ttl in range(1, 31):
        rec.probe(run, start, 0, ttl, f"198.51.100.{ttl}" if ttl <= 11 else None,
                  float(ttl) if ttl <= 11 else None, 11013 if ttl <= 11 else 11010)
    rec.route(run, start, [[f"198.51.100.{ttl}"] for ttl in range(1, 12)])
    for i in range(1, minutes * 60):
        clock.t = start + i
        for ttl in range(1, 12):
            lost = ttl == 11 and last_lost_every and i % last_lost_every == 0
            rec.probe(run, clock.t, i, ttl, None if lost else f"198.51.100.{ttl}",
                      None if lost else float(ttl), 11010 if lost else 11013)
    clock.t = start + minutes * 60 + 61
    assert rec.flush()


def test_a_destination_that_never_answers_is_not_called_the_destination(tmp_path):
    """The deepest hop of each minute was taken for the destination: a
    router's 6% loss and 11 ms were "the destination's", and the first
    minute's one-probe rows out to TTL 30 made it 100% lost then."""
    clock = Clock()
    rec = Recorder(tmp_path, clock=clock).start()
    run = rec.begin_run("quiet.example.net", "icmp", None, {})
    _silent(rec, clock, run, T0, last_lost_every=16)
    rec.end_run(run)
    rec.close()
    reader = Reader(tmp_path)
    try:
        end = investigate.path_end(reader, "quiet.example.net", T0, T0 + 1200)
        assert not end.destination and end.ttls == (11,)
        assert end.point.avg == 11.0
        assert end.point.loss_pct == pytest.approx(100 * 74 / 1200, abs=0.01)
        pts = investigate.series(reader, "quiet.example.net", T0, T0 + 1199, buckets=20)
        assert len(pts) == 20 and all(p.avg == 11.0 for p in pts)
        assert pts[0].loss_pct < 10, "the first trace's lost probes past hop 11 aren't the end of the path"
        (route,) = investigate.routes(reader, "quiet.example.net", T0, T0 + 1200, now=T0 + 1300)
        assert route.dest_avg == 11.0, "the route's numbers are the last hop's, as the page says"
    finally:
        reader.close()


def test_the_hops_table_leaves_out_the_first_traces_leftovers(tmp_path):
    clock = Clock()
    rec = Recorder(tmp_path, clock=clock).start()
    run = rec.begin_run("quiet.example.net", "icmp", None, {})
    _silent(rec, clock, run, T0)
    rec.end_run(run)
    rec.close()
    reader = Reader(tmp_path)
    try:
        rows = investigate.hops(reader, "quiet.example.net", T0, T0 + 1200, trim=True)
        assert [h.ttl for h in rows] == list(range(1, 12))
        assert len(investigate.hops(reader, "quiet.example.net", T0, T0 + 1200)) == 30, \
            "untrimmed, for the callers that only ask which routers answered"
    finally:
        reader.close()


def test_a_destination_down_for_the_whole_range_is_still_the_destination(tmp_path):
    """An hour on which it answered, then an hour of outage: the second hour
    alone has nothing from its address, and it is still the destination,
    100% lost, and still in the Hops table."""
    clock = Clock()
    rec = Recorder(tmp_path, clock=clock).start()
    run = rec.begin_run("svc.example.com", "icmp", None, {})
    rec.set_target_ip(run, DEST)
    _an_hour(rec, clock, run, T0, R2, 10.0)
    _an_hour(rec, clock, run, T0 + HOUR, R2, 10.0, lose_every=1)
    rec.end_run(run)
    rec.close()
    reader = Reader(tmp_path)
    try:
        end = investigate.path_end(reader, "svc.example.com", T0 + HOUR + 60, T0 + 2 * HOUR)
        assert end.destination and end.ttls == (3,) and end.point.loss_pct == 100.0
        rows = investigate.hops(reader, "svc.example.com", T0 + HOUR + 60, T0 + 2 * HOUR, trim=True)
        assert [h.ttl for h in rows] == [3]
    finally:
        reader.close()


def test_a_refused_connection_is_the_destination_answering(tmp_path):
    """TCP: a closed port answers with a reset, from the destination's own
    address, with no round trip."""
    clock = Clock()
    rec = Recorder(tmp_path, clock=clock).start()
    run = rec.begin_run("svc.example.com", "tcp", 443, {})
    rec.set_target_ip(run, DEST)
    for i in range(0, 600, 5):
        clock.t = T0 + i
        rec.probe(run, clock.t, i, 1, R1a, 2.0, 11013)
        rec.probe(run, clock.t, i, 2, DEST, None, 10061)
    clock.t = T0 + 700
    rec.end_run(run)
    rec.close()
    reader = Reader(tmp_path)
    try:
        end = investigate.path_end(reader, "svc.example.com", T0, T0 + 600)
        assert end.destination and end.ttls == (2,) and end.point.loss_pct == 100.0
        assert [h.ttl for h in investigate.hops(reader, "svc.example.com", T0, T0 + 600, trim=True)] == [1, 2]
    finally:
        reader.close()


def test_the_destinations_minutes_are_not_mixed_with_a_routers(tmp_path):
    """One run reached its address, the next (a name that moved to a host
    that ignores pings) didn't: over both, the line is the destination's
    alone, with nothing where it wasn't measured."""
    clock = Clock()
    rec = Recorder(tmp_path, clock=clock).start()
    first = rec.begin_run("svc.example.com", "icmp", None, {})
    rec.set_target_ip(first, DEST)
    _an_hour(rec, clock, first, T0, R2, 10.0)
    rec.end_run(first)
    second = rec.begin_run("svc.example.com", "icmp", None, {})
    _silent(rec, clock, second, T0 + HOUR + 60)
    rec.end_run(second)
    rec.close()
    reader = Reader(tmp_path)
    try:
        end = investigate.path_end(reader, "svc.example.com", T0, T0 + 3 * HOUR)
        assert end.destination and end.point.avg == 10.0
        pts = investigate.series(reader, "svc.example.com", T0, T0 + 3 * HOUR, buckets=10 ** 6)
        assert pts and all(p.t < T0 + HOUR + 60 for p in pts)
    finally:
        reader.close()


def test_a_destination_that_starts_answering_is_seen_on_the_next_load(tmp_path):
    """What a run's record says is kept between loads and only the minutes
    since are read: the answer that comes later must still count."""
    clock = Clock()
    rec = Recorder(tmp_path, clock=clock).start()
    run = rec.begin_run("late.example.net", "icmp", None, {})
    _silent(rec, clock, run, T0, minutes=5)
    reader = Reader(tmp_path)
    try:
        assert not investigate.path_end(reader, "late.example.net", T0, clock.t).destination
        start = T0 + 400
        for i in range(0, 300):
            clock.t = start + i
            for ttl in range(1, 12):
                rec.probe(run, clock.t, i, ttl, f"198.51.100.{ttl}", float(ttl), 11013)
            rec.probe(run, clock.t, i, 12, DEST, 30.0, 0)
        clock.t = start + 361
        assert rec.flush()
        end = investigate.path_end(reader, "late.example.net", start, clock.t)
        assert end.destination and end.ttls == (12,) and end.point.avg == 30.0
    finally:
        reader.close()
        rec.end_run(run)
        rec.close()


def test_a_run_where_nothing_answered_says_so(tmp_path):
    clock = Clock()
    rec = Recorder(tmp_path, clock=clock).start()
    run = rec.begin_run("dark.example.net", "icmp", None, {})
    rec.set_target_ip(run, DEST)
    for ttl in range(1, 31):
        rec.probe(run, T0, 0, ttl, None, None, 11010)
    clock.t = T0 + 120
    rec.end_run(run)
    rec.close()
    reader = Reader(tmp_path)
    try:
        end = investigate.path_end(reader, "dark.example.net", T0, T0 + 120)
        assert end.point is None and end.silent
        assert investigate.hops(reader, "dark.example.net", T0, T0 + 120, trim=True) == []
        assert not investigate.path_end(reader, "dark.example.net", T0 + 600, T0 + 900).silent
    finally:
        reader.close()


def test_a_run_with_no_address_recorded_ends_at_its_destination_as_before(tmp_path):
    """A run whose address was never recorded: nothing says its last hop
    isn't the destination, so it is read as it always was."""
    clock = Clock()
    rec = Recorder(tmp_path, clock=clock).start()
    run = rec.begin_run("svc.example.com", "icmp", None, {})
    _an_hour(rec, clock, run, T0, R2, 10.0)
    rec.end_run(run)
    rec.close()
    reader = Reader(tmp_path)
    try:
        end = investigate.path_end(reader, "svc.example.com", T0, T0 + HOUR)
        assert end.destination and end.ttls == (3,) and end.point.avg == 10.0
    finally:
        reader.close()


# --- a path that flips between two routes (2026-12 review, B5) -------------------

def test_routes_of_a_month_of_flipping_take_one_pass(tmp_path):
    """24 days of a path flipping between two routes every 5 minutes: each
    minute was tested against every span, 9.5 s for 30 days. (A range of
    HOURS_FROM_S or more is read an hour at a time: each hour goes to the
    route in use at its middle, and a 5-minute flip can't be told apart.)"""
    import sqlite3
    import time
    rec = Recorder(tmp_path)
    rec.start()
    rec.close()
    db = sqlite3.connect(tmp_path / "history.sqlite3", isolation_level=None)
    days, flip = 24, 300
    assert days * 86400 < investigate.HOURS_FROM_S
    t0 = T0
    m0 = int(t0 // 60)
    db.execute("BEGIN")
    db.execute("INSERT INTO runs(id, target, target_ip, mode, options, started, ended, program) "
               "VALUES(1, 't', ?, 'icmp', '{}', ?, ?, 'gui')", (DEST, t0, t0 + days * 86400))
    db.execute("INSERT INTO addrs(id, addr) VALUES(1, ?)", (DEST,))
    for rid, hop in ((1, R2), (2, R3)):
        db.execute("INSERT INTO routes(id, target, dest, hops, first) VALUES(?, 't', ?, ?, ?)",
                   (rid, DEST, f'[["{hop}"], ["{DEST}"]]', t0))
    db.executemany("INSERT INTO minutes VALUES(1, ?, 2, 1, 24, 24, ?, 9.0, 12.0, 0.0, 23)",
                   ((m, 240.0 if (m - m0) * 60 // flip % 2 == 0 else 480.0)
                    for m in range(m0, m0 + days * 1440)))
    db.executemany("INSERT INTO segments(run, route, start, end) VALUES(1, ?, ?, ?)",
                   ((1 + i % 2, t0 + i * flip, t0 + (i + 1) * flip) for i in range(days * 86400 // flip)))
    db.execute("COMMIT")
    db.close()
    reader = Reader(tmp_path)
    try:
        started = time.perf_counter()
        first, second = investigate.routes(reader, "t", t0, t0 + days * 86400, now=t0 + days * 86400)
        elapsed = time.perf_counter() - started
        assert first.dest_sent == second.dest_sent == days * 1440 // 2 * 24
        assert first.dest_avg == 10.0 and second.dest_avg == 20.0
        assert elapsed < 3.0, f"{elapsed:.1f} s"
    finally:
        reader.close()


def test_a_minute_in_two_overlapping_spans_counts_once(tmp_path):
    """Two programs on one target: their runs' segments overlap."""
    clock = Clock()
    gui = Recorder(tmp_path, clock=clock, program="gui").start()
    headless = Recorder(tmp_path, clock=clock, program="headless").start()
    a = gui.begin_run("t", "icmp", None, {})
    b = headless.begin_run("t", "icmp", None, {})
    gui.route(a, T0, [[R2], [DEST]])
    headless.route(b, T0 + 600, [[R3], [DEST]])
    for i in range(0, 1200, 10):
        clock.t = T0 + i
        gui.probe(a, clock.t, i, 2, DEST, 10.0, 0)
    clock.t = T0 + 1300
    for rec, run in ((gui, a), (headless, b)):
        rec.end_run(run)
        rec.close()
    reader = Reader(tmp_path)
    try:
        rows = investigate.routes(reader, "t", T0, T0 + 1200, now=T0 + 1300)
        assert sum(r.dest_sent for r in rows) == 120
        assert [r.dest_sent for r in rows] == [120, 0], "to the route met first, as before"
    finally:
        reader.close()
