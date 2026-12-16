"""The History page: what a target did over a span of time, from the history.

Pick a target and a range (the last hour to the last year, stepped back and
forth), and the page shows:

* a chart of the destination's latency and loss (of the last hop that
  answers, for a destination that never did; or any hop's, picked from
  the Hops table), with the route in use drawn as a coloured band above it,
  reroutes and alerts marked and the time nothing was monitoring shaded;
  hovering reads out the moment under the pointer;
* where the trouble was over the range, in the live Map's words
  (trouble.py);
* Routes: every route taken, how long, and how the destination did on each,
  so the bad path stands out;
* Hops: every router seen at each hop and how it did, so "which router" has
  an answer;
* Events: alerts, reroutes, DNS moves and warnings, filtered and searched.

Queries run on a worker thread (a year of minutes is a lot of rows) and the
results come back through the app's UI queue. Everything can be exported,
and the range saved as one HTML report (report_html).
"""
from __future__ import annotations

import csv
import os
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Callable, Dict, List, Optional

from . import gui_hopinfo, history, investigate, locating, settings
from .gui_charts import fmt_ms, nice_max
from .gui_widgets import Nav, address_width, fit_columns, side_scroll
from .model import csv_safe

RANGES = (("Last hour", 3600), ("Last 6 hours", 6 * 3600), ("Last 24 hours", 86400),
          ("Last 7 days", 7 * 86400), ("Last 30 days", 30 * 86400), ("Last year", 365 * 86400))
DEFAULT_RANGE = "Last 24 hours"

# Routes are identities, so a categorical palette in a fixed order: the
# reference order without its green and red (PingerPlot's latency line and
# loss). Checked with the dataviz validator against the app's own surfaces
# (#ffffff, #2b2b2b): adjacent pairs pass in both modes, the first three pass
# all-pairs. Three light-mode colours are under 3:1 on white, which is why the
# band carries route numbers and the Routes table repeats them. A seventh
# route and beyond are grey, numbered.
ROUTE_COLOURS = {
    False: ("#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4", "#6250d6"),
    True: ("#3987e5", "#d95926", "#199e70", "#c98500", "#d55181", "#9085e9"),
}
OTHER_ROUTE = {False: "#9a9a9a", True: "#6e6e6e"}
EVENT_KINDS = (("alert", "Alerts"), ("route", "Reroutes and moves"), ("warn", "Warnings"),
               ("info", "Notes"), ("clear", "Cleared"))
MAX_EVENT_ROWS = 2000
SERIES_BUCKETS = 600        # points across the chart at most
LIVE_REFRESH_MS = 30_000    # after a load ends, the next for a range up to now
BUSY_AFTER_MS = 400         # a load that takes longer says so
BAND_HEADROOM = 3.0         # the axis shows the best-to-worst band up to this times the top average


def _when(t: float, span: float) -> str:
    fmt = "%H:%M" if span <= 86400 else "%a %d %b %H:%M"
    return time.strftime(fmt, time.localtime(t))


def _duration(seconds: float) -> str:
    seconds = int(seconds)
    if seconds < 3600:
        return f"{seconds // 60} min"
    if seconds < 86400:
        return f"{seconds // 3600} h {seconds % 3600 // 60:02d} min"
    return f"{seconds // 86400} d {seconds % 86400 // 3600} h"


def at_last_hop(end: Optional[investigate.End]) -> bool:
    """Whether the chart's line (no hop picked) is the last hop that answers
    rather than the destination: the target's own address never answered in
    the range (it ignores pings, or was down all along), so a router is at
    the end of the path, and its numbers aren't the destination's."""
    return end is not None and end.point is not None and not end.destination


def _hop_numbers(ttls) -> str:
    return f"hop {ttls[0]}" if len(ttls) == 1 else f"hops {ttls[0]} to {ttls[-1]}"


def sync_tree(tree, rows, shown: dict) -> None:
    """Make ``tree`` hold ``rows`` (iid, parent iid, insert options), in that
    order, touching only what differs. Rebuilt at every refresh, the tables
    lost their scroll position, the selection and which hops had been opened
    or closed, every 30 s while they were being read. ``shown`` is what was
    last put in each row (read back, Tk turns some values into numbers)."""
    want = {iid for iid, _p, _o in rows}
    tops = tree.get_children()
    stale = [iid for iid in tops if iid not in want]
    for top in tops:
        if top in want:              # (a row that goes takes its own rows with it)
            stale += [iid for iid in tree.get_children(top) if iid not in want]
    if stale:
        tree.delete(*stale)
    for iid in [i for i in shown if not tree.exists(i)]:
        del shown[iid]
    place: Dict[str, int] = {}
    for iid, parent, opts in rows:
        pos = place[parent] = place.get(parent, -1) + 1
        if not tree.exists(iid):
            tree.insert(parent, pos, iid=iid, **opts)
            shown[iid] = opts
            continue
        if tree.parent(iid) != parent or tree.index(iid) != pos:
            tree.move(iid, parent, pos)
        if shown.get(iid) != opts:
            changes = {k: v for k, v in opts.items() if k != "open"}
            # Opened or closed by the reader: theirs to keep. A row that has
            # only now got rows under it opens as a new one would.
            if "open" in opts and not tree.get_children(iid):
                changes["open"] = opts["open"]
            tree.item(iid, **changes)
            shown[iid] = opts


# The Hops table's columns (key, title, width, stretches, anchor), after
# "Hop": the History page's table and the HTML report's.
HOP_COLUMNS = (
    ("router", "Address", 130, False, "w"), ("name", "Hostname", 220, True, "w"),
    ("where", "Location", 130, True, "w"), ("net", "Network", 170, True, "w"),
    ("share", "Answered", 80, False, "e"),
    ("loss", "Loss", 60, False, "e"), ("avg", "Avg", 60, False, "e"),
    ("min", "Best", 60, False, "e"), ("max", "Worst", 60, False, "e"),
    ("jitter", "Jitter", 60, False, "e"))
