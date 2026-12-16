"""The HTML report on a History range: one file, nothing fetched, everything
from the network or a person escaped, and what the History page shows."""
import os
import re

import pytest

from pingerplot import gui_history, history, investigate, locating, report_html, settings
from pingerplot.history import Reader, Recorder
from pingerplot.model import quantile

T0 = 1_700_000_040.0           # a minute boundary
R1, R2, DEST = "198.51.100.1", "198.51.100.2", "203.0.113.9"
TARGET = "svc.example.com"
HOSTILE_NAME = '<img src=x onerror="alert(1)">.example.net'
HOSTILE_EVENT = '</td><script>alert("x")</script> & more'


class Clock:
    def __init__(self, t=T0):
        self.t = t

    def __call__(self):
        return self.t


@pytest.fixture
def folder(tmp_path):
    """Twenty minutes: route 1, then route 2 (slower, every eighth probe
    lost at the destination), a router whose name is markup, an event whose
    text is, then two hours of nothing."""
    clock = Clock()
    rec = Recorder(tmp_path, clock=clock).start()
    run = rec.begin_run(TARGET, "icmp", None, {})
    rec.set_target_ip(run, DEST)
    rec.route(run, T0, [[R1], [DEST]])
    rec.name(R2, HOSTILE_NAME)
    for i in range(0, 1200, 2):
        clock.t = T0 + i
        second = i >= 600
        if i == 600:
            rec.route(run, clock.t, [[R2], [DEST]])
            rec.event(run, clock.t, "route", f"Route changed at hop 1: {R1} -> {R2}")
            rec.event(run, clock.t + 1, "alert", HOSTILE_EVENT)
        rec.probe(run, clock.t, i, 1, R2 if second else R1, 2.0, 0)
        lost = second and i % 16 == 0
        rtt = None if lost else (40.0 if second else 10.0)
        rec.probe(run, clock.t, i, 2, None if lost else DEST, rtt, 11010 if lost else 0)
    clock.t = T0 + 1200
    rec.end_run(run)
    rec.close()
    return tmp_path


def _data(folder, since, until):
    """What HistoryPage._load gathers for the range."""
    reader = Reader(folder)
    try:
        data = {"target": TARGET, "since": since, "until": until, "error": "",
                "end": investigate.path_end(reader, TARGET, since, until),
                "series": investigate.series(reader, TARGET, since, until),
                "hops": investigate.hops(reader, TARGET, since, until, trim=True),
                "routes": investigate.routes(reader, TARGET, since, until, now=until),
                "route_index": {r["id"]: i for i, r in enumerate(reader.routes(TARGET))},
                "events": [dict(e) for e in reader.events(since, until, target=TARGET)],
                "monitored": investigate.monitored(reader, TARGET, since, until, now=until)}
        data["anchors"] = []
        return data
    finally:
        reader.close()


def _report(folder, p95=None):
    since, until = T0 - 600, T0 + 3 * 3600
    data = _data(folder, since, until)
    where = locating.Locator(None)
    rows = gui_history.hop_rows(data["hops"], where, geo=_NoGeo())
    verdict = investigate.where_trouble(data["hops"], where, data["end"].destination)
    return data, report_html.render(data, rows, verdict, p95, None, now=T0 + 4 * 3600)


class _NoGeo:
    def get(self, _addr):
        return None


def test_the_report_is_one_file_and_fetches_nothing(folder):
    _data_, page = _report(folder)
    assert page.startswith("<!DOCTYPE html>") and page.count("<style>") == 1 and page.count("<svg") == 1
    # No reference to anything outside it, of any kind: tags and attributes as
    # a browser reads them (the hostile text, escaped, is text), and the style.
    from html.parser import HTMLParser

    class Tags(HTMLParser):
        found: list = []

        def handle_starttag(self, tag, attrs):
            self.found.append((tag, {k for k, _v in attrs}))
    parser = Tags()
    parser.feed(page)
    tags = {tag for tag, _a in parser.found}
    attrs = set().union(*(a for _t, a in parser.found))
    assert not tags & {"script", "link", "iframe", "object", "embed", "img", "image", "use", "a"}
    assert not attrs & {"src", "href", "xlink:href", "srcset", "action"}
    style = page.split("<style>")[1].split("</style>")[0]
    assert "url(" not in style and "@import" not in style
    assert "@media print" in page and "color-scheme: light" in page


def test_everything_from_the_network_or_a_person_is_escaped(folder):
    _data_, page = _report(folder)
    assert "<script" not in page and "<img" not in page
    assert "&lt;/td&gt;&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt; &amp; more" in page
    assert "&lt;img src=x onerror=&quot;alert(1)&quot;&gt;.example.net" in page
    # The table's own markup is whole: every row the report made, closed.
    assert page.count("<tr") == page.count("</tr>")


