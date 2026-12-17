"""The History page: loads what was recorded, fills its tables, filters and
exports. Data goes into the test's own settings folder (gui_harness points
APPDATA there), through a real Recorder."""
import csv
import time

import pytest

from pingerplot import gui_history, history
from pingerplot.gui_history import HistoryPage, export, nice_max, route_colour

DEST, R1, R2 = "203.0.113.9", "198.51.100.1", "198.51.100.2"


def _record(now, folder=None):
    """Twenty minutes ending a minute before ``now``: route 1, then route 2
    (slower, lossy), with a reroute and an alert."""
    t0 = (int(now // 60) - 21) * 60.0
    clock = [t0]
    rec = history.Recorder(folder, clock=lambda: clock[0]).start()
    run = rec.begin_run("svc.example.com", "icmp", None, {})
    rec.set_target_ip(run, DEST)
    rec.route(run, t0, [[R1], [DEST]])
    for i in range(0, 1200, 2):
        t = t0 + i
        clock[0] = t
        if i == 600:
            rec.route(run, t, [[R2], [DEST]])
            rec.event(run, t, "route", f"Route changed at hop 1: {R1} -> {R2}")
            rec.event(run, t + 1, "alert", "Hop 2 (svc.example.com): 25% packet loss")
            rec.event(run, t + 2, "info", "=HYPERLINK(\"http://x\") a note")
        second = i >= 600
        rec.probe(run, t, i, 1, R2 if second else R1, 2.0, 0)
        lost = second and i % 8 == 0
        rec.probe(run, t, i, 2, None if lost else DEST, None if lost else (40.0 if second else 10.0),
                  11010 if lost else 0)
    clock[0] = now
    rec.end_run(run)
    rec.close()
    return t0


def _drain(app):
    """Run what the query thread posted (the fixture stops Tk's own loop)."""
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        while not app._ui_jobs.empty():
            app._ui_jobs.get()()
        if app.history_page is not None and app.history_page.data is not None:
            app.root.update()
            return
        time.sleep(0.02)
    raise AssertionError("the history never loaded")


@pytest.fixture
def page(app):
    now = time.time()
    _record(now)
    app._show_page("history", "svc.example.com")
    _drain(app)
    p = app.history_page
    p.range_var.set("Last hour")
    p.data = None
    _drain(app)
    return p


def test_the_page_shows_the_target_and_its_routes(page):
    assert page.target_var.get() == "svc.example.com"
    assert "svc.example.com" in page.summary.cget("text")
    assert "2 route(s)" in page.detail.cget("text") and "1 alert(s)" in page.detail.cget("text")
    rows = [page.routes_tree.item(i) for i in page.routes_tree.get_children()]
    assert [r["text"].strip() for r in rows] == ["1", "2"]
    good, bad = (r["values"] for r in rows)
    assert good[2] == "10 ms" and bad[2] == "40 ms"
    assert bad[3] != "0.0%", "the second route was the lossy one"


def test_the_page_says_where_the_trouble_was(page):
    """The live Map's verdict, over the range: the destination lost probes
    in the second ten minutes and nothing before it did."""
    assert page.trouble.cget("text").startswith(
        f"Where the trouble was: Loss reaching the destination starts at {DEST} (hop 2, ")


def test_hops_list_both_routers_at_hop_1(page):
    tree = page.hops_tree
    first = tree.get_children()[0]
    assert tree.item(first, "text") == "Hop 1"
    routers = [tree.item(c, "values")[0] for c in tree.get_children(first)]
    assert sorted(routers) == [R1, R2]


def test_events_filter_and_search(page):
    def shown():
        return [page.events_tree.item(i, "values")[1] for i in page.events_tree.get_children()]
    assert sorted(shown()) == ["alert", "info", "route"]
    page.kind_vars["alert"].set(False)
    page._fill_events()
    assert sorted(shown()) == ["info", "route"]
    page.search_var.set("changed")
    assert shown() == ["route"]


def test_earlier_steps_back_and_later_comes_forward(page, app):
    assert page.later_btn.instate(["disabled"]), "can't go later than now"
    page.data = None                         # wait for the new range, not the old one
    page._step(-1)
    _drain(app)
    assert page.until is not None
    assert not page.later_btn.instate(["disabled"])
    page._step(1)
    assert page.until is None


def test_picking_a_hop_graphs_it(page, app):
    first = page.hops_tree.get_children()[0]
    page.hops_tree.selection_set(first)
    page._pick_hop()
    assert page.hop == 1
    page.data = None
    _drain(app)
    assert all(p.avg == 2.0 for p in page.data["series"] if p.avg is not None)


def test_the_page_knows_when_nothing_was_monitoring(page, app):
    """Twenty minutes recorded in the last hour: the forty before them were
    no run's, and the pointer there says so rather than read out a point."""
    ((start, end),) = page.data["monitored"]
    assert page.data["since"] < start < end <= page.data["until"]
    # The test root is never shown: on X11 the canvas would report 1 x 1,
    # and the pointer would be off the chart wherever it went.
    page.canvas.winfo_width, page.canvas.winfo_height = (lambda: 900), (lambda: 300)

    def hover(x):
        page._hover(type("E", (), {"x": x, "y": 100})())
        (text,) = [page.canvas.itemcget(i, "text") for i in page.canvas.find_withtag("hover")
                   if page.canvas.type(i) == "text"]
        return text
    assert hover(app.s(52) + 2).startswith("Not monitoring")
    assert "(best 40, worst 40)" in hover(page.canvas.winfo_width() - app.s(16) - 2)


def _record_quiet(now):
    """Twenty minutes to a host that never answers pings, as the engine
    records it: a first trace out to TTL 30, then rounds to hop 2."""
    t0 = (int(now // 60) - 21) * 60.0
    clock = [t0]
    rec = history.Recorder(clock=lambda: clock[0]).start()
    run = rec.begin_run("quiet.example.net", "icmp", None, {})
    rec.set_target_ip(run, DEST)
    for ttl in range(1, 31):
        addr = {1: R1, 2: R2}.get(ttl)
        rec.probe(run, t0, 0, ttl, addr, 2.0 * ttl if addr else None, 11013 if addr else 11010)
    for i in range(2, 1200, 2):
        clock[0] = t0 + i
        rec.probe(run, clock[0], i, 1, R1, 2.0, 11013)
        lost = (i // 2) % 10 == 1               # 60 of the 600 probes at hop 2
        rec.probe(run, clock[0], i, 2, None if lost else R2, None if lost else 4.0, 11010 if lost else 11013)
    clock[0] = now
    rec.end_run(run)
    rec.close()


def test_a_destination_that_never_answers_is_named_as_the_last_hop(page, app):
    """It was "4 ms average, 10% loss at the destination", from a router,
    with 28 more hops of one lost probe each in the Hops table."""
    _record_quiet(time.time())
    page.target_var.set("quiet.example.net")
    page._pick_target()
    page.data = None
    _drain(app)
    summary = page.summary.cget("text")
    assert "no reply from the destination" in summary and "at the destination" not in summary
    assert "Last hop that answers (hop 2): 4.0 ms average, 10.0% loss" in summary
    assert page.chart_note.cget("text").startswith("Graphing the last hop that answers.")
    assert page.routes_tree.heading("loss", "text") == "Last hop loss"
    assert [page.hops_tree.item(i, "text") for i in page.hops_tree.get_children()] == ["Hop 1", "Hop 2"]
    assert page.trouble.cget("text").startswith(
        "Where the trouble was: The destination doesn't answer, so where loss starts can't be told")
    page.target_var.set("svc.example.com")
    page._pick_target()
    page.data = None
    _drain(app)
    assert page.summary.cget("text").endswith("at the destination")
    assert page.routes_tree.heading("loss", "text") == "Destination loss"


def test_an_empty_history_says_so(app):
    app._show_page("history")
    _drain(app)
    assert app.history_page.summary.cget("text") == "Nothing recorded yet."


def test_export_writes_each_kind_and_defangs_formulas(tmp_path):
    folder = tmp_path / "h"
    now = time.time()
    t0 = _record(now, folder)
    out = tmp_path / "events.csv"
    assert export("events", "svc.example.com", t0, now, str(out), folder=folder) == 3
    rows = list(csv.reader(out.open(encoding="utf-8")))
    assert rows[0][0] == "# PingerPlot history" and rows[1][:3] == ["time", "iso_time", "kind"]
    assert any(r[3].startswith("'=HYPERLINK") for r in rows[2:]), "a formula must not run in Excel"
    n = export("minutes", "svc.example.com", t0, now, str(tmp_path / "m.csv"), folder=folder)
    assert n >= 20
    n = export("probes", "svc.example.com", t0, now, str(tmp_path / "p.csv"), folder=folder)
    assert n == 1200
    with pytest.raises(ValueError):
        export("everything", "svc.example.com", t0, now, str(tmp_path / "x.csv"), folder=folder)


def test_export_is_never_written_through_a_planted_link(tmp_path, monkeypatch):
    """Run as administrator, PingerPlot wrote the export wherever a link
    planted as its .part file pointed, then renamed the link into place."""
    import os
    from pingerplot import settings
    folder = tmp_path / "h"
    now = time.time()
    t0 = _record(now, folder)
    monkeypatch.setattr(settings, "_links_reported", set(), raising=False)
    victim = tmp_path / "victim.txt"
    victim.write_text("not PingerPlot's to overwrite\n", encoding="utf-8")
    part = tmp_path / "events.csv.part"
    try:
        os.symlink(victim, part)
    except (OSError, NotImplementedError) as exc:       # Windows without Developer Mode
        pytest.skip(f"can't make a file symlink here: {exc}")
    with pytest.raises(settings.LinkRefused):
        export("events", "svc.example.com", t0, now, str(tmp_path / "events.csv"), folder=folder)
    assert victim.read_text(encoding="utf-8") == "not PingerPlot's to overwrite\n"
    assert os.path.islink(part), "left where it is, for whoever looks into it"
    assert not (tmp_path / "events.csv").exists()


def test_export_runs_off_the_window_thread(page, app, tmp_path, monkeypatch):
    """A week of every probe is millions of rows: the window must not wait
    for them (2026-11 review: 18 s frozen, 2 GB)."""
    out = tmp_path / "probes.csv"
    shown = []
    monkeypatch.setattr(gui_history.filedialog, "asksaveasfilename", lambda **_k: str(out))
    monkeypatch.setattr(gui_history.messagebox, "showinfo", lambda *a, **_k: shown.append(a[1]))
    monkeypatch.setattr(gui_history, "EXPORT_PROGRESS_EVERY", 100)
    page._export("probes")
    assert page.export_btn.instate(["disabled"]), "one export at a time"
    deadline = time.monotonic() + 10
    while not shown and time.monotonic() < deadline:
        while not app._ui_jobs.empty():
            app._ui_jobs.get()()
        time.sleep(0.02)
    assert shown and shown[0].startswith("1,200 rows")
    assert not page.export_btn.instate(["disabled"]) and page.export_btn.cget("text") == "Export…"
    assert len(list(csv.reader(out.open(encoding="utf-8")))) == 1202


def test_the_range_is_saved_as_an_html_report(page, app, tmp_path, monkeypatch):
    out = tmp_path / "report.html"
    shown = []
    monkeypatch.setattr(gui_history.filedialog, "asksaveasfilename", lambda **_k: str(out))
    monkeypatch.setattr(gui_history.messagebox, "showinfo", lambda *a, **_k: shown.append(a[1]))
    page._save_report()
    assert page.export_btn.instate(["disabled"]) or shown, "written off the window's thread"
    assert _pump(app, lambda: shown)
    assert str(out) in shown[0] and page.export_btn.cget("text") == "Export…"
    text = out.read_text(encoding="utf-8")
    assert "<h1>svc.example.com</h1>" in text and "Where the trouble was: Loss" in text
    assert "<th>95th percentile</th><td>40 ms</td>" in text, "from the probes: the range is an hour"


def test_export_streams_and_a_failed_one_leaves_no_file(tmp_path, monkeypatch):
    folder = tmp_path / "h"
    now = time.time()
    t0 = _record(now, folder)
    reader = history.Reader(folder)
    assert not isinstance(reader.probes("svc.example.com", t0, now, lazy=True), list)
    reader.close()
    real = history.Reader.probes

    def breaks_halfway(self, *a, **k):
        for i, row in enumerate(real(self, *a, **k)):
            if i == 10:
                raise history.sqlite3.OperationalError("disk I/O error")
            yield row
    monkeypatch.setattr(history.Reader, "probes", breaks_halfway)
    out = tmp_path / "p.csv"
    with pytest.raises(history.sqlite3.OperationalError):
        export("probes", "svc.example.com", t0, now, str(out), folder=folder)
    assert list(tmp_path.glob("p.csv*")) == []


@pytest.mark.parametrize("v, top", [(7, 8), (11, 12), (62, 80), (100, 100), (101, 120), (249, 250)])
def test_the_axis_top_is_a_round_number(v, top):
    assert nice_max(v) == pytest.approx(top)


def test_route_colours_are_stable_and_fold_to_grey():
    assert route_colour(0, False) == gui_history.ROUTE_COLOURS[False][0]
    assert route_colour(5, True) == gui_history.ROUTE_COLOURS[True][5]
    assert route_colour(6, False) == gui_history.OTHER_ROUTE[False]
    assert route_colour(-1, True) == gui_history.OTHER_ROUTE[True]


def test_the_history_tab_is_in_the_header(app):
    assert "history" in app.nav._labels
    assert isinstance(HistoryPage, type)


def test_hops_show_each_routers_name_place_and_network(app):
    from pingerplot.geoip import GeoInfo
    now = time.time()
    rec = app.recorder
    run = rec.begin_run("named.example.com", "icmp", None, {})
    for i in range(30):
        rec.probe(run, now - 1800 + i, i, 1, R1, 3.0, 0)
    rec.name(R1, "be3036.ccr22.dfw01.atlas.example.com")
    rec.end_run(run)
    rec.flush()
    # As a cache loaded from disk holds it: answered, so never asked again.
    app.geo.cache[R1] = GeoInfo(1, 2, "Elsewhere", "", "US", "ISP", 64500, "Example Transit")
    app.geo._seen.add(R1)
    app._show_page("history", "named.example.com")
    _drain(app)
    tree = app.history_page.hops_tree
    values = tree.item(tree.get_children()[0], "values")
    assert values[0] == R1 and values[1].startswith("be3036")
    assert values[2] == "Dallas, US", "the name's answer, not the database's"
    assert values[3] == "AS64500 ISP"


# --- the chart across gaps in the record (2026-12 review, B4) -------------------

class _Canvas:
    """Records what draw_chart draws: no window needed to check geometry."""

    def __init__(self, width=1100, height=240):
        self.w, self.h, self.items = width, height, []

    def winfo_width(self):
        return self.w

    def winfo_height(self):
        return self.h

    def delete(self, *_a):
        pass

    def __getattr__(self, name):
        if not name.startswith("create_"):
            raise AttributeError(name)
        return lambda *args, **kw: self.items.append((name[7:], args, kw))


class _Ink:
    col = {k: k for k in ("grid", "axis_text", "title", "loss", "line", "fill", "graph_bg")}
    s = staticmethod(int)
    font = staticmethod(lambda *_a: ("x", 9))


CHART_UNTIL = 1_800_000_000.0 - 1_800_000_000.0 % 180
CHART_SINCE = CHART_UNTIL - 86400


def _draw(series, monitored=None):
    """A 24-hour chart of ``series`` ((minute, lost of 72) per 3-minute
    bucket) on a recording canvas, and minutes along its time axis."""
    from pingerplot.investigate import Point
    points = [Point(CHART_SINCE + minute * 60.0, 72, 72 - lost, None if lost == 72 else 20.0,
                    19.0, 25.0, 1.0) for minute, lost in series]
    canvas = _Canvas()
    data = {"since": CHART_SINCE, "until": CHART_UNTIL, "series": points, "routes": [],
            "route_index": {}, "events": []}
    if monitored is not None:
        data["monitored"] = [(CHART_SINCE + a * 60.0, CHART_SINCE + b * 60.0) for a, b in monitored]
    gui_history.draw_chart(canvas, _Ink, data, False, None)
    per_minute = (canvas.w - 16 - 52) / 1440.0
    return canvas, lambda x: (x - 52) / per_minute


def _chart(series, monitored=None):
    """The loss bars and the latency strokes, in minutes along the time axis."""
    canvas, minute = _draw(series, monitored)
    bars = [(minute(a[0]), minute(a[2])) for kind, a, kw in canvas.items
            if kind == "rectangle" and kw.get("fill") == "loss"]
    lines = [[minute(x) for x in a[0][0::2]] for kind, a, kw in canvas.items
             if kind == "line" and kw.get("fill") == "line"]
    dots = [minute((a[0] + a[2]) / 2) for kind, a, kw in canvas.items
            if kind == "oval" and kw.get("fill") == "line"]
    return bars, lines, dots


def _shaded(series, monitored):
    """The not-monitoring shading: (from, to) in minutes, and its labels."""
    canvas, minute = _draw(series, monitored)
    shade = [(round(minute(a[0]), 1), round(minute(a[2]), 1)) for kind, a, kw in canvas.items
             if kind == "rectangle" and kw.get("fill") == "grid" and a[1] == 46]
    labels = [kw["text"] for kind, _a, kw in canvas.items if kind == "text"
              and kw.get("text") == "Not monitoring"]
    return shade, labels


# 02:00-02:30 with one bucket lost outright, then nothing until 21:00-21:30.
TWO_HALF_HOURS = ([(120 + i * 3, 72 if i == 4 else 0) for i in range(10)]
                  + [(1260 + i * 3, 0) for i in range(10)])


def test_a_loss_bar_is_as_wide_as_the_time_it_stands_for():
    """Sized by the number of points, 3 minutes of loss drew 71 minutes wide."""
    bars, _lines, _dots = _chart(TWO_HALF_HOURS)
    ((left, right),) = bars
    assert left == pytest.approx(132, abs=1) and 0 < right - left <= 3.0


def test_the_latency_line_stops_where_the_record_does():
    """It ran straight across 18.6 hours in which nothing was recorded."""
    _bars, lines, _dots = _chart(TWO_HALF_HOURS)
    assert len(lines) == 3, "before the lost bucket, after it, and the evening's half-hour"
    for xs in lines:
        assert max(b - a for a, b in zip(xs, xs[1:])) == pytest.approx(3, abs=0.01)
    assert lines[0][-1] < 135 < lines[1][0] and lines[1][-1] < 150 and lines[2][0] > 1260


def test_a_bucket_with_no_neighbors_is_a_dot():
    _bars, lines, dots = _chart([(300, 0), (600, 0), (603, 0), (900, 0)])
    assert len(lines) == 1 and len(dots) == 2
    assert dots[0] == pytest.approx(301.5, abs=0.01) and dots[1] == pytest.approx(901.5, abs=0.01)


def test_the_time_nothing_was_monitoring_is_shaded():
    """Two half-hour runs in a day: before, between and after them nobody was
    monitoring, and the chart said so no differently from a quiet target."""
    shade, labels = _shaded(TWO_HALF_HOURS, [(120, 150), (1260, 1290)])
    assert shade == [(0, 120), (150, 1260), (1290, 1440)]
    assert labels == ["Not monitoring"], "named where the words fit"
    shade, _labels = _shaded(TWO_HALF_HOURS, [(0, 1440)])
    assert shade == [], "monitored all day"
    assert _shaded(TWO_HALF_HOURS, None) == ([], []), "nothing known of the runs: nothing shaded"


def test_the_line_breaks_across_time_nothing_was_monitoring():
    """A restart that leaves a gap shorter than a bucket and a half: the
    buckets either side are neighbors, and the line ran straight across."""
    steady = [(i * 3, 0) for i in range(480)]
    _bars, lines, _dots = _chart(steady, [(0, 600), (603, 1440)])
    assert len(lines) == 2
    assert lines[0][-1] < 600 and lines[1][0] > 603
    # Too narrow to draw (a minute is under a pixel here): not shaded, not broken.
    _bars, lines, _dots = _chart(steady, [(0, 600), (601, 1440)])
    assert len(lines) == 1
    assert _shaded(steady, [(0, 600), (601, 1440)])[0] == []


def test_an_unbroken_record_is_one_line_and_bars_side_by_side():
    bars, lines, dots = _chart([(i * 3, 36) for i in range(480)])
    assert len(lines) == 1 and len(lines[0]) == 480 and dots == []
    assert len(bars) == 480
    assert all(0 <= b[0] - a[1] <= 2.0 for a, b in zip(bars, bars[1:])), "a pixel apart, no overlap"
    assert bars[0][0] == pytest.approx(0, abs=0.01) and bars[-1][1] <= 1440


# --- best to worst (F9) -----------------------------------------------------------

def _band(worst, at=(), steady=25.0, buckets=range(480)):
    """A day of 3-minute buckets averaging 20 ms (best 19, ``steady`` worst),
    with ``worst`` as the worst reply in the buckets ``at``: the band's
    shapes as (kind, points), and the axis' top label."""
    from pingerplot.investigate import Point
    points = [Point(CHART_SINCE + i * 180.0, 72, 72, 20.0, 19.0, worst if i in at else steady, 1.0)
              for i in buckets]
    canvas = _Canvas()
    gui_history.draw_chart(canvas, _Ink, {"since": CHART_SINCE, "until": CHART_UNTIL, "series": points,
                                         "routes": [], "route_index": {}, "events": []}, False, None)
    shapes = [(kind, a[0] if kind == "polygon" else a) for kind, a, kw in canvas.items
              if kw.get("fill") == "fill"]
    labels = [kw["text"] for kind, a, kw in canvas.items if kind == "text" and a[0] == 52 - 8]
    return shapes, labels[-1]


def test_a_spike_inside_a_bucket_shows_as_the_band():
    """A two-second reply moves its bucket's 20 ms average by a millisecond:
    the line alone hid it."""
    shapes, top = _band(2000.0, at=(100,))
    ((kind, poly),) = shapes
    assert kind == "polygon"
    ys = poly[1::2]
    upper = ys[:480]
    assert min(upper) == 46, "the spike runs to the top of the chart"
    assert sum(1 for y in upper if y == 46) == 1, "in its own bucket only"
    assert top == "60", "room for three times the average, no more: the line isn't flattened"


def test_the_axis_makes_room_for_a_modest_worst():
    _shapes, top = _band(45.0, at=(100,))
    assert top == "50"
    _shapes, top = _band(25.0)
    assert top == "25"


def test_the_band_breaks_with_the_line():
    shapes, _top = _band(25.0, buckets=[*range(100), *range(200, 300), 400])
    assert [kind for kind, _p in shapes] == ["polygon", "polygon", "rectangle"], \
        "two runs of buckets and one alone"


# --- refreshing (2026-12 review, B5) ------------------------------------------

def _pump(app, until, seconds=5.0):
    """Run the window's timers and what the query thread posted until
    ``until()`` holds; returns whether it did."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        while not app._ui_jobs.empty():
            app._ui_jobs.get()()
        app.root.update()
        if until():
            return True
        time.sleep(0.01)
    return False


def _slow_queries(monkeypatch, seconds):
    """Every load takes at least ``seconds``; returns when each began."""
    real = gui_history.investigate.path_end
    began = []

    def slow(*a, **k):
        began.append(time.monotonic())
        time.sleep(seconds)
        return real(*a, **k)
    monkeypatch.setattr(gui_history.investigate, "path_end", slow)
    return began


def test_a_load_longer_than_the_timer_is_shown_not_started_over(page, app, monkeypatch):
    """The timer started a load every 30 s whatever was running, and a
    newer load drops an older one's answer: a load over 30 s ("Last year"
    of a busy history) never appeared."""
    monkeypatch.setattr(gui_history, "LIVE_REFRESH_MS", 20)
    monkeypatch.setattr(page, "_hidden", lambda: False, raising=False)
    began = _slow_queries(monkeypatch, 0.4)
    page.data = None
    page.refresh()
    seen = []
    assert _pump(app, lambda: page.data is not None and not seen.append(len(began)))
    assert seen == [1], "one load, and it was shown"


def test_the_page_sleeps_in_the_tray_and_catches_up_when_shown(page, app, monkeypatch):
    monkeypatch.setattr(gui_history, "LIVE_REFRESH_MS", 20)
    hidden = [True]
    monkeypatch.setattr(page, "_hidden", lambda: hidden[0], raising=False)
    loads = []
    real = page._load
    monkeypatch.setattr(page, "_load", lambda *a: (loads.append(a), real(*a)))
    page.data = None
    page.refresh()
    assert _pump(app, lambda: page.data is not None)
    _pump(app, lambda: False, seconds=0.3)
    assert len(loads) == 1, "nothing is loaded for a window in the tray"
    hidden[0] = False
    monkeypatch.setattr(app.root, "state", lambda *a: "normal")
    app._refresh_once()                 # the window's own tick, every 700 ms
    assert len(loads) == 2, "shown again, it catches up at once"


def test_a_refresh_keeps_the_selection_and_closed_hops(page, app):
    """Every 30 s the tables were rebuilt: the row being read lost its
    selection and a closed hop opened again."""
    tree = page.hops_tree

    def hop(n):
        return next(i for i in tree.get_children() if tree.item(i, "text") == f"Hop {n}")
    assert tree.item(hop(1), "open"), "two routers at hop 1: open to start with"
    tree.item(hop(1), open=False)
    tree.selection_set(hop(2))
    app.root.update()
    assert page.hop is None, "the last hop: still the line it was"
    now = time.time()
    rec = history.Recorder(clock=lambda: now).start()
    run = rec.begin_run("svc.example.com", "icmp", None, {})
    rec.set_target_ip(run, DEST)
    for i in range(30):
        rec.probe(run, now - 120 + i, i, 2, DEST, 400.0, 0)
    rec.end_run(run)
    rec.close()
    before = tree.item(hop(2), "values")
    page.data = None
    page.refresh()
    _drain(app)
    assert tree.item(hop(2), "values") != before, "the numbers are new"
    assert tree.selection() == (hop(2),)
    assert not tree.item(hop(1), "open")


def test_a_load_says_so_and_a_superseded_one_is_stopped(page, app, monkeypatch):
    monkeypatch.setattr(gui_history, "BUSY_AFTER_MS", 0)
    stopped = []
    monkeypatch.setattr(history.Reader, "interrupt", lambda self: stopped.append(self))
    began = _slow_queries(monkeypatch, 0.5)
    page.data = None
    page.refresh()
    assert _pump(app, lambda: page.busy.cget("text") == "Loading…" and began)
    first = page._reader
    page.range_var.set("Last 6 hours")              # asked for something else meanwhile
    assert stopped == [first]
    assert _pump(app, lambda: page.data is not None)
    assert page.data["until"] - page.data["since"] == 6 * 3600
    assert page.busy.cget("text") == ""