_ROUTER_WIDTH = next(width for key, _t, width, _s, _a in HOP_COLUMNS if key == "router")   # IPv4's


def hop_rows(hops: List[investigate.HopRow], where: locating.Locator, geo) -> list:
    """The Hops table, as ``(hop, router, values)`` rows for HOP_COLUMNS: a
    row for each hop (``router`` None), then, at a hop where more than one
    router answered, one for each of them (busiest first). ``where``
    places the routers; ``geo`` gives their networks."""
    out = []
    for hop in hops:
        routers = hop.routers
        first = routers[0] if routers else None
        one = len(routers) == 1
        label = first.addr if one else (f"{len(routers)} routers" if routers else "no reply")
        out.append((hop, None, (
            label, (first.name or "") if one else "",
            where.where(first.addr, first.name, first.rtt_min, hop.ttl).text if one else "",
            gui_hopinfo.network(first.addr, geo) if one else "",
            f"{hop.recv:,}", f"{hop.loss_pct:.1f}%",
            fmt_ms(first.avg) if one else "", fmt_ms(first.rtt_min) if one else "",
            fmt_ms(first.rtt_max) if one else "", fmt_ms(first.jitter) if one else "")))
        if len(routers) > 1:
            total = sum(r.recv for r in routers) or 1
            for r in routers:
                out.append((hop, r, (
                    r.addr, r.name or "", where.where(r.addr, r.name, r.rtt_min).text,
                    gui_hopinfo.network(r.addr, geo),
                    f"{r.recv / total * 100:.0f}%", "", fmt_ms(r.avg),
                    fmt_ms(r.rtt_min), fmt_ms(r.rtt_max), fmt_ms(r.jitter))))
    return out


def route_colour(index: int, dark: bool) -> str:
    """Colour for the ``index``-th route ever recorded to a target (stable,
    so a route keeps its colour whatever range is shown)."""
    palette = ROUTE_COLOURS[dark]
    return palette[index] if 0 <= index < len(palette) else OTHER_ROUTE[dark]


def draw_chart(c, ink, data: dict, dark: bool, hop: Optional[int]) -> None:
    """The latency/loss chart with the route band. ``data`` is what
    HistoryPage._load produced."""
    S = ink.s
    c.delete("all")
    w, h = c.winfo_width(), c.winfo_height()
    if w < 80 or h < 80:
        return
    since, until = data["since"], data["until"]
    span = max(1.0, until - since)
    pad_l, pad_r, pad_t, pad_b = S(52), S(16), S(46), S(24)
    band_top, band_h = S(22), S(16)
    x0, x1 = pad_l, w - pad_r
    y_base, y_top = h - pad_b, pad_t

    def X(t):
        return x0 + (x1 - x0) * ((t - since) / span)

    points = data["series"]
    avgs = [p.avg for p in points if p.avg is not None]
    peak = max(avgs) if avgs else 50.0
    worst = max((p.rtt_max for p in points if p.avg is not None and p.rtt_max is not None),
                default=peak)
    # Room for the best-to-worst band up to three times the highest average:
    # scaled to one two-second spike, a month of 20 ms would be a flat line
    # along the bottom. A worse reply runs the band off the top.
    y_max = nice_max(max(10.0, peak * 1.1, min(worst, peak * BAND_HEADROOM)))

    def Y(v):
        return y_base + (y_top - y_base) * (min(v, y_max) / y_max)

    # The time no run of this target was recording, shaded: left blank, it
    # read the same as time the target answered nothing. A stretch too
    # narrow to draw is left out, and the line breaks only across what is.
    gaps = []
    if data.get("monitored") is not None:
        for a, b in investigate.not_monitored(data["monitored"], since, until):
            xa, xb = X(a), X(b)
            if xb - xa >= 1:
                gaps.append((xa, xb))
                c.create_rectangle(xa, y_top, xb, y_base, fill=ink.col["grid"], outline="")
                if xb - xa > S(110):
                    c.create_text((xa + xb) / 2, y_top + S(10), text="Not monitoring",
                                  fill=ink.col["axis_text"], font=ink.font(-2))

    def across(xa, xb):
        return any(ga < xb and gb > xa for ga, gb in gaps)

    for frac in (0.0, 0.5, 1.0):
        y = y_base + (y_top - y_base) * frac
        c.create_line(x0, y, x1, y, fill=ink.col["grid"])
        c.create_text(x0 - S(8), y, text=f"{y_max * frac:g}", anchor="e",
                      fill=ink.col["axis_text"], font=ink.font(-2))
    what = (("Last hop that answers" if at_last_hop(data.get("end")) else "Destination")
            if hop is None else f"Hop {hop}")
    c.create_text(x0, S(10), text=f"{what} · latency (ms), average and best to worst · loss",
                  anchor="w", fill=ink.col["title"], font=ink.font(-1, "semibold"))
    for i in range(5):
        t = since + span * i / 4
        c.create_text(X(t), y_base + S(12), text=_when(t, span),
                      anchor="w" if i == 0 else ("e" if i == 4 else "center"),
                      fill=ink.col["axis_text"], font=ink.font(-2))

    # The route band: which route was in use, numbered for colour-blind
    # readers and for the three light colours that are faint on white.
    c.create_rectangle(x0, band_top, x1, band_top + band_h, fill=ink.col["grid"], outline="")
    for route in data["routes"]:
        colour = route_colour(data["route_index"].get(route.id, -1), dark)
        for a, b in route.spans:
            xa, xb = X(a), X(b)
            if xb - xa < 1:
                xb = xa + 1
            # A 2 px gap of surface between neighbouring segments.
            c.create_rectangle(xa + 1, band_top, xb - 1, band_top + band_h, fill=colour, outline="")
            if xb - xa > S(18):
                c.create_text((xa + xb) / 2, band_top + band_h / 2, text=str(route.id),
                              fill="#ffffff", font=ink.font(-2, "semibold"))

    # Each point stands for one bucket of the range, and only the buckets
    # with something recorded have a point: a target monitored for two
    # half-hours of a day has 20 of them, hours apart.
    bucket = investigate.bucket_minutes(since, until, SERIES_BUCKETS) * 60.0

    def clamp(x):
        return max(x0, min(x1, x))

    # The buckets with replies, in runs of neighbors: the line and the band
    # break where a bucket had none, where nothing was recorded in between
    # and where nothing was monitoring. A stroke across hours of nothing
    # reads as hours of steady latency.
    runs: List[List[tuple]] = []         # each (x, point)
    last_t = None
    for p in points:
        x = clamp(X(p.t + bucket / 2))
        if p.avg is None or (last_t is not None and (p.t - last_t > bucket * 1.5
                                                     or across(runs[-1][-1][0], x))):
            last_t = None
        if p.avg is None:
            continue
        if last_t is None:
            runs.append([])
        runs[-1].append((x, p))
        last_t = p.t

    # Each bucket's best to worst reply, a band behind the line: a two
    # second spike in an hour of 20 ms replies moves that hour's average by
    # half a millisecond, and the line alone hid it.
    r = max(2, S(3))
    for run in runs:
        low = [(x, Y(p.avg if p.rtt_min is None else p.rtt_min)) for x, p in run]
        high = [(x, Y(p.avg if p.rtt_max is None else p.rtt_max)) for x, p in run]
        if len(run) == 1:
            (x, lo), (_x, hi) = low[0], high[0]
            c.create_rectangle(x - r, hi, x + r, lo, fill=ink.col["fill"], outline="")
        else:
            c.create_polygon([v for xy in high + low[::-1] for v in xy], fill=ink.col["fill"],
                             outline="")

    # Loss: bars up from the baseline, height = share of probes lost, as
    # wide as the bucket's own time. (Sized by the number of points, three
    # minutes of loss in that day drew as 71.)
    for p in points:
        if p.sent and p.recv < p.sent:
            xa, xb = clamp(X(p.t)), clamp(X(p.t + bucket))
            top = y_base - (y_base - y_top) * 0.35 * (p.loss_pct / 100.0)
            c.create_rectangle(xa, top, max(xa + 1.0, xb - 1), y_base,
                               fill=ink.col["loss"], outline="")

    # Latency: a line through each bucket's average.
    for run in runs:
        if len(run) > 1:
            c.create_line([v for x, p in run for v in (x, Y(p.avg))], fill=ink.col["line"],
                          width=max(1, S(2)), joinstyle="round")
        else:                        # a bucket with no neighbor on either side
            x, y = run[0][0], Y(run[0][1].avg)
            c.create_oval(x - r, y - r, x + r, y + r, fill=ink.col["line"], outline="")

    # Reroutes and alerts, marked where they happened.
    for e in data["events"]:
        if e["kind"] not in ("route", "alert") or not since <= e["t"] <= until:
            continue
        x = X(e["t"])
        colour = ink.col["loss"] if e["kind"] == "alert" else ink.col["axis_text"]
        c.create_line(x, band_top + band_h + S(2), x, y_base, fill=colour, dash=(2, 3))
    if not points:
        c.create_text((x0 + x1) / 2, (y_top + y_base) / 2, fill=ink.col["axis_text"],
                      font=ink.font(0), text="Nothing recorded for this target in this range.")


