"""The live views say what time they cover (the 2026-12-16 review, D9).

"Sent" stops at 600 and loss then covers only the last 600 probes, about 25
minutes, with nothing saying so. The graph's axis read "<- 1500s . now ->"
whether or not its right end was now. Events showed a time and no date,
though the list can span days.
"""
import time
import tkinter as tk
from collections import defaultdict

import pytest

from pingerplot.gui_charts import Ink, clock, draw_graph, draw_timeline, fmt_span
from pingerplot.model import DEFAULT_HISTORY, Event, Hop, HopView, Sample
from test_background import FakeMonitor, _add

NOON = time.mktime((2026, 12, 15, 12, 0, 0, 0, 0, -1))         # a Tuesday
DAY = 86400.0
INK = Ink(col=defaultdict(lambda: "#808080"), font=lambda *a: ("TkDefaultFont", 9), s=int)


# --- times and lengths of time ---------------------------------------------------

def test_a_time_today_is_just_the_time():
    assert clock(NOON - 3600, now=NOON) == "11:00:00"
    assert clock(NOON - 3600, span=1500, now=NOON) == "11:00", "no seconds across 25 minutes"


def test_a_time_on_another_day_says_which():
    assert clock(NOON - DAY, now=NOON) == "Mon 14 Dec 12:00:00"
    assert clock(NOON - DAY, span=1500, now=NOON) == "Mon 14 Dec 12:00"
    assert clock(NOON - 13 * 3600, now=NOON) == "Mon 14 Dec 23:00:00", "yesterday evening, 13 hours ago"


@pytest.mark.parametrize("seconds,text", [
    (5, "5 s"), (119, "119 s"), (120, "2 min"), (1497.5, "25 min"), (7199, "120 min"),
    (7200, "2 h 00 min"), (11100, "3 h 05 min"), (2 * DAY + 4 * 3600 + 60, "2 d 4 h"),
])
def test_a_length_of_time_reads_in_its_own_unit(seconds, text):
    assert fmt_span(seconds) == text


# --- the graph's axis and the timeline's caption --------------------------------------

@pytest.fixture
def canvas(tk_root):
    """A canvas that reports a size without being shown."""
    c = tk.Canvas(tk_root, width=700, height=300)
    c.winfo_width, c.winfo_height = (lambda: 700), (lambda: 300)
    yield c
    c.destroy()


def _texts(c):
    return [c.itemcget(i, "text") for i in c.find_all() if c.type(i) == "text"]


def _samples(start, count, every=2.5):
    return [Sample(start + i * every, 20.0) for i in range(count)]


def _full_until(end):
    """A full window, a probe every 2.5 s, the newest at ``end``: 24 minutes
    57.5 seconds of them."""
    return _samples(end - 2.5 * (DEFAULT_HISTORY - 1), DEFAULT_HISTORY)


def test_the_graph_axis_gives_clock_times_and_the_length(canvas):
    draw_graph(canvas, INK, 9, _full_until(NOON), now=NOON + 60)
    texts = _texts(canvas)
    assert "11:35" in texts and "12:00" in texts and "25 min" in texts
    assert not [t for t in texts if "now" in t or "1500" in t or "1498" in t]


def test_a_stopped_targets_graph_from_yesterday_says_so(canvas):
    draw_graph(canvas, INK, 9, _full_until(NOON), now=NOON + DAY)
    texts = _texts(canvas)
    assert "Tue 15 Dec 11:35" in texts and "Tue 15 Dec 12:00" in texts


def test_a_short_graph_shows_seconds(canvas):
    draw_graph(canvas, INK, 9, _samples(NOON - 10, 5), now=NOON)
    texts = _texts(canvas)
    assert "11:59:50" in texts and "12:00:00" in texts and "10 s" in texts


def test_one_sample_is_one_time(canvas):
    draw_graph(canvas, INK, 9, _samples(NOON, 1), now=NOON)
    texts = _texts(canvas)
    assert texts.count("12:00:00") == 1 and "0 s" not in texts


def test_a_narrow_graph_keeps_the_end_time_and_nothing_overlaps(canvas):
    canvas.winfo_width = lambda: 170
    draw_graph(canvas, INK, 9, _full_until(NOON), now=NOON + DAY)
    texts = _texts(canvas)
    assert "Tue 15 Dec 12:00" in texts and "Tue 15 Dec 11:35" not in texts and "25 min" not in texts


