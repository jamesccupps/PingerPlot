"""One target over one time range, as a single HTML file: what the History
page shows (the summary, where the trouble was, the chart, the routes, the
hops and the events), for a ticket to an ISP or to keep. A screenshot and a
CSV were all there was.

Self-contained: the styles are in the file, the chart is inline SVG (the
History page's own draw_chart, drawn on a stand-in canvas that writes SVG),
and nothing is fetched from anywhere, so it reads the same offline, in a
mail client's preview, or printed (a light page; rows and the chart kept
whole across page breaks). Everything that comes from the network or from
a person (the target, router names and hostnames, places, event text) is
escaped: a PTR record or an event can say anything, markup included.
"""
from __future__ import annotations

import datetime
import html
import os
import re
import time
from pathlib import Path
from typing import List, Optional

from . import __version__, gui_history, investigate, settings, theme
from .gui_charts import Ink, fmt_ms, fmt_span

CHART_W, CHART_H = 1000, 260       # the chart's own units; it scales to the page
MAX_EVENTS = gui_history.MAX_EVENT_ROWS
MAX_SPANS = 12                     # a route's times on it listed, at most
MAX_GAPS = 12                      # stretches nobody was monitoring listed, at most
BASE_PX = 12                       # the chart's text size, at the canvas' size 0

STYLE = """
:root { color-scheme: light; }
body { font: 14px/1.45 "Segoe UI", system-ui, -apple-system, "Helvetica Neue", Arial, sans-serif;
       color: #1b1b1b; background: #ffffff; margin: 24px auto; max-width: 1100px; padding: 0 16px; }
h1 { font-size: 22px; margin: 0 0 4px; }
h2 { font-size: 16px; margin: 28px 0 8px; padding-bottom: 4px; border-bottom: 1px solid #e5e5e5; }
p { margin: 6px 0; }
.muted { color: #5c5c5c; }
.verdict { font-weight: 600; }
table { border-collapse: collapse; width: 100%; font-size: 13px; }
th, td { text-align: left; padding: 4px 8px; border-bottom: 1px solid #e5e5e5; vertical-align: top; }
th { background: #f7f7f7; font-weight: 600; }
.n { text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }
table.facts { width: auto; }
table.facts th { background: none; font-weight: normal; color: #5c5c5c; padding-right: 24px;
                 white-space: nowrap; }
tr.router td { color: #5c5c5c; }
tr.router td:first-child { padding-left: 20px; }
.path { overflow-wrap: anywhere; }
.swatch { display: inline-block; width: 10px; height: 10px; margin-right: 6px; border-radius: 2px; }
.chart { border: 1px solid #e3e3e3; border-radius: 6px; padding: 6px; }
.chart svg { display: block; width: 100%; height: auto; }
.swatch, .chart svg { -webkit-print-color-adjust: exact; print-color-adjust: exact; }
@media print {
  body { margin: 0; max-width: none; font-size: 11px; }
  table { font-size: 10px; }
  h2 { break-after: avoid; }
  tr, .chart { break-inside: avoid; }
  thead { display: table-header-group; }
}
"""


def _e(value) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def _points(values: List[float]) -> str:
    return " ".join(f"{x:.1f},{y:.1f}" for x, y in zip(values[0::2], values[1::2]))