class HistoryPage(ttk.Frame):
    def __init__(self, parent, app) -> None:
        super().__init__(parent, padding=(app.s(24), app.s(10), app.s(24), app.s(14)))
        self.app = app
        S = app.s
        self.target_var = tk.StringVar(master=self)
        self.range_var = tk.StringVar(master=self, value=DEFAULT_RANGE)
        self.search_var = tk.StringVar(master=self)
        self.kind_vars = {k: tk.BooleanVar(master=self, value=True) for k, _ in EVENT_KINDS}
        self.until: Optional[float] = None       # None: up to now, refreshed while shown
        self.hop: Optional[int] = None           # None: the destination
        self.data: Optional[dict] = None
        self._load_seq = 0
        self._refresh_job = None
        self._loading = False            # a load is running
        self._reader: Optional[history.Reader] = None   # its reader, to stop it if it's superseded
        self._busy_job = None
        self._shown = False              # the page is the one on screen
        self._asleep = False             # the timer stopped while the window was hidden
        self._swatches: Dict[str, tk.PhotoImage] = {}
        self._shown_rows: Dict[str, dict] = {}
        self._fits: Dict[str, Callable[..., None]] = {}     # each table's fit_columns, by widget
        self._router_width = 0           # the Hops table's Address column, as last fitted

        bar = ttk.Frame(self)
        bar.pack(side="top", fill="x")
        ttk.Label(bar, text="Target").pack(side="left")
        self.target_box = ttk.Combobox(bar, textvariable=self.target_var, state="readonly", width=30)
        self.target_box.pack(side="left", padx=(S(6), S(16)))
        self.target_box.bind("<<ComboboxSelected>>", lambda _e: self._pick_target())
        ttk.Combobox(bar, textvariable=self.range_var, values=[r for r, _ in RANGES],
                     state="readonly", width=14).pack(side="left")
        self.range_var.trace_add("write", lambda *_a: self._set_until(None))
        ttk.Button(bar, text="◀ Earlier", command=lambda: self._step(-1)).pack(side="left", padx=(S(8), 0))
        self.later_btn = ttk.Button(bar, text="Later ▶", command=lambda: self._step(1))
        self.later_btn.pack(side="left", padx=(S(4), 0))
        ttk.Button(bar, text="Now", command=lambda: self._set_until(None)).pack(side="left", padx=(S(4), 0))
        self.export_btn = ttk.Button(bar, text="Export…", command=self._export_menu)
        self.export_btn.pack(side="right")
        self.busy = ttk.Label(bar, text="", style="Muted.TLabel")
        self.busy.pack(side="right", padx=(0, S(12)))

        self.summary = ttk.Label(self, text="", style="Strong.TLabel")
        self.summary.pack(side="top", anchor="w", pady=(S(10), 0))
        self.detail = ttk.Label(self, text="", style="Muted.TLabel")
        self.detail.pack(side="top", anchor="w")
        self.trouble = ttk.Label(self, text="", justify="left")
        self.trouble.pack(side="top", anchor="w", pady=(S(4), 0))
        self.bind("<Configure>",
                  lambda e: self.trouble.configure(wraplength=max(S(200), e.width - S(48))))

        card = ttk.Frame(self, style="Tile.TFrame", padding=(S(6), S(6)))
        card.pack(side="top", fill="x", pady=(S(8), 0))
        self.canvas = tk.Canvas(card, height=S(240), highlightthickness=0, bd=0)
        self.canvas.pack(fill="x", expand=True)
        self.canvas.bind("<Configure>", lambda _e: self._draw())
        self.canvas.bind("<Motion>", self._hover)
        self.canvas.bind("<Leave>", lambda _e: self.canvas.delete("hover"))

        nav_row = ttk.Frame(self)
        nav_row.pack(side="top", fill="x", pady=(S(10), 0))
        self.tabs: Dict[str, ttk.Frame] = {}
        self.nav = Nav(nav_row, app.look, [("routes", "Routes"), ("hops", "Hops"), ("events", "Events")],
                       self._show_tab)
        self.nav.pack(side="left")
        self.chart_note = ttk.Label(nav_row, text="", style="Muted.TLabel")
        self.chart_note.pack(side="right")
        host = ttk.Frame(self)
        host.pack(side="top", fill="both", expand=True, pady=(S(6), 0))
        self.tabs["routes"] = self._build_routes(host)
        self.tabs["hops"] = self._build_hops(host)
        self.tabs["events"] = self._build_events(host)
        self.nav.select("routes")
        self._show_tab("routes")
        self.recolor()

    # --- building -------------------------------------------------------------
    def _table(self, host, cols, tree_col=None):
        S = self.app.s
        card = ttk.Frame(host, style="Tile.TFrame", padding=(S(6), S(6)))
        tree = ttk.Treeview(card, columns=[c[0] for c in cols],
                            show="tree headings" if tree_col else "headings", selectmode="browse")
        if tree_col:
            title, width = tree_col
            tree.heading("#0", text=title, anchor="w")
            tree.column("#0", width=S(width), stretch=False, anchor="w")
        for key, title, width, stretch, anchor in cols:
            tree.heading(key, text=title, anchor=anchor)
            tree.column(key, width=S(width), stretch=False, anchor=anchor)
        # The text columns (stretch=True above) give way, down to 70 px,
        # before any number is pushed out of view.
        self._fits[str(tree)] = fit_columns(
            tree, {key: (S(width), S(70)) for key, _t, width, stretch, _a in cols if stretch})
        vsb = ttk.Scrollbar(card, orient="vertical", command=tree.yview, style="Card.Vertical.TScrollbar")
        tree.configure(yscrollcommand=vsb.set)
        vsb.pack(side="right", fill="y")
        tree.pack(side="left", fill="both", expand=True)
        side_scroll(tree, card)
        return card, tree

    def _build_routes(self, host):
        card, self.routes_tree = self._table(host, (
            ("time", "Time on it", 110, False, "e"), ("share", "Share", 60, False, "e"),
            ("avg", "Destination avg", 110, False, "e"), ("loss", "Destination loss", 110, False, "e"),
            ("path", "Path (hop by hop)", 520, True, "w")), tree_col=("Route", 80))
        return card

    def _build_hops(self, host):
        card, self.hops_tree = self._table(host, HOP_COLUMNS, tree_col=("Hop", 70))
        self.hops_tree.bind("<<TreeviewSelect>>", lambda _e: self._pick_hop())
        self.hops_tree.bind("<Configure>", self._fit_router_column, add="+")
        self._router_width = self.app.s(_ROUTER_WIDTH)
        return card

    def _fit_router_column(self, _event=None) -> None:
        """The Hops table's Address column, as wide as its widest router
        (gui_widgets.address_width: an IPv6 one runs to 39 characters), the
        text columns giving up the room; at its IPv4 width otherwise."""
        tree, S = self.hops_tree, self.app.s
        hops = self.data["hops"] if self.data else []
        others = S(70) + sum(S(70) if stretch else S(width)
                             for key, _t, width, stretch, _a in HOP_COLUMNS if key != "router")
        width = address_width(tree, self.app.look.font(), {r.addr for h in hops for r in h.routers},
                              S(_ROUTER_WIDTH), tree.winfo_width() - others - 4, S(16))
        if width != self._router_width:
            self._router_width = width
            tree.column("router", width=width)
            self._fits[str(tree)]()

    def _build_events(self, host):
        S = self.app.s
        view = ttk.Frame(host)
        filt = ttk.Frame(view)
        filt.pack(side="top", fill="x", pady=(0, S(6)))
        for key, label in EVENT_KINDS:
            ttk.Checkbutton(filt, text=label, variable=self.kind_vars[key],
                            command=self._fill_events).pack(side="left", padx=(0, S(10)))
        entry = ttk.Entry(filt, textvariable=self.search_var, width=28)
        entry.pack(side="right")
        ttk.Label(filt, text="Search").pack(side="right", padx=(0, S(6)))
        self.search_var.trace_add("write", lambda *_a: self._fill_events())
        card, self.events_tree = self._table(view, (
            ("time", "Time", 150, False, "w"), ("type", "Type", 90, False, "w"),
            ("detail", "Detail", 600, True, "w")))
        card.pack(side="top", fill="both", expand=True)
        self.events_tree.bind("<Double-1>", lambda _e: self._jump_to_event())
        return view

    def _show_tab(self, key: str) -> None:
        for k, v in self.tabs.items():
            if k == key:
                v.pack(fill="both", expand=True)
            else:
                v.pack_forget()

    def recolor(self) -> None:
        self.canvas.configure(bg=self.app._ink().col["graph_bg"])
        p = self.app._ink().col
        for kind in ("alert", "clear", "route", "warn"):
            self.events_tree.tag_configure(kind, background=p[f"ev_{kind}"], foreground=p["fg"])
        self._swatches.clear()
        if self.data is not None:
            self._fill()

    # --- what's shown -----------------------------------------------------------
    def show(self, target: Optional[str] = None) -> None:
        """Called when the page is opened (``target``: the one to show)."""
        self._shown = True
        self._asleep = False
        if target:
            self.target_var.set(target)
        self.refresh()

    def hide(self) -> None:
        self._shown = False
        self._cancel_timer()

    def wake(self) -> None:
        """The window's own refresh, while the window is on screen: a page
        whose timer stopped while it was hidden is brought up to date."""
        if self._asleep and self._shown and not self._hidden():
            self._asleep = False
            self.refresh()

    def _hidden(self) -> bool:
        """In the tray, or minimized: nobody can see the page."""
        try:
            return self.app.root.state() in ("withdrawn", "iconic")
        except tk.TclError:
            return True

    def _cancel_timer(self) -> None:
        if self._refresh_job is not None:
            self.after_cancel(self._refresh_job)
            self._refresh_job = None

    def _span(self) -> int:
        return dict(RANGES).get(self.range_var.get(), 86400)

    def _range(self):
        until = self.until if self.until is not None else time.time()
        return until - self._span(), until

    def _step(self, direction: int) -> None:
        since, until = self._range()
        new = until + direction * self._span()
        # Stepping forward back to the present lands a few milliseconds short
        # of it; within a minute of now is now, and the page goes live again.
        self._set_until(None if new >= time.time() - 60 else new)

    def _set_until(self, until: Optional[float]) -> None:
        self.until = until
        self.refresh()

    def _pick_target(self) -> None:
        self.hop = None
        self.refresh()

    def _pick_hop(self) -> None:
        sel = self.hops_tree.selection()
        if not sel:
            return
        item = sel[0]
        parent = self.hops_tree.parent(item) or item
        ttl = int(self.hops_tree.item(parent, "text").split()[-1])
        last = self.data["hops"][-1].ttl if self.data and self.data["hops"] else None
        new = None if ttl == last else ttl
        if new != self.hop:
            self.hop = new
            self.refresh()

    def _jump_to_event(self) -> None:
        sel = self.events_tree.selection()
        if not sel or not self.data:
            return
        try:
            t = float(sel[0].split(":", 1)[1])
        except (IndexError, ValueError):
            return                       # the "showing the latest N" note
        half = self._span() / 2
        self._set_until(None if t + half >= time.time() else t + half)

    # --- loading --------------------------------------------------------------
    def refresh(self) -> None:
        """Load what the page is asked to show now. A load still running is
        for what was asked before: it is stopped, and its answer dropped."""
        self._cancel_timer()
        self._load_seq += 1
        seq = self._load_seq
        old = self._reader
        if old is not None:
            old.interrupt()
        target = self.target_var.get()
        since, until = self._range()
        hop = self.hop
        self._loading = True
        if self._busy_job is None:
            self._busy_job = self.after(BUSY_AFTER_MS, lambda: self.busy.configure(text="Loading…"))
        threading.Thread(target=self._load, args=(seq, target, since, until, hop),
                         name="history-query", daemon=True).start()

    def _tick(self) -> None:
        """The timer, for a range up to now. Armed when a load ends, so a
        load is never started over one still running: started every 30 s
        regardless, a load longer than that (a year of a busy history) was
        thrown away by the next, every time, and never shown. Hidden in the
        tray the page stops until the window is shown again (wake)."""
        self._refresh_job = None
        if self.until is not None or not self._shown or self._loading:
            return
        if self._hidden():
            self._asleep = True
            return
        self.refresh()

    def _load(self, seq, target, since, until, hop) -> None:
        rec = self.app.recorder
        if rec is not None:
            rec.flush(timeout=2)         # include what was measured a moment ago
        reader = history.Reader()
        self._reader = reader
        try:
            targets = [r["target"] for r in reader.targets()]
            if not target and targets:
                target = targets[0]
            data = {"targets": targets, "target": target, "since": since, "until": until,
                    "series": [], "hops": [], "routes": [], "events": [], "route_index": {},
                    "end": None, "error": ""}
            if target:
                data["end"] = investigate.path_end(reader, target, since, until)
                data["series"] = investigate.series(reader, target, since, until,
                                                    buckets=SERIES_BUCKETS, ttl=hop)
                if seq != self._load_seq:
                    return               # superseded between two queries: interrupting missed it
                data["hops"] = investigate.hops(reader, target, since, until, trim=True)
                data["anchors"] = locating.anchors(
                    investigate.named_routers(reader, since, until)
                    + [(r.name, r.rtt_min) for h in data["hops"] for r in h.routers])
                if seq != self._load_seq:
                    return
                data["routes"] = investigate.routes(reader, target, since, until)
                data["route_index"] = {r["id"]: i for i, r in enumerate(reader.routes(target))}
                data["events"] = [dict(e) for e in reader.events(since, until, target=target)]
                data["runs"] = [dict(r) for r in reader.runs(target)]
                data["monitored"] = investigate.monitored(reader, target, since, until)
        except Exception as exc:  # a locked or damaged file: say so, don't die
            data = {"targets": [], "target": target, "since": since, "until": until, "series": [],
                    "hops": [], "routes": [], "events": [], "route_index": {}, "end": None,
                    "error": str(exc)}
        finally:
            if self._reader is reader:
                self._reader = None
            reader.close()
        self.app._post(lambda: self._loaded(seq, data))

    def _loaded(self, seq: int, data: dict) -> None:
        if seq != self._load_seq:
            return                       # a newer request is on its way
        try:
            if not self.winfo_exists():
                return
        except tk.TclError:
            return
        self._loading = False
        if self._busy_job is not None:
            self.after_cancel(self._busy_job)
            self._busy_job = None
        self.busy.configure(text="")
        if self.until is None and self._shown:
            self._refresh_job = self.after(LIVE_REFRESH_MS, self._tick)
        self.data = data
        live = set(self.app._monitors) - set(self.app._loaded)
        targets = sorted(set(data["targets"]) | live)
        # An IPv6 address (up to 39 characters) takes about 36 of the box's
        # 30: only a list holding one widens it, as at the window's
        # narrowest the bar has no room to spare.
        self.target_box.configure(values=targets, width=36 if any(":" in t for t in targets) else 30)
        if data["target"] and self.target_var.get() != data["target"]:
            self.target_var.set(data["target"])
        self.later_btn.state(["disabled"] if self.until is None else ["!disabled"])
        self._fill()

    # --- filling ---------------------------------------------------------------
    def _fill(self) -> None:
        d = self.data
        span = d["until"] - d["since"]
        if d["error"]:
            self.summary.configure(text="The history couldn't be read.")
            self.detail.configure(text=d["error"])
        elif not d["target"]:
            self.summary.configure(text="Nothing recorded yet.")
            self.detail.configure(text="Add a target on the Targets page; what it measures appears here.")
        else:
            end = d["end"]
            reroutes = sum(1 for e in d["events"] if e["kind"] == "route")
            alerts = sum(1 for e in d["events"] if e["kind"] == "alert")
            when = f"{_when(d['since'], span)} to {'now' if self.until is None else _when(d['until'], span)}"
            p = end.point if end is not None else None
            if p is not None and p.sent and end.destination:
                self.summary.configure(
                    text=f"{d['target']}: {fmt_ms(p.avg)} ms average, {p.loss_pct:.1f}% loss "
                         f"at the destination")
            elif p is not None and p.sent:
                self.summary.configure(
                    text=f"{d['target']}: no reply from the destination in this range. Last hop that "
                         f"answers ({_hop_numbers(end.ttls)}): {fmt_ms(p.avg)} ms average, "
                         f"{p.loss_pct:.1f}% loss")
            elif end is not None and end.silent:
                self.summary.configure(text=f"{d['target']}: nothing answered in this range")
            else:
                self.summary.configure(text=f"{d['target']}: nothing recorded in this range")
            self.detail.configure(text=f"{when}  ·  {len(d['routes'])} route(s)  ·  {reroutes} reroute(s) "
                                       f"or moves  ·  {alerts} alert(s)")
        verdict = self.trouble_text()
        self.trouble.configure(text=f"Where the trouble was: {verdict}" if verdict else "")
        end = "the last hop that answers" if at_last_hop(d.get("end")) else "the destination"
        self.chart_note.configure(
            text=f"Graphing {end}. Pick a hop under Hops to graph it." if self.hop is None
            else f"Graphing hop {self.hop}. Pick the last hop to go back to {end}.")
        self._fill_routes()
        self._fill_hops()
        self._fill_events()
        self._draw()

    def _swatch(self, colour: str) -> tk.PhotoImage:
        img = self._swatches.get(colour)
        if img is None:
            n = self.app.s(12)
            img = tk.PhotoImage(master=self, width=n, height=n)
            img.put(colour, to=(0, 0, n, n))
            self._swatches[colour] = img
        return img

    def _fill_routes(self) -> None:
        tree = self.routes_tree
        # Each route's numbers are those of the chart's line: the
        # destination's, or the last hop's where it never answered.
        last = at_last_hop(self.data.get("end"))
        tree.heading("avg", text="Last hop avg" if last else "Destination avg")
        tree.heading("loss", text="Last hop loss" if last else "Destination loss")
        dark = self.app.look.dark
        rows = []
        for r in self.data["routes"]:
            colour = route_colour(self.data["route_index"].get(r.id, -1), dark)
            rows.append((f"route{r.id}", "", dict(text=f" {r.id}", image=self._swatch(colour), values=(
                _duration(r.seconds), f"{r.share * 100:.0f}%",
                f"{fmt_ms(r.dest_avg)} ms" if r.dest_avg is not None else "—",
                f"{r.dest_loss_pct:.1f}%" if r.dest_loss_pct is not None else "—",
                investigate.describe_route(r.hops)))))
        sync_tree(tree, rows, self._shown_rows.setdefault("routes", {}))

    def _locator(self) -> locating.Locator:
        """Where the range's routers are: the Hops table's Location column
        and where the trouble was both read it, so the two agree."""
        return locating.Locator(self.app.geo, self.data.get("anchors", ()), [
            (hop.ttl, hop.routers[0].addr, hop.routers[0].name, hop.routers[0].rtt_min)
            for hop in self.data["hops"] if len(hop.routers) == 1])

    def trouble_text(self) -> str:
        """Where the trouble was over the range shown, as the live Map says
        it of the last 600 probes; "" with nothing to judge."""
        d = self.data
        end = d.get("end") if d else None
        if not d or d["error"] or not d["hops"] or end is None or end.point is None:
            return ""
        return investigate.where_trouble(d["hops"], self._locator(), end.destination)

    def _fill_hops(self) -> None:
        tree = self.hops_tree
        geo = self.app.geo
        if self.app.lookup_var.get():
            for hop in self.data["hops"]:
                for r in hop.routers:
                    geo.request(r.addr)
        rows = []
        for hop, router, values in hop_rows(self.data["hops"], self._locator(), geo):
            parent = f"hop{hop.ttl}"
            if router is None:
                rows.append((parent, "", dict(text=f"Hop {hop.ttl}", open=len(hop.routers) > 1,
                                              values=values)))
            else:
                rows.append((f"{parent}/{router.addr}", parent, dict(text="", values=values)))
        sync_tree(tree, rows, self._shown_rows.setdefault("hops", {}))
        self._fit_router_column()

    def _fill_events(self) -> None:
        if self.data is None:
            return
        tree = self.events_tree
        kinds = {k for k, v in self.kind_vars.items() if v.get()}
        needle = self.search_var.get().strip().lower()
        span = self.data["until"] - self.data["since"]
        events = [e for e in self.data["events"]
                  if (e["kind"] if e["kind"] in self.kind_vars else "info") in kinds
                  and (not needle or needle in e["text"].lower())]
        rows = []
        if len(events) > MAX_EVENT_ROWS:
            rows.append(("note", "", dict(values=(
                "", "", f"Showing the latest {MAX_EVENT_ROWS:,} of {len(events):,}: "
                        f"search or pick a shorter range to see the rest."))))
        same: Dict[float, int] = {}      # an event's row is known by its time (and its place among equals)
        for e in events[-MAX_EVENT_ROWS:]:
            n = same[e["t"]] = same.get(e["t"], -1) + 1
            tag = e["kind"] if e["kind"] in ("alert", "clear", "route", "warn") else ""
            rows.append((f"{n}:{e['t']!r}", "", dict(tags=(tag,), values=(
                _when(e["t"], max(span, 86401)), e["kind"], e["text"]))))
        sync_tree(tree, rows, self._shown_rows.setdefault("events", {}))

    def _draw(self) -> None:
        if self.data is not None:
            draw_chart(self.canvas, self.app._ink(), self.data, self.app.look.dark, self.hop)

    def _hover(self, event) -> None:
        c = self.canvas
        c.delete("hover")
        d = self.data
        if not d:
            return
        S, ink = self.app.s, self.app._ink()
        x0, x1 = S(52), c.winfo_width() - S(16)
        if not x0 <= event.x <= x1:
            return
        span = max(1.0, d["until"] - d["since"])
        t = d["since"] + span * (event.x - x0) / (x1 - x0)
        gaps = (investigate.not_monitored(d["monitored"], d["since"], d["until"])
                if d.get("monitored") is not None else [])
        gap = next(((a, b) for a, b in gaps if a <= t < b), None)
        if gap is not None:
            text = (f"Not monitoring  ·  {_when(gap[0], max(span, 86401))} to "
                    f"{_when(gap[1], max(span, 86401))}")
        elif not d["series"]:
            return
        else:
            half = investigate.bucket_minutes(d["since"], d["until"], SERIES_BUCKETS) * 30.0
            p = min(d["series"], key=lambda q: abs(q.t + half - t))
            route = next((r.id for r in d["routes"] if any(a <= t < b for a, b in r.spans)), None)
            text = f"{_when(p.t, max(span, 86401))}  ·  {fmt_ms(p.avg)} ms"
            if p.avg is not None and p.rtt_min is not None and p.rtt_max is not None:
                text += f" (best {fmt_ms(p.rtt_min)}, worst {fmt_ms(p.rtt_max)})"
            text += f"  ·  {p.loss_pct:.0f}% loss"
            if route is not None:
                text += f"  ·  route {route}"
        c.create_line(event.x, S(22), event.x, c.winfo_height() - S(24), fill=ink.col["axis_text"],
                      tags="hover")
        c.create_text(x1, S(10), text=text, anchor="e", fill=ink.col["title"], font=ink.font(-1),
                      tags="hover")

    # --- export -----------------------------------------------------------------
    def _export_menu(self) -> None:
        menu = tk.Menu(self, tearoff=0)
        menu.add_command(label="Report on this range (HTML)…", command=self._save_report)
        menu.add_separator()
        menu.add_command(label="Events in this range (CSV)…", command=lambda: self._export("events"))
        menu.add_command(label="Minute summaries in this range (CSV)…", command=lambda: self._export("minutes"))
        menu.add_command(label="Every probe in this range (CSV)…", command=lambda: self._export("probes"))
        try:
            menu.tk_popup(self.winfo_pointerx(), self.winfo_pointery())
        finally:
            menu.grab_release()

    def _export(self, what: str) -> None:
        d = self.data
        if not d or not d["target"]:
            return
        stamp = time.strftime("%Y%m%d-%H%M", time.localtime(d["until"]))
        path = filedialog.asksaveasfilename(
            parent=self, title="Export from the history", defaultextension=".csv",
            initialfile=f"pingerplot_{d['target']}_{what}_{stamp}.csv",
            filetypes=[("CSV files", "*.csv"), ("All files", "*.*")])
        if not path:
            return
        # A week of every probe is millions of rows: on the window's thread
        # that froze it for many seconds (2026-11 review).
        self.export_btn.state(["disabled"])
        self.export_btn.configure(text="Exporting…")
        post = self.app._post

        def work() -> None:
            try:
                n = export(what, d["target"], d["since"], d["until"], path,
                           progress=lambda k: post(lambda: self._export_progress(k)))
            except Exception as exc:  # shown to the user; the button must come back either way
                why = str(exc) or type(exc).__name__
                post(lambda: self._exported(path, None, why))
                return
            post(lambda: self._exported(path, n, ""))
        threading.Thread(target=work, name="history-export", daemon=True).start()

    def _save_report(self) -> None:
        """The range shown, as one HTML file (report_html), through a Save
        dialog as the CSV exports are. Put together from what the page
        shows, its Hops table placed as the page places it; written off the
        window's thread, after the destination's 95th percentile is read
        from the probes (a few seconds, for six hours of 25 targets)."""
        from . import report_html          # it draws with this module's chart: imported once both exist
        d = self.data
        if not d or not d["target"] or d["error"]:
            return
        stamp = time.strftime("%Y%m%d-%H%M", time.localtime(d["until"]))
        safe = "".join(ch if ch.isalnum() or ch in ".-_" else "_" for ch in d["target"])
        path = filedialog.asksaveasfilename(
            parent=self, title="Save a report on this range", defaultextension=".html",
            initialfile=f"pingerplot_{safe}_report_{stamp}.html",
            filetypes=[("Web pages", "*.html"), ("All files", "*.*")])
        if not path:
            return
        rows = hop_rows(d["hops"], self._locator(), self.app.geo)
        verdict, hop, end = self.trouble_text(), self.hop, d.get("end")
        self.export_btn.state(["disabled"])
        self.export_btn.configure(text="Saving the report…")
        post = self.app._post

        def work() -> None:
            reader = history.Reader()
            try:
                p95 = (investigate.destination_p95(reader, d["target"], d["since"], d["until"])
                       if end is not None and end.destination else None)
                report_html.save(path, report_html.render(d, rows, verdict, p95, hop))
            except Exception as exc:  # shown to the user; the button must come back either way
                why = str(exc) or type(exc).__name__
                post(lambda: self._reported(path, why))
                return
            finally:
                reader.close()
            post(lambda: self._reported(path, ""))
        threading.Thread(target=work, name="history-report", daemon=True).start()

    def _reported(self, path: str, why: str) -> None:
        try:
            if not self.winfo_exists():
                return
        except tk.TclError:
            return
        self.export_btn.configure(text="Export…")
        self.export_btn.state(["!disabled"])
        if why:
            messagebox.showerror("Report not saved", why, parent=self)
        else:
            messagebox.showinfo("Report saved", f"The report on this range is in\n{path}", parent=self)

    def _export_progress(self, n: int) -> None:
        try:
            self.export_btn.configure(text=f"Exporting… {n:,} rows")
        except tk.TclError:
            pass

    def _exported(self, path: str, n: Optional[int], why: str) -> None:
        try:
            if not self.winfo_exists():
                return
        except tk.TclError:
            return
        self.export_btn.configure(text="Export…")
        self.export_btn.state(["!disabled"])
        if n is None:
            messagebox.showerror("Export failed", why, parent=self)
        else:
            messagebox.showinfo("Exported", f"{n:,} rows written to\n{path}", parent=self)


