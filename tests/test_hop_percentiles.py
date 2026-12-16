"""Median and 95th percentile per hop. There were no percentiles anywhere: an
average hides the shape, and a path at 20 ms with one probe in ten at 400 ms
averages 58 ms, which it never is."""
import csv
import io
import json
import statistics

import pytest

from gui_harness import write_session
from pingerplot import headless, model
from pingerplot.model import Hop, HopView
from pingerplot.monitor import Monitor

DEST = "203.0.113.9"


def _hop(rtts, address=DEST):
    h = Hop(1)
    for rtt in rtts:
        h.record(rtt, address if rtt is not None else None, 0 if rtt is not None else 11010)
    return h


def test_median_and_95th_over_the_window_ignoring_lost_probes():
    h = _hop([20.0] * 18 + [None, None] + [100.0, 200.0])
    p50, p95 = h.percentiles()
    assert p50 == 20.0
    assert p95 == pytest.approx(105.0)       # rank 19.95 of 20: between 100 and 200
    view = HopView.of(h)
    assert (view.p50, view.p95) == (p50, p95)
    assert view.avg == pytest.approx(33.0), "the average says something else entirely"


def test_no_replies_no_percentiles_and_one_reply_is_both():
    assert _hop([None, None]).percentiles() == (None, None)
    assert _hop([7.5]).percentiles() == (7.5, 7.5)


@pytest.mark.parametrize("n", [2, 3, 20, 599])
def test_the_quantiles_are_the_usual_ones(n):
    xs = sorted(float((i * 37) % 101) for i in range(n))
    assert model.quantile(xs, 0.5) == pytest.approx(statistics.median(xs))
    assert model.quantile(xs, 0.95) == pytest.approx(statistics.quantiles(xs, n=100, method="inclusive")[94])


def _monitor():
    m = Monitor()
    m.target_input = m.target_ip = DEST
    m.reached_target = True
    for ttl, rtts in ((1, [2.0] * 10), (2, [20.0] * 9 + [400.0])):
        h = _hop(rtts, "198.51.100.1" if ttl == 1 else DEST)
        h.ttl = ttl
        m._hops.append(h)
    m.route_len = 2
    return m


def test_the_headless_report_shows_them_after_the_average():
    m = _monitor()
    rows = headless.report_rows(m)
    assert rows[1]["p50"] == 20.0 and rows[1]["p95"] == pytest.approx(229.0)
    lines = headless.format_report("t", m)
    header = next(line for line in lines if "Hostname" in line)
    assert header.split()[:11] == ["Hop", "Address", "Loss", "Sent", "Last", "Avg", "Med", "95th",
                                   "Best", "Wrst", "Jitr"]
    dest = next(line for line in lines if DEST in line and line.lstrip().startswith("*"))
    assert "  20.0  229.0 " in dest
    m.shutdown()


def test_the_report_csv_adds_them_at_the_end(tmp_path):
    m = _monitor()
    out = tmp_path / "report.csv"
    headless.write_report_csv(str(out), [headless.Target("t", m, {})])
    rows = list(csv.reader(io.StringIO(out.read_text(encoding="utf-8"))))
    assert rows[0][-3:] == ["mos", "median_ms", "p95_ms"]
    assert rows[2][-2:] == ["20.0", "229.0"]
    m.shutdown()


# --- the window ---------------------------------------------------------------------

def _loaded(app, load_session, tmp_path):
    src = tmp_path / "s.json"
    write_session(src)
    data = json.loads(src.read_text(encoding="utf-8"))
    data["hops"][1]["samples"] = [[i, 20.0] for i in range(9)] + [[9, 400.0]]
    src.write_text(json.dumps(data), encoding="utf-8")
    load_session(src)


def test_the_hop_table_shows_them_after_avg(app, load_session, tmp_path):
    from pingerplot import gui
    keys = [c[0] for c in gui.COLUMNS]
    assert keys[keys.index("avg") + 1:keys.index("avg") + 3] == ["p50", "p95"]
    assert [c[1] for c in gui.COLUMNS if c[0] in ("p50", "p95")] == ["Median", "95th"]
    _loaded(app, load_session, tmp_path)
    views, *_ = app.monitor.snapshot()
    app._update_table(views)
    row = dict(zip(keys, app.tree.item("2", "values")))
    assert (str(row["avg"]), str(row["p50"]), str(row["p95"])) == ("58", "20", "229")


def test_the_export_adds_them_at_the_end(app, load_session, tmp_path, monkeypatch):
    from pingerplot import gui
    _loaded(app, load_session, tmp_path)
    out = tmp_path / "out.csv"
    monkeypatch.setattr(gui.filedialog, "asksaveasfilename", lambda **kw: str(out))
    app._export()
    rows = [r for r in csv.reader(io.StringIO(out.read_text(encoding="utf-8"))) if r and not r[0].startswith("#")]
    assert rows[0][-2:] == ["median_ms", "p95_ms"]
    assert rows[2][-2:] == ["20.0", "229.0"]


def test_every_column_fits_a_1280_pixel_window(app):
    """The table fits its columns to its width: the text columns shrink to
    their minimums before any number is pushed out of view. Two more number
    columns must leave that possible at the default window size."""
    from pingerplot import gui
    root = app.root
    root.geometry(f"{app.s(1280)}x{app.s(780)}")
    root.update_idletasks()
    root.update()
    if root.winfo_width() < app.s(1280):
        # CI's virtual screens are smaller (Xvfb's default is 640x480), and a
        # window can't be made wider than its screen.
        pytest.skip(f"the screen is {root.winfo_screenwidth()} px wide, less than the window")
    width = app.tree.winfo_width()
    assert width > 1, "the table was never laid out"
    widths = {c: int(app.tree.column(c, "width")) for c in app.tree["columns"]}
    assert sum(widths.values()) <= width, (width, widths)
    for key, minimum in gui.TEXT_MIN.items():
        assert widths[key] >= app.s(minimum)