class SvgCanvas:
    """The few tkinter.Canvas calls draw_chart makes, kept as SVG."""

    def __init__(self, width: int, height: int) -> None:
        self.w, self.h = width, height
        self.items: List[str] = []

    def winfo_width(self) -> int:
        return self.w

    def winfo_height(self) -> int:
        return self.h

    def delete(self, *_tags) -> None:
        self.items.clear()

    @staticmethod
    def _flat(coords) -> List[float]:
        if len(coords) == 1 and isinstance(coords[0], (list, tuple)):
            coords = coords[0]
        return [float(v) for v in coords]

    @staticmethod
    def _paint(fill: str, outline: str = "") -> str:
        out = f'fill="{_e(fill)}"' if fill else 'fill="none"'
        return out + (f' stroke="{_e(outline)}"' if outline else "")

    def create_rectangle(self, x0, y0, x1, y1, fill="", outline="", **_kw) -> None:
        self.items.append(f'<rect x="{min(x0, x1):.1f}" y="{min(y0, y1):.1f}" '
                          f'width="{abs(x1 - x0):.1f}" height="{abs(y1 - y0):.1f}" '
                          f'{self._paint(fill, outline)}/>')

    def create_polygon(self, *coords, fill="", outline="", **_kw) -> None:
        self.items.append(f'<polygon points="{_points(self._flat(coords))}" '
                          f'{self._paint(fill, outline)}/>')

    def create_line(self, *coords, fill="#000000", width=1, dash=None, **_kw) -> None:
        dashes = f' stroke-dasharray="{" ".join(str(d) for d in dash)}"' if dash else ""
        self.items.append(f'<polyline points="{_points(self._flat(coords))}" fill="none" '
                          f'stroke="{_e(fill)}" stroke-width="{width}" stroke-linejoin="round"'
                          f'{dashes}/>')

    def create_oval(self, x0, y0, x1, y1, fill="", outline="", **_kw) -> None:
        self.items.append(f'<ellipse cx="{(x0 + x1) / 2:.1f}" cy="{(y0 + y1) / 2:.1f}" '
                          f'rx="{abs(x1 - x0) / 2:.1f}" ry="{abs(y1 - y0) / 2:.1f}" '
                          f'{self._paint(fill, outline)}/>')

    def create_text(self, x, y, text="", anchor="center", fill="#000000", font=None, **_kw) -> None:
        side = {"w": "start", "e": "end"}.get(anchor[-1:], "middle") if anchor != "center" else "middle"
        size = font[1] if isinstance(font, tuple) and len(font) > 1 else BASE_PX
        weight = ' font-weight="600"' if isinstance(font, tuple) and "bold" in font[2:] else ""
        self.items.append(f'<text x="{x:.1f}" y="{y:.1f}" text-anchor="{side}" '
                          f'dominant-baseline="central" font-size="{size}" fill="{_e(fill)}"'
                          f'{weight}>{_e(text)}</text>')

    def svg(self, label: str) -> str:
        return (f'<svg viewBox="0 0 {self.w} {self.h}" role="img" aria-label="{_e(label)}" '
                f'font-family="Segoe UI, system-ui, sans-serif">' + "".join(self.items) + "</svg>")


def _ink() -> Ink:
    """The chart's colours, light whatever the window's theme: it's for paper too."""
    colours = theme.legacy_colours(theme.build_palette(False, theme.LIGHT["default_accent"]))

    def font(delta: int = 0, weight: str = "normal") -> tuple:
        return ("sans", BASE_PX + delta, "bold" if weight in ("bold", "semibold") else "normal")
    return Ink(colours, font, lambda v: int(round(v)))


def chart_svg(data: dict, hop: Optional[int]) -> str:
    """The History chart of ``data`` as SVG."""
    canvas = SvgCanvas(CHART_W, CHART_H)
    gui_history.draw_chart(canvas, _ink(), data, False, hop)
    what = "the hop" if hop is not None else "the far end of the path"
    return canvas.svg(f"Latency and loss at {what}, {_when(data['since'])} to {_when(data['until'])}")


def _each(minutes: int) -> str:
    """A bucket's length, after "each": "minute", "3 minutes", "15 hours"."""
    if minutes % 60 == 0 and minutes >= 60:
        n, unit = minutes // 60, "hour"
    else:
        n, unit = minutes, "minute"
    return unit if n == 1 else f"{n} {unit}s"


def _when(t: float) -> str:
    return time.strftime("%a %d %b %Y %H:%M", time.localtime(t))


def _zone(t: float) -> str:
    return datetime.datetime.fromtimestamp(t).astimezone().strftime("UTC%z")


def _row(cells, header: bool = False, cls: str = "") -> str:
    """A table row of ``cells``, each HTML already escaped, or (html,
    numeric) for a right-aligned number."""
    tag = "th" if header else "td"
    out = []
    for cell in cells:
        text, numeric = cell if isinstance(cell, tuple) else (cell, False)
        out.append(f'<{tag} class="n">{text}</{tag}>' if numeric else f"<{tag}>{text}</{tag}>")
    return (f'<tr class="{cls}">' if cls else "<tr>") + "".join(out) + "</tr>"


