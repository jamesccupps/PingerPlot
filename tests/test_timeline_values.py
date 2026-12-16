"""The Timeline's newest-value labels don't sit on the line (the 2026-12-16
review).

Each strip had its newest value in its top right corner. Every strip shares
one latency scale, so the slowest hops' lines run along the top of their
strips, through the label: on the hops being read, it couldn't be.
"""
import tkinter as tk
from collections import defaultdict

import pytest

from pingerplot.gui_charts import Ink, draw_timeline, fmt_ms
from pingerplot.model import Hop, HopView, Sample

INK = Ink(col=defaultdict(lambda: "#808080"), font=lambda *a: ("TkDefaultFont", 9), s=int)
T0 = 1_800_000_000.0


@pytest.fixture
def canvas(tk_root):
    """A canvas that reports a size without being shown."""
    c = tk.Canvas(tk_root, width=900, height=300)
    c.winfo_width, c.winfo_height = (lambda: 900), (lambda: 300)
    yield c
    c.destroy()


def _path(*latencies):
    """A hop per latency, each steady at it: the slowest runs along the top
    of its strip."""
    hops = []
    for ttl, ms in enumerate(latencies, 1):
        h = Hop(ttl)
        h.address = f"198.51.100.{ttl}"
        h.samples.extend(Sample(T0 + i * 2.5, ms) for i in range(40))
        hops.append(h)
    return [HopView.of(h) for h in hops], {h.ttl: list(h.samples) for h in hops}


def _overlap(a, b):
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def test_no_value_label_touches_a_strip(canvas):
    views, data = _path(4.0, 61.0, 63.0, 12.0)
    draw_timeline(canvas, INK, views, data, now=T0)
    values = {fmt_ms(v.current) for v in views}
    labels = [canvas.bbox(i) for i in canvas.find_all()
              if canvas.type(i) == "text" and canvas.itemcget(i, "text") in values]
    strips = [canvas.bbox(i) for i in canvas.find_all() if canvas.type(i) == "rectangle"]
    drawn = [canvas.bbox(i) for i in canvas.find_all() if canvas.type(i) in ("line", "polygon")
             and canvas.bbox(i)[2] - canvas.bbox(i)[0] < 880]          # not the full-width separators
    assert len(labels) == len(strips) == 4
    for label in labels:
        assert not any(_overlap(label, s) for s in strips), "a value is inside a strip again"
        assert not any(_overlap(label, d) for d in drawn), "a value is on a hop's line"
        assert label[2] <= 900, "and it's on the canvas"


def test_each_value_is_level_with_its_strip(canvas):
    views, data = _path(4.0, 61.0)
    draw_timeline(canvas, INK, views, data, now=T0)
    strips = sorted(canvas.bbox(i) for i in canvas.find_all() if canvas.type(i) == "rectangle")
    for v, strip in zip(views, sorted(strips, key=lambda b: b[1])):
        (label,) = [canvas.bbox(i) for i in canvas.find_all() if canvas.type(i) == "text"
                    and canvas.itemcget(i, "text") == fmt_ms(v.current)]
        assert strip[1] <= (label[1] + label[3]) / 2 <= strip[3]
        assert label[0] >= strip[2], "to the right of it"