EXPORT_PROGRESS_EVERY = 50_000


def export(what: str, target: str, since: float, until: float, path: str,
           folder=None, progress=None) -> int:
    """Write one kind of history for ``target`` over the range as CSV.
    Returns the number of rows. Text that a spreadsheet would run as a
    formula is defanged. Rows are written as they're read, so memory stays
    flat however many there are; ``progress(n)`` hears every
    EXPORT_PROGRESS_EVERY rows. The file only takes ``path``'s name once it's
    whole: a failed export leaves no half file behind. It is written to
    ``path.part`` first, never through a link someone planted under that
    name (settings.open_temp, which raises LinkRefused and leaves the link
    be): run as administrator, PingerPlot wrote wherever it pointed."""
    if what == "events":
        header = ["time", "iso_time", "kind", "text"]
    elif what == "minutes":
        header = ["minute_start", "iso_time", "hop", "router", "sent", "received", "loss_pct",
                  "avg_ms", "min_ms", "max_ms", "jitter_ms"]
    elif what == "probes":
        header = ["time", "iso_time", "round", "hop", "router", "rtt_ms", "status"]
    else:
        raise ValueError(f"nothing called {what!r} to export")
    part = path + ".part"
    fd = settings.open_temp(Path(part))
    reader = history.Reader(folder)
    n = 0
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["# PingerPlot history", csv_safe(target), _iso(since), _iso(until)])
            w.writerow(header)
            for row in _export_rows(reader, what, target, since, until):
                w.writerow(row)
                n += 1
                if progress is not None and n % EXPORT_PROGRESS_EVERY == 0:
                    progress(n)
        os.replace(part, path)
    except BaseException:
        try:
            os.remove(part)
        except OSError:
            pass
        raise
    finally:
        reader.close()
    return n