def _summary(data: dict, verdict: str, p95: Optional[float]) -> str:
    end = data.get("end")
    p = end.point if end is not None else None
    rows = []
    if p is not None and p.sent:
        where = ("The destination" if end.destination else
                 f"The last hop that answers ({gui_history._hop_numbers(end.ttls)}): the "
                 f"destination never answered in this range")
        lost = p.sent - p.recv
        rows += [("Measured at", _e(where)), ("Probes sent", f"{p.sent:,}"),
                 ("Lost", f"{lost:,} ({p.loss_pct:.1f}%)"),
                 ("Average", f"{fmt_ms(p.avg)} ms" if p.avg is not None else "—"),
                 ("Best", f"{fmt_ms(p.rtt_min)} ms" if p.rtt_min is not None else "—"),
                 ("Worst", f"{fmt_ms(p.rtt_max)} ms" if p.rtt_max is not None else "—"),
                 ("95th percentile",
                  f"{fmt_ms(p95)} ms" if p95 is not None else
                  f"— (worked out from every probe: for the destination, over a range of up to "
                  f"{investigate.P95_MAX_S / 3600:.0f} hours the probes still cover)")]
    elif end is not None and end.silent:
        rows.append(("Measured at", "Nothing answered in this range"))
    else:
        rows.append(("Measured at", "Nothing recorded in this range"))
    span = max(1.0, data["until"] - data["since"])
    if data.get("monitored") is not None:
        covered = sum(b - a for a, b in data["monitored"])
        gaps = investigate.not_monitored(data["monitored"], data["since"], data["until"])
        if not gaps:
            text = "All of the range"
        else:
            # One decimal: ten minutes off a week in a year is 99.9%, not "100%".
            listed = "; ".join(f"{_when(a)} to {_when(b)}" for a, b in gaps[:MAX_GAPS])
            more = f"; and {len(gaps) - MAX_GAPS} more" if len(gaps) > MAX_GAPS else ""
            text = (f"{100.0 * covered / span:.1f}% of the range. Not monitoring "
                    f"({len(gaps)} time{'s' if len(gaps) > 1 else ''}): {listed}{more}")
        rows.append(("Monitored", _e(text)))
    reroutes = sum(1 for e in data["events"] if e["kind"] == "route")
    alerts = sum(1 for e in data["events"] if e["kind"] == "alert")
    rows += [("Routes", str(len(data["routes"]))), ("Reroutes and moves", str(reroutes)),
             ("Alerts", str(alerts))]
    out = '<table class="facts">' + "".join(f"<tr><th>{_e(k)}</th><td>{v}</td></tr>"
                                           for k, v in rows) + "</table>"
    if verdict:
        out += f'<p class="verdict">Where the trouble was: {_e(verdict)}</p>'
    return out


def _routes(data: dict) -> str:
    if not data["routes"]:
        return '<p class="muted">No route was recorded in this range.</p>'
    last = gui_history.at_last_hop(data.get("end"))
    end = "Last hop" if last else "Destination"
    head = _row(["Route", ("Time on it", True), ("Share", True), (f"{end} avg", True),
                 (f"{end} loss", True), "When", "Path (hop by hop)"], header=True)
    body = []
    for r in data["routes"]:
        colour = gui_history.route_colour(data["route_index"].get(r.id, -1), False)
        spans = "<br>".join(f"{_e(_when(a))} to {_e(_when(b))}" for a, b in r.spans[:MAX_SPANS])
        if len(r.spans) > MAX_SPANS:
            spans += f"<br>and {len(r.spans) - MAX_SPANS} more"
        body.append(_row([
            f'<span class="swatch" style="background:{_e(colour)}"></span>{r.id}',
            (_e(gui_history._duration(r.seconds)), True), (f"{r.share * 100:.0f}%", True),
            (f"{fmt_ms(r.dest_avg)} ms" if r.dest_avg is not None else "—", True),
            (f"{r.dest_loss_pct:.1f}%" if r.dest_loss_pct is not None else "—", True),
            spans, f'<span class="path">{_e(investigate.describe_route(r.hops))}</span>']))
    return f"<table><thead>{head}</thead><tbody>{''.join(body)}</tbody></table>"


def _address(text: str) -> str:
    """An address for a table cell, free to wrap between an IPv6 address's
    groups (<wbr> after each colon, or after "::" whole) and nowhere else.
    Whole, an IPv6 one (up to 39 characters) is the widest thing a row
    can't shorten, and a printed Hops table with names and networks in it
    ran past the page's edge. Copied, it is still one address: <wbr> adds
    no character."""
    return re.sub(r"(:+)", r"\1<wbr>", _e(text))


