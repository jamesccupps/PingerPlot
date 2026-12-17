"""What's known about a hop's router: where it is, whose network it's on, and
which routers have answered at that hop lately.

Two witnesses for "where": the router's DNS name (places.py), which for the
backbone is usually right, and the IP database (geoip.py), which is usually
right for the edges and often wrong for the backbone. The tables show the
name's answer when there is one, else the database's, each unless the round
trips rule it out (locating.py); the Details window shows both, each with
its source, so a disagreement is visible rather than hidden.
"""
from __future__ import annotations

import time
import tkinter as tk
from tkinter import ttk
from typing import List, Optional, Tuple

from . import history, investigate, locating, places, sharedhops
from .gui_charts import fmt_ms
from .gui_widgets import address_width, fit_columns
from .locating import Where


def _disagree(hint, info) -> bool:
    """Whether the name's city and the database's are different places: by
    distance, as one metro has many names (New York City for New York,
    Washington for Ashburn); by name where the name's city has no
    coordinates."""
    point = places.coords(hint)
    if point is not None:
        return locating.distance_km(point, (info.lat, info.lon)) > locating.SLACK_KM
    return bool(info.city) and info.city.lower() not in hint.city.lower()


def network(address: Optional[str], geo) -> str:
    info = geo.get(address) if address else None
    return info.network() if info is not None else ""


def facts(address: Optional[str], hostname: Optional[str], where: Where,
          shared: int = 0) -> List[Tuple[str, str]]:
    """Every known fact about the router, as (label, value) rows. ``where``
    is its location (locating.Locator.where); ``shared``, how many targets
    share this hop's probe (Monitor.shared_hops), when more than one."""
    rows: List[Tuple[str, str]] = [("Address", address or "no reply")]
    rows.append(("Hostname", hostname or ("looking it up…" if hostname is None and address else "none")))
    hint, info = where.place, where.info
    if hint is not None:
        rows.append(("Location, from its hostname", f"{hint}  (the \"{hint.clue}\" in its hostname)"))
        if where.name_why:
            rows.append(("", f"{where.name_why} The tables and the map leave it out."))
    if info is not None:
        rows.append(("Location, from the IP database", info.place() or "not known"))
        if where.why:
            rows.append(("", f"{where.why} The tables and the map leave it out."))
        if hint is not None and not where.name_why and _disagree(hint, info):
            rows.append(("", "The two disagree: for a carrier's router, the name is usually right."))
        rows.append(("Network", info.network() or "not known"))
        if info.org and info.org != info.isp:
            rows.append(("Block assigned to", info.org))
    elif address:
        rows.append(("Location, from the IP database",
                     "not looked up (a private address, or lookups are off or pending)"))
    if shared > 1:
        # Its numbers here come from probes other targets sent too: say so,
        # or a loss at this hop reads as this target's alone.
        rows.append(("Probed", f"once for the {shared} targets that go through it, not by each "
                               f"(each still probes it itself once every {sharedhops.period(shared)} "
                               "rounds, taking turns)"))
    return rows


class HopDetails(tk.Toplevel):
    """One hop, everything known about it."""

    def __init__(self, app, target: str, ttl: int, address: Optional[str],
                 hostname: Optional[str]) -> None:
        super().__init__(app.root)
        look, S = app.look, app.s
        self.title(f"Hop {ttl} of {target}")
        self.transient(app.root)
        self.geometry(f"{S(640)}x{S(520)}")
        look.style_window(self)
        body = ttk.Frame(self, padding=(S(20), S(16)))
        body.pack(fill="both", expand=True)
        ttk.Label(body, text=f"Hop {ttl}", style="Heading.TLabel").pack(anchor="w")

        grid = ttk.Frame(body)
        grid.pack(fill="x", pady=(S(8), 0))
        grid.columnconfigure(1, weight=1)
        locator = app._locator(target)
        mon = app._monitors.get(target)
        shared = mon.shared_hops().get(ttl, 0) if mon is not None else 0
        for i, (label, value) in enumerate(facts(address, hostname,
                                                 locator.where(address, hostname, ttl=ttl), shared)):
            ttk.Label(grid, text=label, style="Muted.TLabel").grid(row=i, column=0, sticky="nw",
                                                                   padx=(0, S(12)), pady=S(2))
            ttk.Label(grid, text=value, wraplength=S(430), justify="left").grid(
                row=i, column=1, sticky="w", pady=S(2))

        ttk.Label(body, text="Routers at this hop in the last 24 hours", style="Strong.TLabel").pack(
            anchor="w", pady=(S(16), S(4)))
        cols = (("router", "Address", 140), ("where", "Location", 130), ("share", "Answered", 70),
                ("avg", "Avg", 50), ("worst", "Worst", 55))
        tree = ttk.Treeview(body, columns=[c[0] for c in cols], show="headings", height=6)
        for key, title, width in cols:
            tree.heading(key, text=title, anchor="w")
            tree.column(key, width=S(width), anchor="w", stretch=key == "where")
        # Location gives way, down to 70 px, before a number is pushed out of
        # view, as text columns do in the other tables: ttk's stretch never
        # takes width back, and an IPv6 router's address needs it.
        self._fit_routers = fit_columns(tree, {"where": (S(130), S(70))})
        tree.pack(fill="both", expand=True)
        seen = self._recent_routers(app, target, ttl)
        # Wide enough for an IPv6 router (up to 39 characters), out of what
        # the window's 600 px of table leave once the other columns have
        # theirs, Location at its narrowest. Linux's default font is wider
        # than Segoe UI: a whole address needed 314 px there, and beside a
        # 130 px Location there were 304 (CI, 2026-12).
        others = sum(S(70) if key == "where" else S(w) for key, _t, w in cols if key != "router")
        tree.column("router", width=address_width(tree, look.font(), [r.addr for r in seen],
                                                   S(140), S(600) - others - S(4), S(16)))
        if not seen:
            tree.insert("", "end", values=("Nothing recorded yet (or history is off).", "", "", "", ""))
        total = sum(r.recv for r in seen) or 1
        for r in seen:
            if app.lookup_var.get():        # off: only the Map asks about routers
                app.geo.request(r.addr)
            tree.insert("", "end", values=(r.addr, locator.where(r.addr, r.name, r.rtt_min).text,
                                           f"{r.recv / total * 100:.0f}%", fmt_ms(r.avg),
                                           fmt_ms(r.rtt_max)))
        ttk.Button(body, text="Close", command=self.destroy).pack(anchor="e", pady=(S(12), 0))
        self.bind("<Escape>", lambda _e: self.destroy())

    @staticmethod
    def _recent_routers(app, target: str, ttl: int) -> list:
        # No recorder.flush() first: this runs on the window's thread, and a
        # busy writer kept Details from opening for up to 2 s (2026-11
        # review). It reads minute summaries, which reach the file only once
        # their minute is over, so a flush added at most a few seconds' worth.
        reader = history.Reader()
        try:
            now = time.time()
            for hop in investigate.hops(reader, target, now - 86400, now):
                if hop.ttl == ttl:
                    return hop.routers
            return []
        except Exception:
            return []
        finally:
            reader.close()
