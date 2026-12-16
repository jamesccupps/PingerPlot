"""The Settings page's Recording section: whether the history is kept, what
goes into it and for how long, where it is and how big, and clearing it.

Recording is on by default and needs no setup; everything here is for
changing what it keeps. The "what to record" switches sit behind a
"Choose…" button, as advanced settings: the defaults record everything.
"""
from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Dict, Optional

from . import history
from .gui_widgets import section, setting_row

_SIZE_REFRESH_MS = 10_000


class RecordingVars:
    """Tk variables for the ``recording`` section of settings.json."""

    def __init__(self, master, saved) -> None:
        self.vars: Dict[str, tk.Variable] = {}
        for key, value in history.normalize(saved).items():
            if isinstance(value, bool):
                self.vars[key] = tk.BooleanVar(master=master, value=value)
            else:
                self.vars[key] = tk.StringVar(master=master, value=str(value))

    def __getitem__(self, key: str) -> tk.Variable:
        return self.vars[key]

    def options(self) -> dict:
        """The options as the recorder takes them. A number field holding
        something else ("7.5", "", a typo) falls back to its default rather
        than raising: the field is validated by being normalised."""
        raw = {}
        for key, var in self.vars.items():
            value = var.get()
            if isinstance(value, str):
                try:
                    value = int(float(value.strip()))
                except (ValueError, OverflowError):
                    pass
            raw[key] = value
        return history.normalize(raw)


def open_folder(path) -> None:
    """Show ``path`` in the system's file manager, creating it if need be."""
    path = os.fspath(path)
    try:
        os.makedirs(path, exist_ok=True)
        if sys.platform == "win32":
            os.startfile(path)                        # type: ignore[attr-defined]
        else:
            subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", path])
    except OSError as exc:
        messagebox.showerror("Can't open the folder", f"{path}\n\n{exc}")


def _fmt_size(n: int) -> str:
    if n < 1024 * 1024:
        return f"{n / 1024:.0f} KB"
    if n < 1024 ** 3:
        return f"{n / 1024 ** 2:.0f} MB"
    return f"{n / 1024 ** 3:.1f} GB"


_KINDS = (("probes", "probes", "probe_days"), ("minutes", "minute summaries", "summary_days"),
          ("hours", "hourly summaries", "hour_days"), ("events", "events", "event_days"))


def describe_storage(used: int, extent: Optional[dict], options: dict, now: float) -> str:
    """The line under "Stored in": the size on disk, how far back each kind
    of data really goes, and whether the size limit is deleting any sooner
    than the days set for it. Settings showed 7 days of probes while the
    default 1 GB held 2.5 days of 25 targets' (2026-12 review, B3)."""
    if not used:
        return "Nothing recorded yet"
    text = f"Using {_fmt_size(used)}."
    if not extent:
        return text
    back, capped = [], []
    for table, label, days in _KINDS:
        if table not in extent:
            continue
        oldest, cut = extent[table]["oldest"], extent[table]["capped"]
        if oldest is None:
            continue
        back.append(f"{label} {history.age_text(now - oldest)}")
        # An hour's slack: the hourly clean-up lets the oldest run that far past its days.
        if cut is not None and now - oldest < options[days] * 86400 - 3600:
            capped.append(label)
    if back:
        text += " Goes back: " + ", ".join(back) + "."
    if capped:
        text += (f" The size limit is deleting {' and '.join(capped)} sooner than the days set "
                 f"above: raise it to keep more.")
    return text