def _export_rows(reader: history.Reader, what: str, target: str, since: float, until: float):
    if what == "events":
        for e in reader.events(since, until, target=target, limit=None, lazy=True):
            yield (f"{e['t']:.3f}", _iso(e["t"]), e["kind"], csv_safe(e["text"]))
    elif what == "minutes":
        for m in reader.minutes(target, since, until, lazy=True):
            t = m["minute"] * 60.0
            loss = 100.0 * (m["sent"] - m["recv"]) / m["sent"] if m["sent"] else 0.0
            yield (f"{t:.0f}", _iso(t), m["ttl"], csv_safe(m["addr"]), m["sent"], m["recv"],
                   f"{loss:.1f}", _num(m["rtt_sum"] / m["recv"] if m["recv"] else None),
                   _num(m["rtt_min"]), _num(m["rtt_max"]),
                   _num(m["jit_sum"] / m["jit_n"] if m["jit_n"] else None))
    else:
        for p in reader.probes(target, since, until, lazy=True):
            yield (f"{p['t']:.3f}", _iso(p["t"]), p["round"], p["ttl"], csv_safe(p["addr"]),
                   _num(p["rtt"]), p["status"])


def _iso(t: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(t))


def _num(v) -> str:
    return "" if v is None else f"{v:.3f}".rstrip("0").rstrip(".")