def _views(samples):
    hops = []
    for ttl in (1, 2):
        h = Hop(ttl)
        h.address = f"198.51.100.{ttl}"
        h.samples.extend(samples)
        hops.append(h)
    return [HopView.of(h) for h in hops], {h.ttl: list(h.samples) for h in hops}


def test_the_timeline_caption_says_what_time_it_covers(canvas):
    views, data = _views(_full_until(NOON))
    caption = draw_timeline(canvas, INK, views, data, now=NOON + 60)
    assert "11:35 to 12:00 (25 min)" in caption and "2 hops" in caption
    assert "last 1" not in caption


def test_the_timeline_with_no_samples_yet_names_no_time(canvas):
    views, data = _views([])
    assert draw_timeline(canvas, INK, views, data, now=NOON) == \
        "All hops on one scale, 0 to 55 ms  ·  2 hops"


# --- the stats line ----------------------------------------------------------------------

class Kept(FakeMonitor):
    """A monitor whose destination holds ``count`` probes, 2.5 s apart."""

    def __init__(self, count):
        super().__init__()
        self.count = count

    def samples_for(self, ttl):
        return _full_until(NOON)[-self.count:]


def _dest(sent):
    return [HopView(ttl=9, address="192.0.2.1", hostname="", last_status=0, sent=sent, received=sent,
                    loss_pct=0.0, current=20.0, avg=20.0, best=20.0, worst=20.0, jitter=0.0)]


def test_a_full_window_says_how_far_back_it_goes(app):
    _add(app, "192.0.2.1", Kept(DEFAULT_HISTORY))
    app._active = "192.0.2.1"
    app._update_covers(_dest(DEFAULT_HISTORY))
    assert app.detail_covers.cget("text") == "(the last 25 min)"
    assert app.detail_covers.winfo_manager() == "pack", "it sits after the probe count"


def test_until_the_window_is_full_the_count_says_it_all(app):
    _add(app, "192.0.2.1", Kept(DEFAULT_HISTORY - 1))
    app._active = "192.0.2.1"
    app._update_covers(_dest(DEFAULT_HISTORY - 1))
    assert app.detail_covers.cget("text") == ""
    app._update_covers(_dest(DEFAULT_HISTORY))
    assert app.detail_covers.cget("text") != ""
    app._active = None
    app._update_covers([])
    assert app.detail_covers.cget("text") == "", "and it goes with the target"


# --- events ----------------------------------------------------------------------------------

def _events(app, *times):
    mon = _add(app, "192.0.2.1", FakeMonitor())
    app._activate("192.0.2.1")
    mon._events = [Event(i, t, "route", f"Hop 3: change {i}") for i, t in enumerate(times)]
    app._update_events()
    tree = app.events_tree
    return mon, [tree.set(iid, "time") for iid in tree.get_children()]


def test_todays_events_show_a_time_and_older_ones_their_day(app):
    now = time.time()
    _mon, shown = _events(app, now - 3 * DAY, now)
    assert shown[1] == time.strftime("%H:%M:%S", time.localtime(now))
    assert shown[0] == time.strftime("%a %d %b %H:%M:%S", time.localtime(now - 3 * DAY))
    assert int(app.events_tree.column("time", "width")) == app.s(150), "and the column makes room"


def test_a_list_of_todays_events_keeps_the_narrow_column(app):
    _events(app, time.time())
    assert int(app.events_tree.column("time", "width")) == app.s(90)


def test_at_midnight_the_rows_already_there_get_their_day(app, monkeypatch):
    now = time.time()
    mon, shown = _events(app, now)
    assert " " not in shown[0]
    real = time.localtime
    monkeypatch.setattr(time, "localtime", lambda t=None: real(now + DAY if t is None else t))
    mon._events.append(Event(1, now + DAY, "route", "Hop 3: change 1"))
    app._update_events()
    tree = app.events_tree
    first, second = (tree.set(iid, "time") for iid in tree.get_children())
    assert first == time.strftime("%a %d %b %H:%M:%S", real(now)), "yesterday's row says so now"
    assert second == time.strftime("%H:%M:%S", real(now + DAY))


def test_the_column_narrows_again_for_the_next_target(app):
    _events(app, time.time() - 3 * DAY)
    assert int(app.events_tree.column("time", "width")) == app.s(150)
    _add(app, "192.0.2.2", FakeMonitor())
    app._activate("192.0.2.2")
    assert int(app.events_tree.column("time", "width")) == app.s(90)