def build_section(parent, look, app) -> None:
    """The Recording card. ``app`` provides ``recording`` (RecordingVars),
    ``recorder`` and ``clear_history()``."""
    S = look.S
    rv: RecordingVars = app.recording

    def switch(var):
        return lambda row: ttk.Checkbutton(row, variable=var, style="Card.Switch.TCheckbutton")

    def spin(var, lo, hi, step=1):
        return lambda row: ttk.Spinbox(row, from_=lo, to=hi, increment=step, width=7,
                                       textvariable=var, style="Card.TSpinbox")

    card = section(parent, look, "Recording")
    setting_row(card, look, "Record history",
                "Everything each target measures goes into a database on this computer: every "
                "probe and the router that answered it, per-minute summaries for each hop, alerts, "
                "reroutes and DNS moves. Nothing is sent anywhere.",
                switch(rv["enabled"]), first=True)
    setting_row(card, look, "Keep every probe for (days)",
                "The full detail. About 25 MB a day for a 15-hop target probed every 2.5 s.",
                spin(rv["probe_days"], 1, 365))
    setting_row(card, look, "Keep minute summaries for (days)",
                "Loss, latency and jitter for each hop and router, minute by minute.",
                spin(rv["summary_days"], 1, 3650))
    setting_row(card, look, "Keep hourly summaries for (days)",
                "The same, an hour at a time, made from the minute summaries: a year of a target "
                "takes tens of MB, and History reads ranges of a month or more from them.",
                spin(rv["hour_days"], 1, 3650))
    setting_row(card, look, "Keep events and routes for (days)", "",
                spin(rv["event_days"], 1, 3650))
    setting_row(card, look, "Size limit (MB)",
                "Past it, the oldest of whichever kind takes the most room is deleted first: "
                "probes, until the minute summaries take as much. \"Stored in\" below says how "
                "far back each kind really goes.",
                spin(rv["max_mb"], 50, 100_000, 50))

    # Advanced: what to record, behind a button so the defaults (everything)
    # need no reading.
    advanced = ttk.Frame(card, style="Card.TFrame")
    shown = {"open": False}

    def toggle(button):
        shown["open"] = not shown["open"]
        if shown["open"]:
            advanced.pack(side="top", fill="x", after=choose_row)
            button.configure(text="Hide")
        else:
            advanced.pack_forget()
            button.configure(text="Choose…")

    def choose(row):
        b = ttk.Button(row, text="Choose…", style="Card.TButton")
        b.configure(command=lambda: toggle(b))
        return b
    choose_row = setting_row(card, look, "What to record",
                             "Everything, unless you choose otherwise.", choose)
    setting_row(advanced, look, "Every probe",
                "Off keeps only the minute summaries: far less space, the same picture at "
                "one-minute resolution.", switch(rv["probes"]))
    setting_row(advanced, look, "Minute summaries", "", switch(rv["summaries"]))
    setting_row(advanced, look, "Events", "Alerts, reroutes, DNS moves, warnings and notes.",
                switch(rv["events"]))
    setting_row(advanced, look, "Routes", "Which route each target was on, and when.",
                switch(rv["routes"]))

    folder = history.default_dir()

    def storage(row):
        box = ttk.Frame(row, style="Card.TFrame")
        ttk.Button(box, text="Open folder", style="Card.TButton",
                   command=lambda: open_folder(folder)).pack(side="left")
        ttk.Button(box, text="Clear history…", style="Card.TButton",
                   command=app.clear_history).pack(side="left", padx=(S(6), 0))
        return box
    where = setting_row(card, look, "Stored in", str(folder), storage)
    size = ttk.Label(where, text="", style="Card.Muted.TLabel", wraplength=S(460), justify="left")
    size.grid(row=2, column=0, sticky="w", pady=(S(2), 0))
    state = {"used": 0, "extent": None, "reading": False}

    def show():
        size.configure(text=describe_storage(state["used"], state["extent"],
                                             rv.options(), time.time()))

    def read_extent():
        # Off the window's thread: the file may be busy with the other program's clean-up.
        reader = history.Reader(folder)
        try:
            extent = reader.extent()
        except Exception:  # a locked or damaged file: the size alone, as before
            extent = None
        finally:
            reader.close()

        def done():
            state["extent"], state["reading"] = extent, False
            try:
                show()
            except tk.TclError:
                pass
        app._post(done)

    def refresh():
        try:
            if not size.winfo_exists():
                return
        except tk.TclError:
            return
        state["used"] = history.disk_bytes(folder)
        show()
        if state["used"] and not state["reading"] and size.winfo_viewable():
            state["reading"] = True
            threading.Thread(target=read_extent, name="history-extent", daemon=True).start()
        size.after(_SIZE_REFRESH_MS, refresh)
    refresh()


def clear_history(app) -> None:
    """Ask, then delete everything recorded. Running targets carry on."""
    if not messagebox.askyesno(
            "Clear history",
            "Delete everything PingerPlot has recorded, for every target?\n\n"
            "This can't be undone. Targets that are running carry on recording.",
            icon="warning", default="no", parent=app.root):
        return
    rec = app.recorder
    if rec is not None:
        rec.clear()
        return
    # Recording is off, but the user still wants the old history gone.
    temp = history.Recorder(program="gui").start()
    temp.clear()
    threading.Thread(target=temp.close, name="history-clear", daemon=True).start()