def _hops(rows: list) -> str:
    if not rows:
        return '<p class="muted">No hop answered in this range.</p>'
    cols = gui_history.HOP_COLUMNS
    head = _row(["Hop"] + [(_e(title), anchor == "e") for _k, title, _w, _s, anchor in cols],
                header=True)
    body = []
    for hop, router, values in rows:
        cells = ["" if router is not None else f"Hop {hop.ttl}"]
        cells += [(_address(v) if key == "router" else _e(v), anchor == "e")
                  for v, (key, _t, _w, _s, anchor) in zip(values, cols)]
        body.append(_row(cells, cls="router" if router is not None else ""))
    return f"<table><thead>{head}</thead><tbody>{''.join(body)}</tbody></table>"


def _events(data: dict) -> str:
    events = data["events"]
    if not events:
        return '<p class="muted">No events in this range.</p>'
    out = ""
    if len(events) > MAX_EVENTS:
        out += (f'<p class="muted">The latest {MAX_EVENTS:,} of {len(events):,}: the CSV export '
                f'has them all.</p>')
    head = _row(["Time", "Type", "Detail"], header=True)
    body = [_row([_e(time.strftime("%a %d %b %Y %H:%M:%S", time.localtime(e["t"]))), _e(e["kind"]),
                  _e(e["text"])]) for e in events[-MAX_EVENTS:]]
    return out + f"<table><thead>{head}</thead><tbody>{''.join(body)}</tbody></table>"


def render(data: dict, hops: list, verdict: str, p95: Optional[float] = None,
           hop: Optional[int] = None, now: Optional[float] = None) -> str:
    """The report as one HTML document. ``data`` is what the History page
    loaded (HistoryPage._load); ``hops`` its Hops table (gui_history.hop_rows,
    placed as the page placed them); ``verdict`` where the trouble was;
    ``p95`` the destination's 95th percentile when it could be had
    (investigate.destination_p95); ``hop`` the hop the page graphs, None for
    the far end of the path."""
    now = time.time() if now is None else now
    target, since, until = data["target"], data["since"], data["until"]
    bucket = investigate.bucket_minutes(since, until, gui_history.SERIES_BUCKETS)
    what = (("the last hop that answers" if gui_history.at_last_hop(data.get("end"))
             else "the destination") if hop is None else f"hop {hop}")
    return "".join([
        "<!DOCTYPE html>\n<html lang=\"en\"><head><meta charset=\"utf-8\">",
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">",
        f"<title>PingerPlot report: {_e(target)}, {_e(_when(since))} to {_e(_when(until))}</title>",
        f"<style>{STYLE}</style></head><body>",
        f"<h1>{_e(target)}</h1>",
        f'<p class="muted">{_e(_when(since))} to {_e(_when(until))} ({_e(fmt_span(until - since))}), '
        f"local time ({_e(_zone(until))}). Saved {_e(_when(now))} by PingerPlot {_e(__version__)}, "
        f"from the history recorded on this computer.</p>",
        "<h2>Summary</h2>", _summary(data, verdict, p95),
        "<h2>Latency and loss</h2>", f'<div class="chart">{chart_svg(data, hop)}</div>',
        f'<p class="muted">At {_e(what)}. The line is the average of each {_e(_each(bucket))}; '
        f"the band behind it runs from the best reply to the worst. Red bars: the share of probes "
        f"lost. Grey: time nothing was monitoring. Dashed lines: reroutes (grey) and alerts (red). "
        f"The strip along the top is the route in use, numbered as under Routes.</p>",
        "<h2>Routes</h2>", _routes(data),
        "<h2>Hops</h2>", _hops(hops),
        "<h2>Events</h2>", _events(data),
        "</body></html>\n"])


def save(path: str, text: str) -> None:
    """Write the report to ``path``, whole or not at all: to ``path.part``
    first, then renamed into place. The part file is never a link someone
    planted (settings.open_temp): run as administrator, PingerPlot would
    otherwise write wherever it pointed. Raises OSError (LinkRefused for a
    link) with nothing left behind."""
    part = Path(path + ".part")
    fd = settings.open_temp(part)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        os.replace(part, path)
    except BaseException:
        try:
            os.remove(part)
        except OSError:
            pass
        raise