def test_the_report_says_what_the_page_shows(folder):
    data, page = _report(folder, p95=40.0)
    end = data["end"].point
    assert f"<h1>{TARGET}</h1>" in page
    assert f"<th>Probes sent</th><td>{end.sent:,}</td>" in page
    assert f"<th>Lost</th><td>{end.sent - end.recv:,} ({end.loss_pct:.1f}%)</td>" in page
    assert "<th>95th percentile</th><td>40 ms</td>" in page
    assert "Where the trouble was: Loss reaching the destination starts at 203.0.113.9 (hop 2," in page
    headers = re.findall(r"<th[^>]*>([^<]*)</th>", page.split("<h2>Hops</h2>")[1].split("</thead>")[0])
    assert headers == ["Hop"] + [title for _k, title, *_r in gui_history.HOP_COLUMNS]
    assert "Hop 1</td>" in page and "2 routers" in page, "the load-balanced hop and its routers"
    routes = page.split("<h2>Routes</h2>")[1].split("<h2>")[0]
    assert routes.count('class="swatch"') == 2 and " to " in routes
    events = page.split("<h2>Events</h2>")[1]
    assert "Route changed at hop 1" in events and events.count("<tr>") == 3
    assert "of the range. Not monitoring (2 times): " in page, "before the run, and after it"
    assert "<th>Monitored</th><td>10.5% of the range." in page, "20 minutes of 3 h 10 min"
    chart = page.split("<svg")[1].split("</svg>")[0]
    assert "<polygon" in chart and "<polyline" in chart and "Not monitoring" in chart


def test_a_long_buckets_length_reads_as_words():
    assert [report_html._each(m) for m in (1, 3, 60, 120, 900)] == [
        "minute", "3 minutes", "hour", "2 hours", "15 hours"]


def test_without_the_probes_the_percentile_says_why(folder):
    _data_, page = _report(folder, p95=None)
    assert "<th>95th percentile</th><td>— (worked out from every probe" in page


def test_a_report_is_saved_whole_or_not_at_all(tmp_path, monkeypatch):
    path = tmp_path / "report.html"
    report_html.save(str(path), "<!DOCTYPE html><p>one</p>\n")
    assert path.read_text(encoding="utf-8") == "<!DOCTYPE html><p>one</p>\n"
    assert not (tmp_path / "report.html.part").exists()

    def fails(*_a, **_k):
        raise OSError("the disk is full")
    monkeypatch.setattr(report_html.os, "replace", fails)
    with pytest.raises(OSError):
        report_html.save(str(path), "two")
    assert path.read_text(encoding="utf-8").endswith("one</p>\n")
    assert not (tmp_path / "report.html.part").exists()


def test_a_report_is_never_written_through_a_planted_link(tmp_path, monkeypatch):
    """Run as administrator, PingerPlot wrote wherever a link planted where
    it writes pointed (settings.open_temp)."""
    monkeypatch.setattr(settings, "_links_reported", set(), raising=False)
    victim = tmp_path / "victim.txt"
    victim.write_text("not PingerPlot's to overwrite\n", encoding="utf-8")
    part = tmp_path / "report.html.part"
    try:
        os.symlink(victim, part)
    except (OSError, NotImplementedError) as exc:       # Windows without Developer Mode
        pytest.skip(f"can't make a file symlink here: {exc}")
    with pytest.raises(settings.LinkRefused):
        report_html.save(str(tmp_path / "report.html"), "<p>report</p>")
    assert victim.read_text(encoding="utf-8") == "not PingerPlot's to overwrite\n"
    assert not (tmp_path / "report.html").exists() and os.path.islink(part)


# --- the destination's 95th percentile --------------------------------------------

def test_the_95th_percentile_is_the_destinations_from_every_probe(folder):
    reader = Reader(folder)
    try:
        got = investigate.destination_p95(reader, TARGET, T0 - 600, T0 + 3 * 3600)
        replies = sorted([10.0] * 300 + [40.0] * (300 - 300 // 8))
        assert got == pytest.approx(quantile(replies, 0.95))
        assert investigate.destination_p95(reader, TARGET, T0 - 600, T0 + 7 * 3600) is None, \
            "longer than six hours: every target's probes would be read"
    finally:
        reader.close()


def test_no_percentile_from_probes_that_dont_reach_back_over_the_range(folder):
    """The probes of the first five minutes deleted (kept 7 days; the size
    limit deletes them first): from the rest, it would pass for the range's."""
    import sqlite3
    db = sqlite3.connect(folder / history.DB_NAME, isolation_level=None)
    db.execute("DELETE FROM probes WHERE t < ?", (T0 + 300,))
    db.close()
    reader = Reader(folder)
    try:
        assert investigate.destination_p95(reader, TARGET, T0 - 600, T0 + 3600) is None
        assert investigate.destination_p95(reader, TARGET, T0 + 600, T0 + 3600) is not None, \
            "a range the probes cover"
    finally:
        reader.close()
