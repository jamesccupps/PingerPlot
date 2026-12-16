"""The PingerPlot window: a header with the overall state, the targets on the
left as cards, the selected target on the right (its hops and their graph, a
timeline of every hop, a map, its events), and a Settings page.

Pure standard library. The window never touches monitor internals: it polls
the snapshot accessors on a timer and renders immutable copies, so there are no
cross-thread Tk calls. Canvases are redrawn only while visible and only when
their data changed. Drawing lives in gui_charts, small widgets in gui_widgets,
the option forms in gui_settings.
"""
from __future__ import annotations

import csv
import datetime
import ipaddress
import json
import os
import queue
import re
import sys
import threading
import time
import tkinter as tk
import urllib.parse
import webbrowser
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Dict, List, Optional, Tuple

from . import __version__, appicon, compare as cmpmod, errorlog, geoip, history, icmp, settings
from . import theme as themes, tkthreads, tray as traymod, updater, winplatform, xdg
from . import gui_hopinfo, gui_recording, headless, investigate, locating, trouble
from .gui_charts import (BAD_MS, WARN_MS, Ink, clock, draw_graph, draw_map, draw_timeline, fmt_ms,
                         fmt_span, row_tag)
from .gui_history import HistoryPage
from .gui_settings import (REPO_URL, EditTargetDialog, OptionVars, SettingsPage, clean_label,
                           full_log_path)
from .gui_updates import Updates
from .gui_widgets import (Nav, ScrollFrame, TargetCard, WheelScroll, bind_context_menu, fit_columns,
                          side_scroll)
from .model import DEFAULT_HISTORY, HopView, csv_safe, draw_version, mos, mos_label
from . import monitor
from .monitor import Monitor

__all__ = ["App", "main", "BAD_MS", "WARN_MS", "COLORS"]

REFRESH_MS = 700
MAX_EVENT_ROWS = 1000      # the Events view keeps what the monitor keeps

# The drawing code's colours, under the keys it has always read. They come
# from the theme engine (theme.legacy_colours) and are replaced in place on
# every theme change, so draw code that reads COLORS at call time follows.
COLORS: Dict[str, str] = {}

ADDRESS_WIDTH = 118        # holds an IPv4 address; _fit_address widens it for IPv6

# Only Hostname stretches (and shrinks): the numbers keep their width, so all
# ten columns fit the detail pane at the window's minimum size. Worst and
# Jitter were 56 px; 50 holds their headings and values, and the 12 px went
# to Median and 95th.
COLUMNS = [
    ("ttl", "Hop", 44, "center"),
    ("address", "Address", ADDRESS_WIDTH, "w"),
    ("hostname", "Hostname", 170, "w"),
    ("place", "Location", 120, "w"),
    ("network", "Network", 175, "w"),
    ("loss", "Loss", 52, "e"),
    ("sent", "Sent", 50, "e"),
    ("cur", "Last", 50, "e"),
    ("avg", "Avg", 50, "e"),
    ("p50", "Median", 50, "e"),
    ("p95", "95th", 42, "e"),
    ("best", "Best", 50, "e"),
    ("worst", "Worst", 50, "e"),
    ("jitter", "Jitter", 50, "e"),
]

# The text columns share whatever width the table has, down to these
# minimums, and shorten their text first: the numbers to their right must
# never be pushed out of sight (Location and Network made the table wider
# than the pane at the default window size, and Best to Jitter vanished).
TEXT_MIN = {"hostname": 80, "place": 70, "network": 70}

_ms = fmt_ms


def _csv_num(v: Optional[float]) -> str:
    return "" if v is None else f"{v:.1f}"


_SHORT_REASONS = (("Cannot resolve", "Name not found"), ("No route", "No network route"),
                  ("No reply", "Nothing answers"), ("Source IP", "Source address not on this PC"))


def _short_reason(status: str) -> str:
    """Why a target can't start, short enough for its card. The full
    sentence is in the status line and in Events."""
    for start, short in _SHORT_REASONS:
        if status.startswith(start):
            return short
    return status.split(". ", 1)[0].rstrip(".")


ADD_HINT = "A host name or IP address. Ctrl+N comes back here."
TCP_OFFER = "This host doesn't answer pings. Check it with TCP port 443 instead?"
TCP_OFFER_MORE = "Only the destination is probed then, not each hop on the way."
NOT_A_HOST = ("That isn't a host name or IP address. Type a name like example.net or an address "
              "like 192.0.2.1.")
# What a host name is made of: letters and digits in any script (an
# internationalized name), "-", and "_" (service and Windows machine names).
_HOST = re.compile(r"[\w-]+(\.[\w-]+)*\.?")


def target_from(text: str) -> Tuple[str, str]:
    """What the Add box's text names: ``(host, "")``, or ``("", why not)``.

    Whatever is pasted, the host is what gets probed: out of a URL
    (``https://example.net/status`` used to become a card that said "Cannot
    resolve"), without a ``:port`` or a path, and in lower case, so
    ``Example.net`` beside ``example.net`` isn't the same host probed twice.
    Each typo stayed in History's target list for up to a year. The reason
    never repeats the text: a pasted URL can carry a password or a token."""
    text = text.strip()
    if not text:
        return "", "Type a host name or IP address first."
    if "://" in text:
        try:
            host = urllib.parse.urlsplit(text).hostname or ""
        except ValueError:
            return "", NOT_A_HOST
    else:
        host = re.split(r"[/?#]", text, maxsplit=1)[0]
        name, colon, port = host.rpartition(":")
        if colon and port.isdigit() and ":" not in name:
            host = name
    host = host.strip()
    if ":" in host:
        return _ipv6_from(host)
    host = host.lower()
    if (len(host) > 253 or not _HOST.fullmatch(host) or max(map(len, host.split("."))) > 63
            or not any(c.isalnum() for c in host)):
        return "", NOT_A_HOST
    return host, ""


def _ipv6_from(host: str) -> Tuple[str, str]:
    """An IPv6 address out of what target_from found: bare, or in brackets
    with or without a port, written the one way (compressed, lower case),
    its zone as typed. One that only carries an IPv4 address
    (::ffff:192.0.2.1) is that IPv4 address."""
    if host.startswith("["):
        inside, bracket, rest = host[1:].partition("]")
        if not bracket or (rest and not (rest[:1] == ":" and rest[1:].isdigit())):
            return "", NOT_A_HOST
        host = inside
    base, pct, zone = host.partition("%")
    try:
        addr = ipaddress.IPv6Address(base)
    except ValueError:
        return "", NOT_A_HOST
    if pct and not zone:
        return "", NOT_A_HOST
    if addr.ipv4_mapped is not None:
        return str(addr.ipv4_mapped), ""
    return addr.compressed + (f"%{zone}" if zone else ""), ""


def _name_some(names: List[str], room: int = 110) -> str:
    """``names`` as "a, b, c and 22 more": as many as fit ``room``
    characters, the first always."""
    shown = names[:1]
    for name in names[1:]:
        if len(", ".join(shown + [name])) > room:
            break
        shown.append(name)
    more = len(names) - len(shown)
    return ", ".join(shown) + (f" and {more} more" if more else "")


def gathered_note(notes: Dict[str, Tuple[str, str]]) -> Tuple[str, str, str]:
    """One notification for the alerts and all-clears that came together:
    ``(title, text, the target a click opens)``. ``notes`` is each target's
    latest ``(kind, text)``, in the order they first had news. One target
    alone reads as it always has; several are counted and named, and the
    click opens the first that is alerting."""
    if len(notes) == 1:
        (name, (kind, text)), = notes.items()
        return f"{name}: {'alert' if kind == 'alert' else 'back to normal'}", text, name
    alerting = [n for n, (kind, _t) in notes.items() if kind == "alert"]
    cleared = [n for n in notes if n not in alerting]
    if not cleared:
        return f"{len(alerting)} targets alerting", _name_some(alerting, 220), alerting[0]
    if not alerting:
        return f"{len(cleared)} targets back to normal", _name_some(cleared, 220), cleared[0]
    return (f"{len(alerting)} alerting, {len(cleared)} back to normal",
            f"Alerting: {_name_some(alerting)}. Back to normal: {_name_some(cleared)}.", alerting[0])


def _report_time(t: float, since: Optional[float] = None) -> str:
    """A date and time for a report; the time alone when ``since`` was the
    same day."""
    try:
        same_day = since is not None and time.localtime(t)[:3] == time.localtime(since)[:3]
        return time.strftime("%H:%M:%S" if same_day else "%Y-%m-%d %H:%M:%S", time.localtime(t))
    except (OverflowError, OSError, ValueError):
        return "?"


def report_text(name: str, mon: Monitor, verdict: str, state: str = "",
                now: Optional[float] = None) -> str:
    """One target as plain text, ready to paste into a ticket to an ISP: when
    it was copied and what the numbers cover, the headless runner's
    mtr-style table, whether the destination answers, and where the trouble
    is as the Map says (``verdict``). ``state``: "Stopped", "Paused" or the
    like, for numbers that don't run up to now. Nothing the table doesn't
    show: no other target, log path or webhook."""
    now = time.time() if now is None else now
    stamp = datetime.datetime.fromtimestamp(now).astimezone().isoformat(sep=" ", timespec="seconds")
    lines = [f"PingerPlot {__version__} report on {name}, copied {stamp}"]
    info = mon.run_summary()
    start, end = info["window_start"], info["window_end"]
    if start and end:
        lines.append(f"Covers up to {info['samples']} probes a hop, sent {_report_time(start)} "
                     f"to {_report_time(end, start)} ({fmt_span(end - start)}).")
    if state:
        lines.append(f"{state}.")
    if mon.final_hop_only:
        lines.append("Destination only: the route isn't traced, so hop 1 is the destination.")
    table = headless.format_report(name, mon)
    while table and not table[0]:
        table = table[1:]
    lines += [""] + table + [""]
    if mon.reached_target:
        lines.append("The destination answers.")
    elif mon.final_hop_only:
        lines.append("The destination doesn't answer.")
    else:
        lines.append("The destination doesn't answer: the last row is the last router that does.")
    if verdict:
        lines.append(verdict)
    return "\n".join(lines) + "\n"



def write_session(path: str, data: dict) -> None:
    """Save a session to ``path`` whole or not at all: written to
    ``path.tmp``, then renamed into place. The .tmp is opened as the other
    saves are (settings.open_temp): never through a link planted under that
    name, which a copy run as administrator would otherwise follow, and the
    rename would leave the session file itself a link. LinkRefused is an
    OSError, reported like any failed save."""
    tmp = path + ".tmp"
    fd = settings.open_temp(Path(tmp))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise

class App:
    # Alerts and all-clears this close together share one notification: an
    # ISP fault trips every target within a round or two of each other.
    NOTIFY_GATHER_S = 3.0

    def __init__(self, root: tk.Tk, use_tray: bool = False, start_minimized: bool = False,
                 resume: bool = False) -> None:
        tkthreads.install()     # before the first Variable or image: see tkthreads
        self.root = root
        self.tray: Optional[traymod.TrayIcon] = None
        self._desktop_notifier = None                # notify-send, where there's no tray (Linux)
        self._tray_state = None
        self._ui_jobs: "queue.SimpleQueue" = queue.SimpleQueue()
        self._notify_seq: Dict[str, int] = {}   # per target: newest event already notified
        self._notes: Dict[str, Tuple[str, str]] = {}   # per target: news not yet notified
        self._notes_due = 0.0                   # monotonic: when to send them, as one
        self._monitors: "dict[str, Monitor]" = {}   # target name -> its Monitor
        self._active: Optional[str] = None           # which one the detail shows
        self._empty = Monitor()                      # placeholder when nothing selected
        self._loaded: "set[str]" = set()             # offline sessions, not live targets
        # Each target's label ("Front office router"), shown on its card;
        # the target itself is what's probed and what History lists.
        self._target_labels: Dict[str, str] = {}
        # Where routers are and whose network: looked up while monitoring
        # (Settings -> Look up where routers are), answers kept a month.
        self.geo = geoip.GeoResolver(settings.config_dir() / geoip.CACHE_NAME)
        self._geo_started = False
        self._geo_fed = 0.0
        self._anchors_at, self._anchors = -1e9, []    # see _locator
        self._shared_at, self._shared = -1e9, ([], 0)  # see _shared_trouble
        # Earlier routes for the map, per target: (loaded at, [[(addr, name), ...], ...]).
        self._past_routes: Dict[str, tuple] = {}
        self._past_loading: set = set()
        self._selected_ttl: Optional[int] = None    # hop currently graphed
        self._last_ttl: Optional[int] = None         # destination hop, per refresh
        self._pinned = False                         # True once the user picks a row
        self._last_event_seq = -1
        self._draw_ver = None                        # what the visible canvas last showed
        self._note_until = 0.0
        self._events_day = None                      # the day the Events list's times were written
        self._events_dated = False                   # its Time column is wide enough for a date
        self._cards: Dict[str, TargetCard] = {}
        self._card_order: List[str] = []             # the cards top to bottom, as shown
        self._stop_all_took: Dict[str, bool] = {}    # what Stop all stopped: name -> was paused
        self._all_buttons = None                     # (Start all shown, Stop all shown)
        self._settings = settings.load()             # persisted UI/engine/alert state
        # Everything every target measures goes to one history database.
        self.recorder = history.open_recorder(self._settings, "gui")

        self.scale = self._init_scaling()
        root.title("PingerPlot")
        self._set_window_icon()
        # Wide enough for the hop table's columns, but never wider than the screen.
        width = min(self.s(1280), root.winfo_screenwidth() - self.s(40))
        root.geometry(f"{width}x{self.s(780)}")
        root.minsize(self.s(900), self.s(560))
        root.protocol("WM_DELETE_WINDOW", self._on_close)

        # "system" (follow Windows), "dark" or "light". Before 1.4 the choice
        # was dark or light and dark was saved by default, so existing users
        # keep the look they had.
        pref = self._settings.get("theme", "system")
        if pref not in themes.THEMES:
            pref = "system"
        self.theme_var = tk.StringVar(value=pref)
        self.resume_var = tk.BooleanVar(value=True)   # resume last targets on launch
        self.keep_tray_var = tk.BooleanVar(value=True)  # closing hides to the tray
        self.notify_var = tk.BooleanVar(value=True)     # a notification per alert
        self.lookup_var = tk.BooleanVar(value=True)     # look up where routers are
        self.alerting_first_var = tk.BooleanVar(value=True)   # alerting targets top the list
        # Start at sign-in: the Run key on Windows, an XDG autostart entry on
        # Linux (same set_autostart/autostart_enabled names in both modules).
        self._autostart = winplatform if winplatform.IS_WINDOWS else (xdg if xdg.IS_LINUX else None)
        self.autostart_var = tk.BooleanVar(
            value=self._autostart.autostart_enabled() if self._autostart else False)
        self.menu_entry_var = tk.BooleanVar(value=xdg.menu_entry_enabled())
        self.target_var = tk.StringVar(value="")
        self._theme_checked = time.monotonic()
        # Before any widget is built: every ttk style comes from here.
        self.look = themes.Theme(root, {"theme": pref})
        self.style = self.look.style
        self._sync_colours()

        # Defaults for new targets (the Settings page edits them).
        self.defaults = OptionVars(root)
        self.interval_var = self.defaults["interval"]
        self.logpath_var = self.defaults["log_path"]
        self.alert_loss_var = self.defaults["alert_loss_pct"]
        self.updates = Updates(self)
        # What the history keeps (the Settings page's Recording section).
        self.recording = gui_recording.RecordingVars(root, self._settings.get("recording"))
        self._recording_job = None

        self._build_header()
        self._build_pages()
        self._recolor_widgets()
        self._apply_saved_settings()     # restore last defaults and app options
        # Elevated, a log path is only one you choose in this session. The
        # settings file is writable by anything running as you unelevated, and
        # a path in it made the elevated app create, append to and (at 25 MB)
        # rename a file wherever that program chose (the 2026-11-05 review, M1).
        self._elevated = winplatform.is_elevated()
        # What the file held, to write back on save: not using the paths left
        # them blank here, and the first save of one session as administrator
        # wiped every saved log path (the 2026-12-16 review, D6).
        self._kept_log_path = None
        self._kept_target_logs: Dict[str, object] = {}
        if self._elevated:
            self._kept_log_path = self._settings.get("log_path")
            saved = self._settings.get("target_options")
            saved = saved if isinstance(saved, dict) else {}
            self._kept_target_logs = {name: opts["log_path"] for name, opts in saved.items()
                                      if isinstance(opts, dict) and opts.get("log_path")}
            self.defaults["log_path"].set("")
        # Saved a second after any change, not only on hide or quit: a Windows
        # Update restart overnight, or a crash, lost every target added or
        # edited since. And when Windows ends the session (Tk's
        # WM_SAVE_YOURSELF), straight away.
        self._save_job = None
        for var in [*self.defaults.vars.values(), self.theme_var, self.resume_var,
                    self.keep_tray_var, self.notify_var, self.alerting_first_var,
                    self.updates.auto_var]:
            var.trace_add("write", lambda *_a: self._save_soon())
        for var in self.recording.vars.values():
            var.trace_add("write", lambda *_a: (self._save_soon(), self._apply_recording_soon()))
        self.lookup_var.trace_add("write",
                                  lambda *_a: (self._save_soon(), self._apply_lookups(switched=True)))
        self._apply_lookups()
        root.protocol("WM_SAVE_YOURSELF", self._session_ending)

        if not icmp.is_available():
            # Say what to do about it. On Linux this is one sysctl away, and
            # "unsupported platform" would send the user looking for a port
            # that already exists.
            messagebox.showerror(
                "ICMP backend unavailable",
                icmp.unavailable_reason() + "\n\n"
                "TCP and UDP probe modes do not use this backend and may still work.",
            )

        if use_tray:
            self._start_tray()
            if self.tray is None:
                self._desktop_notifier = xdg.notifier()
            winplatform.refresh_autostart()     # the folder moved: point the Run key here
            xdg.refresh_entries()               # likewise Linux's menu and autostart entries
        if start_minimized and self.tray is not None:
            self.root.withdraw()                # Start with Windows: straight to the tray
        elif start_minimized:
            self.root.iconify()                 # Linux sign-in: no tray to hide in
        # The last session's targets: when the setting says so, and always
        # after an update, which shouldn't stop anything being monitored.
        self._restore_targets(force=resume)
        self._refresh_once()
        self.root.after(REFRESH_MS, self._refresh)
        self.root.after(50, self._drain_ui)     # work posted from other threads
        self.updates.start()

    @property
    def monitor(self) -> Monitor:
        """The monitor the detail views render: the selected target, or an
        empty one when nothing is selected, so the rendering code needs no
        special case."""
        m = self._monitors.get(self._active) if self._active else None
        return m if m is not None else self._empty

    # --- DPI / HiDPI scaling ----------------------------------------------------
    def _init_scaling(self) -> float:
        """Size Tk's fonts to the real display DPI and return the pixel scale
        (1.0 at 96 dpi). Needs the process to be DPI aware already (see
        winplatform.enable_dpi_awareness), or Windows reports a flat 96 dpi and
        bitmap-stretches the window."""
        try:
            dpi = float(self.root.winfo_fpixels("1i"))
        except tk.TclError:
            dpi = 96.0
        if dpi <= 0:
            dpi = 96.0
        try:
            # Tk 'scaling' is points->pixels; 1 pt is 1/72 in.
            self.root.tk.call("tk", "scaling", dpi / 72.0)
        except tk.TclError:
            pass
        return dpi / 96.0

    def s(self, px: float) -> int:
        """Scale a base-96-dpi pixel measurement to the current display."""
        return int(round(px * self.scale))

    def _set_window_icon(self) -> None:
        """The 'signal ripples' mark in the title bar, taskbar and Alt-Tab, kept
        on self so Tk doesn't garbage-collect it."""
        try:
            self._app_icon = tk.PhotoImage(master=self.root, data=appicon.png_base64(64))
            self.root.iconphoto(True, self._app_icon)
        except tk.TclError:
            pass

    # --- theming ----------------------------------------------------------------
    def _apply_theme(self, name: str) -> None:
        """``name`` is the setting (system, dark or light): redraw every
        element in the palette it resolves to, then the canvases."""
        self.theme_var.set(name)
        self.look.apply({"theme": name})
        self._sync_colours()
        self._recolor_widgets()
        self._draw_ver = None
        self._refresh_once()

    def _sync_colours(self) -> None:
        """Point the drawing code's COLORS at the current palette, and give
        every open window a title bar to match."""
        COLORS.clear()
        COLORS.update(themes.legacy_colours(self.look.c))
        self.theme = "dark" if self.look.dark else "light"
        wins = [self.root] + [w for w in self.root.winfo_children() if isinstance(w, tk.Toplevel)]
        for win in wins:
            if win.winfo_exists():
                self.look.style_window(win)

    def _follow_system_theme(self) -> None:
        """With "Match Windows" ("Match the system" on Linux), notice the
        system switching light/dark. A registry read every few seconds is
        cheaper than it sounds and needs no hidden window to receive the
        broadcast; Linux's portal read is a process, so it's less often."""
        if self.theme_var.get() != "system":
            return
        now = time.monotonic()
        if now - self._theme_checked < winplatform.THEME_POLL_S:
            return
        self._theme_checked = now
        if themes.resolve_dark("system") != self.look.dark:
            self._apply_theme("system")

    def _recolor_widgets(self) -> None:
        """What doesn't follow ttk styles: canvases, row tags, scroll areas."""
        p = COLORS
        self.root.configure(bg=self.look.c["bg"])
        for c in (self.canvas, self.timeline_canvas, self.map_canvas):
            c.configure(bg=p["graph_bg"])
        for t in ("ok", "warn", "bad", "dest"):
            self.tree.tag_configure(t, background=p[t], foreground=p["fg"])
        for kind in ("alert", "clear", "route", "warn"):
            self.events_tree.tag_configure(kind, background=p[f"ev_{kind}"], foreground=p["fg"])
        for sf in (self.cards_scroll, getattr(self, "settings_page", None),
                   getattr(self, "history_page", None)):
            if sf is not None:
                sf.recolor()
        self.header_icon.configure(image=self._header_icon_image())

    def _ink(self) -> Ink:
        return Ink(COLORS, self.look.font, self.s)

    # --- layout -----------------------------------------------------------------
    def _header_icon_image(self) -> tk.PhotoImage:
        self._hdr_img = tk.PhotoImage(master=self.root, data=appicon.png_base64(self.s(30)))
        return self._hdr_img

    def _build_header(self) -> None:
        S = self.s
        head = ttk.Frame(self.root, padding=(S(24), S(16), S(20), S(6)))
        head.pack(side="top", fill="x")
        self.header_icon = ttk.Label(head, image=self._header_icon_image())
        self.header_icon.pack(side="left")
        ttk.Label(head, text="PingerPlot", style="Title.TLabel").pack(side="left", padx=(S(12), 0))
        more = ttk.Button(head, text=self.look.icon("more"), style="Icon.Subtle.TButton",
                          command=lambda: self._header_menu(more))
        more.pack(side="right")
        self.note_label = ttk.Label(head, text="", style="Faint.TLabel")
        self.note_label.pack(side="right", padx=(0, S(14)))
        self.status_text = ttk.Label(head, text="", style="TLabel")
        self.status_text.pack(side="right", padx=(0, S(10)))
        self.status_dot = ttk.Label(head, text="●", style="Dot.TLabel")
        self.status_dot.pack(side="right", padx=(0, S(6)))

        nav_row = ttk.Frame(self.root, padding=(S(24), 0, S(24), 0))
        nav_row.pack(side="top", fill="x")
        self.nav = Nav(nav_row, self.look, [("targets", "Targets"), ("history", "History"),
                                            ("settings", "Settings")], self._show_page)
        self.nav.pack(side="left")
        self.nav.select("targets")
        ttk.Frame(self.root, style="Divider.TFrame", height=1).pack(side="top", fill="x")
        self.updates.build_bar_holder(self.root)

    def _build_pages(self) -> None:
        self.pages = ttk.Frame(self.root)
        self.pages.pack(side="top", fill="both", expand=True)
        self.targets_page = ttk.Frame(self.pages)
        self.targets_page.pack(fill="both", expand=True)
        self.settings_page: Optional[SettingsPage] = None
        self.history_page: Optional[HistoryPage] = None
        S = self.s
        split = ttk.Panedwindow(self.targets_page, orient="horizontal")
        split.pack(fill="both", expand=True)
        left = ttk.Frame(split, padding=(S(20), S(14), S(8), S(14)))
        right = ttk.Frame(split, padding=(S(8), S(10), S(20), S(14)))
        split.add(left, weight=1)
        split.add(right, weight=4)
        self._build_target_list(left)
        self._build_detail(right)
        self.root.bind_all("<Control-n>", lambda _e: self._focus_add())
        for i, view in enumerate(("hops", "timeline", "map", "events"), 1):
            self.root.bind_all(f"<Control-Key-{i}>", lambda _e, v=view: self._shortcut_view(v))
        self.root.bind_all("<Control-comma>", lambda _e: self.nav.select("settings", notify=True))

    def _show_page(self, key: str, target: Optional[str] = None) -> None:
        # The Settings and History pages are built on first use: both are long.
        if key == "settings" and self.settings_page is None:
            self.settings_page = SettingsPage(self.pages, self)
        if key == "history" and self.history_page is None:
            self.history_page = HistoryPage(self.pages, self)
        pages = {"targets": self.targets_page, "settings": self.settings_page,
                 "history": self.history_page}
        for name, page in pages.items():
            if page is not None and name != key:
                page.pack_forget()
        if self.history_page is not None and key != "history":
            self.history_page.hide()
        pages[key].pack(fill="both", expand=True)
        if key == "history":
            self.history_page.show(target or self._active)
        elif key == "targets":
            self._draw_ver = None

    def _show_history(self, name: str) -> None:
        self.nav.select("history")
        self._show_page("history", name)

    def _build_target_list(self, parent: ttk.Frame) -> None:
        S = self.s
        add = ttk.Frame(parent)
        add.pack(side="top", fill="x")
        self.add_entry = ttk.Entry(add, textvariable=self.target_var)
        self.add_entry.pack(side="left", fill="x", expand=True)
        self.add_entry.bind("<Return>", lambda _e: self._start())
        ttk.Button(add, text="Add", style="Accent.TButton", command=self._start).pack(
            side="left", padx=(S(8), 0))
        # The hint, or why the last entry was refused, until the box changes.
        self.add_hint = ttk.Label(parent, text=ADD_HINT, style="Faint.TLabel", justify="left",
                                  wraplength=S(260))
        self.add_hint.pack(side="top", anchor="w", pady=(S(4), 0))
        add.bind("<Configure>", lambda e: self.add_hint.configure(wraplength=max(S(120), e.width)))
        self.target_var.trace_add("write", lambda *_a: self._add_problem(""))

        caption = ttk.Frame(parent)
        caption.pack(side="top", fill="x", pady=(S(16), S(6)))
        self.targets_caption = ttk.Label(caption, text="TARGETS", style="Caps.TLabel")
        self.targets_caption.pack(side="left")
        # Each button is there only while it has something to do, and each
        # keeps its own place: were Start all to appear where Stop all was, a
        # double-click on Stop all would stop every target and start it again.
        both = ttk.Frame(caption)
        both.pack(side="right")
        both.columnconfigure((0, 1), uniform="all")
        self.start_all_btn = ttk.Button(both, text="Start all", style="Subtle.TButton",
                                        command=self._start_all)
        self.start_all_btn.grid(row=0, column=0)
        self.stop_all_btn = ttk.Button(both, text="Stop all", style="Subtle.TButton",
                                       command=self._stop_all)
        self.stop_all_btn.grid(row=0, column=1)

        self.cards_scroll = ScrollFrame(parent, self.look)
        self.cards_scroll.pack(side="top", fill="both", expand=True)
        self.cards_empty = ttk.Label(
            self.cards_scroll.inner, style="Muted.TLabel", wraplength=S(230), justify="left",
            text="Nothing monitored yet. Type a host name or IP address above and press Add: "
                 "8.8.8.8, your gateway, a server you care about.")
        self.cards_empty.pack(side="top", anchor="w", pady=(S(4), 0))

    def _build_detail(self, parent: ttk.Frame) -> None:
        S = self.s
        top = ttk.Frame(parent)
        top.pack(side="top", fill="x")
        top.columnconfigure(0, weight=1)
        self.detail_title = ttk.Label(top, text="", style="Heading.TLabel")
        self.detail_title.grid(row=0, column=0, sticky="w")
        self.detail_status = ttk.Label(top, text="", style="Muted.TLabel")
        self.detail_status.grid(row=1, column=0, sticky="w")
        buttons = ttk.Frame(top)
        buttons.grid(row=0, column=1, rowspan=2, sticky="e")
        self.pause_btn = ttk.Button(buttons, text="Pause", command=self._toggle_pause)
        self.pause_btn.pack(side="left")
        self.stop_btn = ttk.Button(buttons, text="Stop", command=self._toggle_run)
        self.stop_btn.pack(side="left", padx=(S(6), 0))
        self.edit_btn = ttk.Button(buttons, text="Edit settings", command=self._edit_active)
        self.edit_btn.pack(side="left", padx=(S(6), 0))
        # Shown only for a target stopped because it needs Administrator.
        self.elevate_btn = ttk.Button(buttons, text="Restart as administrator",
                                      style="Accent.TButton", command=self._restart_elevated)
        self._elevate_shown = False

        stats = ttk.Frame(parent)
        stats.pack(side="top", fill="x", pady=(S(6), 0))
        self.mos_label_w = ttk.Label(stats, text="", style="Strong.TLabel")
        self.mos_label_w.pack(side="left")
        self.detail_stats = ttk.Label(stats, text="", style="Muted.TLabel")
        self.detail_stats.pack(side="left", padx=(S(10), 0))
        # Straight after the probe count, once the count has stopped growing:
        # how far back those probes go (see _update_covers).
        self.detail_covers = ttk.Label(stats, text="", style="Muted.TLabel")
        self.detail_covers.pack(side="left", padx=(S(4), 0))

        # For a target whose destination never answers pings: check it with
        # TCP to port 443 instead (see _update_tcp_offer).
        self.tcp_offer = ttk.Frame(parent, style="Tile.TFrame", padding=(S(14), S(8)))
        offer_text = ttk.Frame(self.tcp_offer, style="Card.TFrame")
        offer_text.pack(side="left", fill="x", expand=True)
        self.tcp_offer_label = ttk.Label(offer_text, text=TCP_OFFER, style="Card.TLabel",
                                         wraplength=S(480), justify="left")
        self.tcp_offer_label.pack(side="top", anchor="w")
        ttk.Label(offer_text, text=TCP_OFFER_MORE, style="Card.Muted.TLabel", wraplength=S(480),
                  justify="left").pack(side="top", anchor="w")
        self.tcp_offer_no = ttk.Button(self.tcp_offer, text="Not now", style="Card.Subtle.TButton",
                                       command=self._dismiss_tcp_offer)
        self.tcp_offer_no.pack(side="right")
        self.tcp_offer_yes = ttk.Button(self.tcp_offer, text="Check with TCP 443",
                                        style="Card.Accent.TButton", command=self._take_tcp_offer)
        self.tcp_offer_yes.pack(side="right", padx=(S(12), S(6)))

        def wrap(event) -> None:
            for w in offer_text.winfo_children():
                w.configure(wraplength=max(S(160), event.width))
        offer_text.bind("<Configure>", wrap)
        self._tcp_offer_shown = False
        self._tcp_offer_dismissed: set = set()     # targets told "Not now", this session

        self.banner = ttk.Frame(parent, style="Banner.TFrame", padding=(S(14), S(8)))
        self.banner_label = ttk.Label(self.banner, text="", style="Banner.TLabel",
                                      wraplength=S(760), justify="left")
        self.banner_label.pack(side="left", fill="x", expand=True)
        self._banner_shown = False

        nav_row = ttk.Frame(parent)
        nav_row.pack(side="top", fill="x", pady=(S(8), 0))
        self._banner_anchor = nav_row
        self.views: Dict[str, ttk.Frame] = {}
        self.detail_nav = Nav(nav_row, self.look, [("hops", "Hops"), ("timeline", "Timeline"),
                                                   ("map", "Map"), ("events", "Events")],
                              self._show_view)
        self.detail_nav.pack(side="left")
        self.view_host = ttk.Frame(parent)
        self.view_host.pack(side="top", fill="both", expand=True, pady=(S(8), 0))

        self.views["hops"] = self._build_hops_view(self.view_host)
        self.views["timeline"] = self._build_timeline_view(self.view_host)
        self.views["map"] = self._build_map_view(self.view_host)
        self.views["events"] = self._build_events_view(self.view_host)
        self.detail_nav.select("hops")
        self._show_view("hops")

    def _card(self, parent) -> ttk.Frame:
        """A rounded surface for a table or a canvas to sit on."""
        S = self.s
        card = ttk.Frame(parent, style="Tile.TFrame", padding=(S(6), S(6)))
        return card

    def _build_hops_view(self, host) -> ttk.Frame:
        S = self.s
        view = ttk.Frame(host)
        split = ttk.Panedwindow(view, orient="vertical")
        split.pack(fill="both", expand=True)
        table_card = self._card(split)
        graph_card = self._card(split)
        split.add(table_card, weight=3)
        split.add(graph_card, weight=2)

        cols = [c[0] for c in COLUMNS]
        self.tree = ttk.Treeview(table_card, columns=cols, show="headings", selectmode="browse")
        for key, title, width, anchor in COLUMNS:
            self.tree.heading(key, text=title, anchor=anchor if anchor != "center" else "center")
            self.tree.column(key, width=S(width), anchor=anchor, stretch=False,
                             minwidth=S(TEXT_MIN.get(key, width)))
        self._fit_hops = fit_columns(self.tree, {key: (S(width), S(TEXT_MIN[key]))
                                                 for key, _t, width, _a in COLUMNS if key in TEXT_MIN})
        self._address_width = S(ADDRESS_WIDTH)
        self._address_texts: tuple = ()        # (the long addresses, the table's width) fitted to
        self.tree.bind("<ButtonRelease-1>", self._on_user_select)
        self.tree.bind("<KeyRelease-Up>", self._on_user_select)
        self.tree.bind("<KeyRelease-Down>", self._on_user_select)
        # Details and Copy, by the right button (Button-2 on a Mac) and, as
        # they had no keyboard path, by the Menu key, Shift+F10 and Return.
        bind_context_menu(self.tree, self._on_hop_menu, self._on_hop_menu_key)
        for key in ("<Return>", "<KP_Enter>"):
            self.tree.bind(key, self._on_hop_menu_key)
        vsb = ttk.Scrollbar(table_card, orient="vertical", command=self.tree.yview,
                            style="Card.Vertical.TScrollbar")
        self.tree.configure(yscrollcommand=vsb.set)
        vsb.pack(side="right", fill="y")
        self.tree.pack(side="left", fill="both", expand=True)
        side_scroll(self.tree, table_card)

        self.canvas = tk.Canvas(graph_card, highlightthickness=0, bd=0)
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Configure>", lambda _e: self._draw_graph())
        return view

    def _build_timeline_view(self, host) -> ttk.Frame:
        view = ttk.Frame(host)
        self.timeline_header = ttk.Label(view, text="No data yet.", style="Muted.TLabel")
        self.timeline_header.pack(side="top", anchor="w", pady=(0, self.s(6)))
        card = self._card(view)
        card.pack(side="top", fill="both", expand=True)
        self.timeline_canvas = tk.Canvas(card, highlightthickness=0, bd=0)
        tl_vsb = ttk.Scrollbar(card, orient="vertical", command=self.timeline_canvas.yview,
                               style="Card.Vertical.TScrollbar")
        self.timeline_canvas.configure(yscrollcommand=tl_vsb.set)
        tl_vsb.pack(side="right", fill="y")
        self.timeline_canvas.pack(side="left", fill="both", expand=True)
        self.timeline_canvas.bind("<Configure>", lambda _e: self._draw_timeline())
        self._timeline_wheel = WheelScroll(lambda n: self.timeline_canvas.yview_scroll(n, "units"))
        self._timeline_wheel.bind(self.timeline_canvas)
        return view

    def _build_map_view(self, host) -> ttk.Frame:
        view = ttk.Frame(host)
        self.map_header = ttk.Label(
            view, style="Muted.TLabel",
            text="Router locations come from ipwho.is (public router addresses only, never private "
                 "or LAN ones) and from the routers' own names.")
        self.map_header.pack(side="top", anchor="w", pady=(0, self.s(6)))
        # Under the map (packed first so it keeps its room): where on the
        # path the trouble is, by place (trouble.py).
        S = self.s
        box = ttk.Frame(view)
        box.pack(side="bottom", fill="x", pady=(S(8), 0))
        self.trouble_label = ttk.Label(box, text="", style="Strong.TLabel", wraplength=S(900),
                                       justify="left")
        self.trouble_label.pack(side="top", anchor="w")
        tcard = self._card(box)
        tcard.pack(side="top", fill="x", pady=(S(4), 0))
        cols = (("place", "Location", 240, True), ("hops", "Hops", 120, False),
                ("delay", "Delay added", 110, False), ("loss", "Loss starting here", 150, False))
        self.trouble_tree = ttk.Treeview(tcard, columns=[c[0] for c in cols], show="headings", height=4)
        for key, title, width, stretch in cols:
            self.trouble_tree.heading(key, text=title, anchor="w")
            self.trouble_tree.column(key, width=S(width), stretch=stretch, anchor="w")
        self.trouble_tree.pack(fill="x")
        card = self._card(view)
        card.pack(side="top", fill="both", expand=True)
        self.map_canvas = tk.Canvas(card, highlightthickness=0, bd=0)
        self.map_canvas.pack(fill="both", expand=True)
        self.map_canvas.bind("<Configure>", lambda _e: self._draw_map())
        return view

    def _build_events_view(self, host) -> ttk.Frame:
        S = self.s
        view = ttk.Frame(host)
        # Under the list (packed first so it keeps its room): the selected
        # event in full. The Detail column shows one line, and what an alert
        # ends with, where the trouble is, was the part that got cut off.
        full = ttk.Frame(view)
        full.pack(side="bottom", fill="x", pady=(S(8), 0))
        self.event_when = ttk.Label(full, text="", style="Muted.TLabel")
        self.event_when.pack(side="top", anchor="w")
        self.event_text = ttk.Label(full, text="", justify="left", wraplength=S(700))
        self.event_text.pack(side="top", anchor="w")
        full.bind("<Configure>", lambda e: self.event_text.configure(
            wraplength=max(S(200), e.width - S(8))))
        card = self._card(view)
        card.pack(fill="both", expand=True)
        # "at" is each event's time as a number, not shown: Copy writes the
        # date as well, whatever the Time column shows.
        cols = ("time", "type", "detail", "at")
        self.events_tree = ttk.Treeview(card, columns=cols, displaycolumns=cols[:3], show="headings")
        for key, title, width, stretch in (("time", "Time", 90, False), ("type", "Type", 80, False),
                                           ("detail", "Detail", 600, True)):
            self.events_tree.heading(key, text=title, anchor="w")
            self.events_tree.column(key, width=S(width), stretch=stretch, anchor="w")
        ev_vsb = ttk.Scrollbar(card, orient="vertical", command=self.events_tree.yview,
                               style="Card.Vertical.TScrollbar")
        self.events_tree.configure(yscrollcommand=ev_vsb.set)
        ev_vsb.pack(side="right", fill="y")
        self.events_tree.pack(side="left", fill="both", expand=True)
        self.events_tree.bind("<<TreeviewSelect>>", lambda _e: self._show_event())
        # <<Copy>> is Ctrl+C (and Ctrl+Insert; Command-C on a Mac).
        self.events_tree.bind("<<Copy>>", lambda _e: self._copy_events())
        bind_context_menu(self.events_tree, self._on_event_menu, self._on_event_menu_key)
        self._show_event()
        return view

    def _show_view(self, key: str) -> None:
        for k, v in self.views.items():
            if k == key:
                v.pack(fill="both", expand=True)
            else:
                v.pack_forget()
        self._draw_ver = None
        self._draw_active_view()

    def build_app_settings(self, card) -> None:
        """The Settings page's rows for running in the background."""
        from .gui_widgets import setting_row

        def switch(var, command=None, enabled=True):
            def make(parent):
                cb = ttk.Checkbutton(parent, variable=var, style="Card.Switch.TCheckbutton",
                                     command=command)
                if not enabled:
                    cb.state(["disabled"])
                return cb
            return make
        has_tray = self.tray is not None
        if winplatform.IS_WINDOWS:
            setting_row(card, self.look, "Start with Windows",
                        "Starts in the notification area when you sign in, and resumes your targets. "
                        "It runs without administrator rights, so ICMP and TCP to the destination "
                        "work but full TCP/UDP traceroute doesn't: for that, run PingerPlot as "
                        "administrator when you need it.",
                        switch(self.autostart_var, self._toggle_autostart))
            if self._elevated:
                setting_row(card, self.look, "Running as administrator",
                            "Full TCP and UDP traceroute work in this session. To go back, quit "
                            "and open PingerPlot as usual.")
            elif winplatform.can_elevate():
                setting_row(card, self.look, "Run as administrator",
                            "Full TCP and UDP traceroute (every hop, not just the destination) "
                            "need it, to read the replies Windows would otherwise keep to "
                            "itself. Windows asks first; your targets carry on.",
                            lambda row: ttk.Button(row, text="Restart as administrator",
                                                   style="Card.TButton",
                                                   command=self._restart_elevated))
        elif xdg.IS_LINUX:
            setting_row(card, self.look, "Start when you sign in",
                        "Opens PingerPlot minimized when you sign in to your desktop, and resumes "
                        "your targets (an entry in ~/.config/autostart).",
                        switch(self.autostart_var, self._toggle_autostart))
            setting_row(card, self.look, "Show in the applications menu",
                        "Adds PingerPlot, with its icon, to your desktop's applications menu and "
                        "search (an entry in ~/.local/share/applications).",
                        switch(self.menu_entry_var, self._toggle_menu_entry))
        setting_row(card, self.look, "Keep running in the notification area when closed",
                    "Closing the window keeps every target monitored. Quit from the tray icon's "
                    "menu or the ⋯ menu." if has_tray else
                    "Not available here: there's no notification area to keep running in.",
                    switch(self.keep_tray_var, enabled=has_tray))
        notifier = self._notifier()
        if notifier is None:
            about = ("Not available here: install notify-send (libnotify) for notifications."
                     if xdg.IS_LINUX else "Not available here: there's no notification area.")
        elif getattr(notifier, "can_click", True):
            about = "When an alert starts or ends. Click it to open that target."
        else:
            about = "When an alert starts or ends."
        setting_row(card, self.look, "Show a notification for alerts", about,
                    switch(self.notify_var, enabled=notifier is not None))

    def _toggle_autostart(self) -> None:
        if self._autostart is None:
            self.autostart_var.set(False)
            return
        on = bool(self.autostart_var.get())
        if self._autostart.set_autostart(on) and on:
            self.resume_var.set(True)       # starting with nothing to resume is pointless
        self.autostart_var.set(self._autostart.autostart_enabled())

    def _toggle_menu_entry(self) -> None:
        xdg.set_menu_entry(bool(self.menu_entry_var.get()))
        self.menu_entry_var.set(xdg.menu_entry_enabled())

    # --- the notification area ---------------------------------------------------
    def _start_tray(self) -> None:
        if not traymod.AVAILABLE:
            return
        t = traymod.TrayIcon(
            lambda state, size: appicon.png_bytes(size, state), "PingerPlot", self._tray_menu,
            on_open=lambda: self._post(self._show_window),
            on_show=lambda: self._post(self._show_window),
            on_theme=lambda: self._post(self._on_system_theme))
        if t.start():
            self.tray = t

    def _post(self, fn) -> None:
        """Run ``fn`` on Tk's thread. The tray's callbacks come from its own
        thread, and a Tk call from another thread waits for the main loop."""
        self._ui_jobs.put(fn)

    def _drain_ui(self) -> None:
        try:
            while True:
                try:
                    fn = self._ui_jobs.get_nowait()
                except queue.Empty:
                    break
                fn()
        finally:
            self.root.after(50, self._drain_ui)

    def _tray_menu(self) -> list:
        """Built on the tray thread: reads state, never touches Tk."""
        M = traymod.MenuItem
        live = [m for n, m in list(self._monitors.items()) if n not in self._loaded]
        items = [M("Open PingerPlot", lambda: self._post(self._show_window), default=True), M(),
                 M("Start all", lambda: self._post(self._start_all),
                   enabled=any(not m.running for m in live)),
                 M("Stop all", lambda: self._post(self._stop_all),
                   enabled=any(m.running for m in live))]
        if winplatform.IS_WINDOWS:
            items.append(M("Start with Windows", lambda: self._post(self._tray_toggle_autostart),
                           checked=winplatform.autostart_enabled()))
        items += self.updates.tray_items(M)
        if winplatform.can_elevate():
            items.append(M("Restart as administrator", lambda: self._post(self._restart_elevated)))
        items += [M(), M("Quit", lambda: self._post(self._quit))]
        return items

    def _restart_elevated(self) -> None:
        """Start again as administrator (for full TCP/UDP traceroute): save,
        ask Windows to start this copy elevated, and on its way, close. The
        new copy waits for this one to let go of the single-instance lock and
        resumes the same targets."""
        self._save_settings()
        why = winplatform.relaunch_elevated()
        if why:
            messagebox.showwarning("PingerPlot", why, parent=self.root)
            return
        self._quit("closing to restart as administrator")

    def _tray_toggle_autostart(self) -> None:
        self.autostart_var.set(not winplatform.autostart_enabled())
        self._toggle_autostart()

    def _show_window(self) -> None:
        self.root.deiconify()
        if self.root.state() == "iconic":
            self.root.state("normal")
        self.root.lift()
        self.root.focus_force()
        self._draw_ver = None

    def _on_system_theme(self) -> None:
        if self.theme_var.get() == "system":
            self._theme_checked = 0.0
            self._follow_system_theme()

    def _notifier(self):
        """What shows notifications: the tray icon (Windows), notify-send
        (Linux), or nothing."""
        return self.tray if self.tray is not None else self._desktop_notifier

    def _update_tray(self, now: Optional[float] = None) -> None:
        now = time.monotonic() if now is None else now
        live = [(n, m) for n, m in self._monitors.items() if n not in self._loaded]
        if self.tray is not None:
            running = sum(1 for _n, m in live if m.running and not m.paused)
            paused = any(m.running and m.paused for _n, m in live)
            alerting = sum(1 for _n, m in live if m.running and m.active_alerts())
            state = "alert" if alerting else ("normal" if running else "idle")
            tip = "PingerPlot" + (f" · {alerting} alerting" if alerting else "") + (
                f" · monitoring {running}" if running else " · paused" if paused
                else " · not monitoring")
            if (state, tip) != self._tray_state:
                self._tray_state = (state, tip)
                self.tray.set_state(state, tip)
        notifier = self._notifier() if self.notify_var.get() else None
        # Every new event is consumed whether or not it's shown, so turning
        # notifications on later doesn't replay old ones.
        for name, mon in live:
            new, last = mon.events_after(self._notify_seq.get(name, -1))
            self._notify_seq[name] = last
            for e in new:
                if e.kind not in ("alert", "clear"):
                    continue
                if e.kind == "alert" and not winplatform.IS_WINDOWS \
                        and getattr(mon, "alert_sound", False):
                    self.root.bell()        # the engine's beep is Windows' winsound
                if notifier is None:
                    continue
                # Held for a moment and sent as one. A notification each made
                # an ISP fault 25 toasts, and the tray knows only the last
                # one's click, so a click on any of them opened target 25.
                text = e.text.split(": ", 1)[1] if e.kind == "alert" and ": " in e.text else e.text
                self._notes[name] = (e.kind, text)
                self._notes_due = self._notes_due or now + self.NOTIFY_GATHER_S
        if self._notes and (notifier is None or now >= self._notes_due):
            notes, self._notes, self._notes_due = self._notes, {}, 0.0
            if notifier is not None:
                title, text, opens = gathered_note(notes)
                notifier.notify(title, text,
                                on_click=lambda: self._post(lambda: self._open_target(opens)))

    def _open_target(self, name: str) -> None:
        self._show_window()
        self.nav.select("targets", notify=True)
        if name in self._monitors:
            self._select_card(name)

    def report_url(self) -> str:
        """The bug-report form, with the version filled in (an issue form
        takes a field's value from the query string by the field's id)."""
        return f"{REPO_URL}/issues/new?" + urllib.parse.urlencode(
            {"template": "bug_report.yml", "version": __version__})

    # --- defaults and starting ---------------------------------------------------
    def _default_options(self) -> Optional[dict]:
        """start() options from the Settings page, or None (after saying
        why) when a number field doesn't parse."""
        try:
            return self.defaults.to_options()
        except ValueError as exc:
            messagebox.showwarning("Check the settings", str(exc))
            return None

    def _add_problem(self, why: str) -> None:
        """Under the Add box: why an entry was refused, or the hint again."""
        if why:
            self.add_hint.configure(text=why, style="Red.TLabel")
        elif self.add_hint.cget("text") != ADD_HINT:
            self.add_hint.configure(text=ADD_HINT, style="Faint.TLabel")

    def _focus_add(self) -> None:
        self.nav.select("targets", notify=True)
        self.add_entry.focus_set()
        self.add_entry.select_range(0, "end")

    def _save_soon(self) -> None:
        """Save once, a second from now, however many changes come together
        (typing a number in Settings writes its variable on every key)."""
        if self._save_job is not None:
            self.root.after_cancel(self._save_job)
        self._save_job = self.root.after(1000, self._save_now)

    def _save_now(self) -> None:
        self._save_job = None
        self._save_settings()

    def _start(self, target: Optional[str] = None, options: Optional[dict] = None,
               select: bool = True) -> None:
        self._save_soon()
        """Start (or restart) ``target`` -- the Add box by default.

        Without ``options``: a target already in the list that's running is
        just selected; one that's stopped starts again with its own settings;
        a new one gets the Settings page's defaults. With ``options`` (Edit
        settings, a restored session) it (re)starts with exactly those."""
        from_box = target is None
        if from_box:
            target, problem = target_from(self.target_var.get())
            self._add_problem(problem)
            if problem:
                return
            # Already in the list, however it's spelled there (a list from an
            # older version can hold Example.net): that card, not a second
            # one probing the same host.
            target = next((n for n in self._monitors
                           if n not in self._loaded and n.lower() == target), target)
        else:
            target = target.strip()
            if not target:
                return
        mon = self._monitors.get(target)
        if options is None:
            if mon is not None and target not in self._loaded:
                if mon.running:
                    if from_box:
                        self.target_var.set("")
                        self._note(f"{target} is already in the list")
                    self._activate(target)
                    return
                options = mon.start_options()
            else:
                options = self._default_options()
                if options is None:
                    return
        options = dict(options)
        # One log setting, many targets: each gets its own file, or their rows
        # interleave in a CSV that has no target column.
        # text_option, not str(): {"a": 1} from a hand-edited settings.json
        # became a log file called "{'a': 1}" in the working folder; refused,
        # the target falls back to the defaults instead.
        typed = monitor.text_option(options.get("log_path"), "log_path")
        log_path = full_log_path(typed)
        if log_path and not os.path.isabs(typed):
            # Named without a folder: it goes in ours (PingerPlot, in
            # Documents), made on first use. If that fails, the engine says
            # it can't open the log, as for any path it can't write.
            try:
                os.makedirs(os.path.dirname(log_path), exist_ok=True)
            except OSError:
                pass
        options["log_path"] = monitor.per_target_log_path(log_path, target)

        if mon is None:
            mon = Monitor(recorder=self.recorder)
            # Started by Windows at sign-in, the targets are often resumed
            # before the network is up: each tries again by itself instead
            # of staying stopped until someone presses Start on its card.
            mon.auto_retry = True
            self._monitors[target] = mon
        mon.start(target, **options)
        self._notify_seq[target] = -1       # a restart numbers its events from 0 again
        if from_box:
            self.target_var.set("")
        if select:
            self._activate(target)

    def target_label(self, name: str) -> str:
        return self._target_labels.get(name, "")

    def set_target_label(self, name: str, label: str) -> None:
        """Set (or, empty, remove) ``name``'s label. One that only repeats
        the target is no label."""
        label = clean_label(label)
        if label and label.lower() != name.lower():
            self._target_labels[name] = label
        else:
            self._target_labels.pop(name, None)
        self._save_soon()

    def _activate(self, name: Optional[str]) -> None:
        """Show ``name`` in the detail views, from a clean slate."""
        self._active = name
        self._selected_ttl = None
        self._last_ttl = None
        self._pinned = False
        self._last_event_seq = -1
        self._draw_ver = None
        self.tree.delete(*self.tree.get_children())
        self.events_tree.delete(*self.events_tree.get_children())
        self._events_time_width(dated=False)
        self._show_event()
        self._refresh_once()

    def _active_monitor(self) -> Optional[Monitor]:
        return self._monitors.get(self._active) if self._active else None

    def _toggle_pause(self) -> None:
        mon = self._active_monitor()
        if mon is not None and mon.running:
            (mon.resume if mon.paused else mon.pause)()
        self._refresh_once()

    def _toggle_run(self) -> None:
        mon = self._active_monitor()
        if mon is None or self._active in self._loaded:
            return
        if mon.running:
            mon.stop()
            self._refresh_once()
        else:
            self._start(self._active, mon.start_options())

    def _edit_active(self) -> None:
        if self._active and self._active not in self._loaded:
            self._edit_target(self._active)

    def _edit_target(self, name: str) -> None:
        EditTargetDialog(self, name)

    def _stop(self) -> None:
        mon = self._active_monitor()
        if mon is not None:
            mon.stop()

    def _stop_all(self) -> None:
        # Signal every monitor before waiting on any: each stop() can wait up
        # to a reply timeout for a round in flight, and one at a time those
        # waits added up into a frozen window.
        mons = list(self._monitors.values())
        # What Start all puts back. A second Stop all, with nothing left
        # running, mustn't forget it.
        took = {n: bool(m.paused) for n, m in self._monitors.items()
                if n not in self._loaded and m.running}
        if took:
            self._stop_all_took = took
        for mon in mons:
            mon.request_stop()
        for mon in mons:
            mon.stop()
        self._refresh_once()

    def _start_all(self) -> None:
        """Undo Stop all: start exactly the targets it stopped, each as Start
        would (its own settings, a fresh live view), the paused ones paused
        again; targets that were already stopped stay stopped. With nothing
        of Stop all's left to put back, start every stopped target."""
        stopped = [n for n, m in self._monitors.items() if n not in self._loaded and not m.running]
        back = [n for n in stopped if n in self._stop_all_took]
        names = back or stopped
        for name in names:
            mon = self._monitors[name]
            self._start(name, mon.start_options(), select=False)
            if self._stop_all_took.get(name):
                mon.pause()
        self._stop_all_took = {}
        if self._active in names:
            self._activate(self._active)    # its hops and events start over
        else:
            self._refresh_once()

    def _remove_target(self) -> None:
        self._remove_named(self._active)

    def _ask_remove(self, name: str) -> None:
        """Remove, after asking: the target's own settings go with it, and a
        slip of the pointer in the card's menu used to be enough. A saved
        session's card only closes: the file is still there."""
        if name not in self._loaded and not messagebox.askyesno(
                "Remove target",
                f"Remove {name} from the list?\n\n"
                "Its own settings are forgotten. What it has recorded stays in History.",
                parent=self.root):
            return
        self._remove_named(name)

    def _remove_named(self, name: Optional[str]) -> None:
        self._save_soon()
        if not name or name not in self._monitors:
            return
        self._monitors.pop(name).shutdown()
        self._loaded.discard(name)
        self._target_labels.pop(name, None)
        card = self._cards.pop(name, None)
        if card is not None:
            card.destroy()
        if self._active == name:
            self._activate(next(iter(self._monitors), None))
        else:
            self._refresh_once()

    def _select_card(self, name: str) -> None:
        if name != self._active:
            self._activate(name)

    def _step_card(self, name: str, delta: int) -> None:
        """Up or Down in the target list: select the card above or below and
        keep the keyboard on it."""
        names = [n for n in self._card_order if n in self._cards]   # as shown: alerting first
        if name not in names:
            return
        nxt = names[max(0, min(len(names) - 1, names.index(name) + delta))]
        self._select_card(nxt)
        self._update_cards()
        self._cards[nxt].focus_set()

    def _shortcut_view(self, key: str) -> None:
        """Ctrl+1-4: a target's Hops, Timeline, Map or Events view."""
        if self.nav.current != "targets":
            self.nav.select("targets", notify=True)
        self.detail_nav.select(key, notify=True)

    def _on_user_select(self, _event: object) -> None:
        sel = self.tree.selection()
        if sel:
            try:
                self._selected_ttl = int(sel[0])
                self._pinned = True
            except ValueError:
                pass
        self._draw_graph()

    # --- menus --------------------------------------------------------------------
    def _menu(self, parent) -> tk.Menu:
        return tk.Menu(parent, tearoff=0, **self.look.menu_colours())

    def _popup(self, menu: tk.Menu, x: int, y: int) -> None:
        try:
            menu.tk_popup(x, y)
        finally:
            menu.grab_release()

    def _check_for_updates(self) -> None:
        """From the ⋯ menu: check, on the Settings page, where the answer
        shows."""
        self.nav.select("settings", notify=True)
        self.updates.check()

    def _header_menu(self, button) -> None:
        m = self._menu(self.root)
        m.add_command(label="Copy report", command=self._copy_report,
                      state="normal" if self.monitor.snapshot()[0] else "disabled")
        m.add_command(label="Export hops as CSV…", command=self._export)
        m.add_command(label="Save session…", command=self._save_session)
        m.add_command(label="Open a saved session…", command=self._load_session)
        m.add_command(label="Compare with a saved session…", command=self._compare_with_baseline)
        m.add_separator()
        if winplatform.can_elevate():
            m.add_command(label="Restart as administrator", command=self._restart_elevated)
        m.add_command(label="Check for updates", command=self._check_for_updates)
        m.add_command(label="Report a problem…", command=lambda: webbrowser.open(self.report_url()))
        m.add_command(label="Project page", command=lambda: webbrowser.open(REPO_URL))
        m.add_separator()
        m.add_command(label="Quit", command=self._quit)
        self._popup(m, button.winfo_rootx(), button.winfo_rooty() + button.winfo_height())

    def _target_menu(self, name: str, x: int, y: int) -> None:
        if name not in self._monitors:
            return
        self._select_card(name)
        mon = self._monitors[name]
        loaded = name in self._loaded
        m = self._menu(self.root)
        if not loaded:
            m.add_command(label="Edit settings…", command=lambda: self._edit_target(name))
            m.add_command(label="Show history", command=lambda: self._show_history(name))
            m.add_separator()
            if mon.running:
                m.add_command(label="Resume" if mon.paused else "Pause",
                              command=lambda: ((mon.resume if mon.paused else mon.pause)(),
                                               self._refresh_once()))
                m.add_command(label="Stop", command=lambda: (mon.stop(), self._refresh_once()))
            else:
                m.add_command(label="Start", command=lambda: self._start(name, mon.start_options()))
            m.add_separator()
        m.add_command(label="Remove…" if not loaded else "Close", command=lambda: self._ask_remove(name))
        self._popup(m, x, y)

    def _on_hop_menu(self, event) -> None:
        iid = self.tree.identify_row(event.y)
        if not iid:
            return
        self.tree.selection_set(iid)
        self._on_user_select(event)
        self._hop_menu(iid, event.x_root, event.y_root)

    def _on_hop_menu_key(self, _event=None) -> None:
        """From the keyboard: the selected hop's menu, under its row."""
        tree = self.tree
        sel = tree.selection()
        if not sel:
            return
        self._on_user_select(None)
        tree.see(sel[0])
        box = tree.bbox(sel[0])             # empty until the row has been drawn
        x, y = (box[0] + self.s(24), box[1] + box[3]) if box else (self.s(24), self.s(24))
        self._hop_menu(sel[0], tree.winfo_rootx() + x, tree.winfo_rooty() + y)

    def _hop_menu(self, iid: str, x: int, y: int) -> None:
        vals = self.tree.item(iid, "values")
        ip = str(vals[1]) if len(vals) > 1 else ""
        host = str(vals[2]) if len(vals) > 2 else ""
        m = self._menu(self.tree)
        ttl = int(vals[0]) if vals else 0
        if ttl and self._active not in self._loaded:
            m.add_command(label="Details…", command=lambda: self._hop_details(ttl, ip, host))
            m.add_separator()
        if ip and ip != "*":
            m.add_command(label=f"Copy address   {ip}", command=lambda: self._clip(ip))
        if host and host not in ("", "(resolving…)"):
            m.add_command(label=f"Copy hostname   {host}", command=lambda: self._clip(host))
        m.add_command(label="Copy row", command=lambda: self._clip("\t".join(str(v) for v in vals)))
        self._popup(m, x, y)

    # --- the Events list: reading one in full, and Copy ---------------------------
    def _selected_events(self) -> list:
        """The selected rows, top to bottom, as (time, type, text)."""
        tree = self.events_tree
        chosen = set(tree.selection())
        out = []
        for iid in tree.get_children():
            if iid in chosen:
                vals = tree.item(iid, "values")
                out.append((float(vals[3]), str(vals[1]), str(vals[2])))
        return out

    def _show_event(self) -> None:
        """The selected event, whole, under the list (the last one clicked
        when several are selected)."""
        tree = self.events_tree
        sel = tree.selection()
        if not sel:
            self.event_when.configure(text="Select an event to read all of it. Ctrl+C or a right-click "
                                           "copies the selected events.")
            self.event_text.configure(text="")
            return
        iid = tree.focus() if tree.focus() in sel else sel[-1]
        vals = tree.item(iid, "values")
        when = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(vals[3])))
        more = f"  ·  {len(sel)} selected" if len(sel) > 1 else ""
        self.event_when.configure(text=f"{when}  ·  {vals[1]}{more}")
        self.event_text.configure(text=str(vals[2]))

    def _copy_events(self) -> None:
        """The selected events as text, a line each: date and time, type,
        detail, tab-separated like the hop table's Copy row."""
        self._clip("\n".join(
            f"{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(t))}\t{kind}\t{text}"
            for t, kind, text in self._selected_events()))

    def _event_menu(self, x: int, y: int) -> None:
        n = len(self.events_tree.selection())
        if not n:
            return
        m = self._menu(self.events_tree)
        m.add_command(label="Copy" if n == 1 else f"Copy {n} events", command=self._copy_events)
        self._popup(m, x, y)

    def _on_event_menu(self, event) -> None:
        tree = self.events_tree
        iid = tree.identify_row(event.y)
        if not iid:
            return
        if iid not in tree.selection():     # a right-click outside the selection moves it
            tree.selection_set(iid)
            tree.focus(iid)
        self._show_event()
        self._event_menu(event.x_root, event.y_root)

    def _on_event_menu_key(self, _event=None) -> None:
        tree = self.events_tree
        sel = tree.selection()
        if not sel:
            return
        iid = tree.focus() if tree.focus() in sel else sel[-1]
        box = tree.bbox(iid)                # empty when the row is scrolled out of view
        x, y = (box[0] + self.s(24), box[1] + box[3]) if box else (self.s(24), self.s(24))
        self._event_menu(tree.winfo_rootx() + x, tree.winfo_rooty() + y)

    def _clip(self, text: str) -> None:
        if not text:
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self._note("Copied")

    def _note(self, text: str, seconds: float = 5.0) -> None:
        """A passing confirmation in the header (copied, exported, saved)."""
        self.note_label.configure(text=text)
        self._note_until = time.monotonic() + seconds

    def _on_close(self) -> None:
        """The window's close button: to the tray if it's there and wanted,
        otherwise quit."""
        if self.tray is not None and self.keep_tray_var.get():
            self._save_settings()           # a crash later shouldn't cost the target list
            self.root.withdraw()
            if not self._settings.get("told_hidden"):
                self._settings["told_hidden"] = True
                self.tray.notify("PingerPlot is still running",
                                 "Your targets are still being monitored. Quit from this icon's menu.",
                                 on_click=lambda: self._post(self._show_window))
            return
        self._quit()

    def _session_ending(self) -> None:
        """Windows is ending the session (or the X session manager asks):
        the process is about to be stopped without _quit ever running. Save
        the settings and put what the targets have measured on disk, the
        minute in progress too. Not a close: a shutdown can be called off,
        and the targets must still be recording then. The runs this leaves
        open are ended by the next start (history._close_abandoned)."""
        self._save_settings()
        if self.recorder is not None:
            self.recorder.save_now()

    def _quit(self, why: str = "quit") -> None:
        errorlog.note(f"PingerPlot {__version__}: {why}, {len(self._monitors)} target(s) open")
        if self._save_job is not None:
            self.root.after_cancel(self._save_job)
            self._save_job = None
        self._save_settings()
        if self.tray is not None:
            self.tray.stop()
            self.tray = None
        self.geo.stop()
        mons = list(self._monitors.values())
        for mon in mons:
            mon.request_stop()      # all at once, as in _stop_all
        for mon in mons:
            mon.shutdown()
        self._empty.shutdown()
        if self.recorder is not None:
            self.recorder.close()     # after the monitors: their last minutes too
        tkthreads.drain()
        self.root.destroy()

    # --- settings persistence ---------------------------------------------------
    def _apply_saved_settings(self) -> None:
        """The saved defaults and app options, into their controls."""
        s = self._settings
        self.defaults.load_settings(s)
        for var, key in ((self.resume_var, "resume_on_launch"), (self.keep_tray_var, "keep_in_tray"),
                         (self.notify_var, "notify"), (self.lookup_var, "lookup_hops"),
                         (self.alerting_first_var, "alerting_first")):
            if isinstance(s.get(key), bool):
                var.set(s[key])
        self.updates.load(s)

    def _save_settings(self) -> None:
        """Persist the defaults, app options and the target list."""
        data = {"theme": self.theme_var.get(),
                "resume_on_launch": bool(self.resume_var.get()),
                "keep_in_tray": bool(self.keep_tray_var.get()),
                "notify": bool(self.notify_var.get()),
                "lookup_hops": bool(self.lookup_var.get()),
                "alerting_first": bool(self.alerting_first_var.get()),
                "told_hidden": bool(self._settings.get("told_hidden", False))}
        self.defaults.save_settings(data)
        self.updates.save(data)
        data["recording"] = self.recording.options()
        # Live targets only. A loaded session lives in the same dict so the
        # detail views can render it, but its key is "<name> (loaded)" -- not
        # a hostname. Saving it meant _restore_targets called _start() on it
        # next launch, leaving a permanently dead "Cannot resolve" target.
        data["targets"] = [n for n in self._monitors if n not in self._loaded]
        # Each target's own configuration: restoring from the defaults alone
        # gave every target the same values.
        data["target_options"] = {n: m.start_options() for n, m in self._monitors.items()
                                  if n not in self._loaded}
        for name, opts in data["target_options"].items():
            if self._target_labels.get(name):
                opts["label"] = self._target_labels[name]
        if self._elevated:
            # Only written back, never opened: a path set in this session is
            # the one saved, and an empty box here means "not used", not "off".
            if not data.get("log_path") and self._kept_log_path:
                data["log_path"] = self._kept_log_path
            for name, opts in data["target_options"].items():
                if not opts.get("log_path") and name in self._kept_target_logs:
                    opts["log_path"] = self._kept_target_logs[name]
        settings.save(data)

    # --- the history -------------------------------------------------------
    def _apply_recording_soon(self) -> None:
        # Typing "30" into a days box is two changes; open or close nothing
        # until the typing stops.
        if self._recording_job is not None:
            self.root.after_cancel(self._recording_job)
        self._recording_job = self.root.after(800, self._apply_recording)

    def _apply_recording(self) -> None:
        """Make the recorder match the Recording section, live: turning it
        on records running targets from now, off closes their runs."""
        self._recording_job = None
        opts = self.recording.options()
        live = [m for n, m in self._monitors.items() if n not in self._loaded]
        if opts["enabled"]:
            if self.recorder is None:
                self.recorder = history.Recorder(options=opts, program="gui").start()
                for mon in live:
                    mon.set_recorder(self.recorder)
            else:
                self.recorder.set_options(opts)
        elif self.recorder is not None:
            old, self.recorder = self.recorder, None
            for mon in live:
                mon.set_recorder(None)
            # close() waits for the last writes; not on the window's thread.
            threading.Thread(target=old.close, name="history-close", daemon=True).start()

    def clear_history(self) -> None:
        gui_recording.clear_history(self)

    # --- where routers are ----------------------------------------------------
    def _map_showing(self) -> bool:
        """Whether the Map is on screen: its view chosen, the Targets page
        up, the window neither minimized nor in the tray."""
        return bool(self.map_canvas.winfo_viewable())

    def _apply_lookups(self, switched: bool = False) -> None:
        """On: look routers up while monitoring. Off: only the Map asks, and
        only while it's on screen. Run every refresh, so leaving the Map or
        hiding the window stops the worker; it used to run on from the first
        Map visit, sending whatever anything queued. ``switched``: the
        setting just changed, and what was queued under the old one goes."""
        on = bool(self.lookup_var.get())
        if switched and not on:
            self.geo.forget_queued()
        if on or self._map_showing():
            if not self._geo_started:
                self.geo.start()
                self._geo_started = True
        elif self._geo_started:
            self.geo.stop()
            self.geo.forget_queued()        # the next Map asks for what it shows
            self._geo_started = False

    def _feed_lookups(self) -> None:
        """Queue every running target's routers, every few seconds. Each is
        asked about once a month at most (the resolver remembers)."""
        now = time.monotonic()
        if not self.lookup_var.get() or now - self._geo_fed < 5.0:
            return
        self._geo_fed = now
        for name, mon in self._monitors.items():
            if name not in self._loaded:
                for addr in mon.hop_addresses():
                    self.geo.request(addr)

    ANCHORS_EVERY = 10.0      # seconds between rebuilding the live anchors

    def _locator(self, name: Optional[str] = None, views=None) -> locating.Locator:
        """Where the routers of target ``name`` (the active one by default)
        are, checked against every live target's routers placed by name: the
        check needs round trips from this computer at about the same time, so
        a saved session is checked only against its own routers."""
        name = self._active if name is None else name
        if views is None:
            mon = self._monitors.get(name) if name else None
            views = mon.snapshot()[0] if mon is not None else []
        if name in self._loaded:
            found = locating.anchors((v.hostname, v.best_here) for v in views)
        else:
            now = time.monotonic()
            if now - self._anchors_at >= self.ANCHORS_EVERY:
                self._anchors = locating.anchors(
                    r for n, m in self._monitors.items() if n not in self._loaded for r in m.routers())
                self._anchors_at = now
            found = self._anchors
        return locating.Locator(self.geo, found, locating.path_of(views))

    def _hop_details(self, ttl: int, address: str, hostname: str) -> None:
        name = self._active
        if name is None:
            return
        gui_hopinfo.HopDetails(self, name, ttl, address if address != "*" else None,
                               hostname or None)

    def _restore_targets(self, force: bool = False) -> None:
        """If enabled (or ``force``d), re-add and start the last session's
        targets, each with the options it was running with."""
        if not (force or self.resume_var.get()):
            return
        saved = self._settings.get("target_options")
        saved = saved if isinstance(saved, dict) else {}
        for name in self._settings.get("targets", []) or []:
            if not (isinstance(name, str) and name.strip()):
                continue
            opts = saved.get(name)
            if isinstance(opts, dict):
                self.set_target_label(name, opts.get("label"))
                opts = {k: v for k, v in opts.items() if k in monitor.START_OPTION_KEYS
                        and not (self._elevated and k == "log_path")}
            else:
                opts = None              # 1.3.x settings: names only
            try:
                self._start(name, opts)
            except (ValueError, TypeError, OverflowError):
                # A hand-edited or corrupt entry. This runs inside __init__, so
                # raising would stop the app opening at all; the defaults are
                # the 1.3.x behaviour.
                self._start(name, self._default_options())
        self.target_var.set("")
        errorlog.note(f"{len(self._monitors)} target(s) resumed")

    # --- export, sessions, comparison ------------------------------------------
    def _copy_report(self) -> None:
        """The ⋯ menu's Copy report: the selected target as text, for a
        ticket. The headless runner had this table; the window had no way to
        get it."""
        name, mon = self._active, self._active_monitor()
        views = mon.snapshot()[0] if mon is not None else []
        if not views:
            self._note("No hop data to report yet")
            return
        loaded = name in self._loaded
        _rows, verdict = self._where_trouble(views, self._locator(name, views), mon.reached_target)
        state = ("From a saved session" if loaded else "Stopped" if not mon.running
                 else "Paused" if mon.paused else "")
        self._clip(report_text((mon.target_input or name) if loaded else name, mon, verdict, state))
        self._note(f"Copied the report on {name}")

    def _export(self) -> None:
        views, _status, target_ip, target_input = self.monitor.snapshot()
        if not views:
            messagebox.showinfo("Nothing to export", "No hop data yet.")
            return
        path = filedialog.asksaveasfilename(
            title="Export hop statistics", defaultextension=".csv",
            # An IPv6 address's colons aren't allowed in a Windows file name.
            initialfile=f"pingerplot_{target_input or 'route'}.csv".replace(":", "_"),
            filetypes=[("CSV files", "*.csv"), ("All files", "*.*")])
        if not path:
            return
        info = self.monitor.run_summary()
        mode = info["packet_type"].upper()
        if info["packet_type"] != "icmp":
            mode += f":{info['port']}"

        def _iso(t):
            return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(t)) if t else "?"

        ws, we = info["window_start"], info["window_end"]
        window = f"{we - ws:.0f}s ({_iso(ws)} to {_iso(we)})" if ws and we else "?"
        try:
            with open(path, "w", newline="", encoding="utf-8") as fh:
                # Self-documenting header: records exactly how this run was made,
                # so two exports can actually be compared after the fact.
                # Through csv.writer, each line one cell, with the strings a
                # loaded session supplies (untrusted) stripped of line breaks
                # and defanged: a target with a newline and "=WEBSERVICE(...)"
                # in it was a live formula when the export opened in Excel.
                def clean(v) -> str:
                    return csv_safe("".join(" " if c in "\r\n\t\x0b\x0c" else c for c in str(v)))
                w = csv.writer(fh)
                for line in (
                        f"# PingerPlot {info['version']} export - {_iso(time.time())}",
                        f"# target={clean(info['target_input'])} [{clean(info['target_ip'])}]  "
                        f"mode={mode}",
                        f"# interval={info['interval']}s  timeout={info['timeout_ms']}ms  "
                        f"packet_size={info['packet_size']}B  send_delay={info['send_delay_ms']}ms  "
                        f"max_hops={info['max_hops']}  "
                        f"final_hop_only={'yes' if info['final_hop_only'] else 'no'}  "
                        f"dscp={info['dscp']}  source={clean(info['source_ip']) or 'auto'}",
                        f"# samples={info['samples']}  window={window}"):
                    w.writerow([line])
                w.writerow(["hop", "ip", "hostname", "sent", "received", "loss_pct",
                            "current_ms", "avg_ms", "min_ms", "max_ms", "jitter_ms", "status", "mos",
                            "location", "network", "median_ms", "p95_ms"])
                last_ttl = views[-1].ttl
                where = self._locator(views=views)
                for v in views:
                    m = mos(v.avg, v.jitter, v.loss_pct) if v.ttl == last_ttl else None
                    w.writerow([
                        v.ttl, csv_safe(v.address or ""), csv_safe(v.hostname or ""),
                        v.sent, v.received,
                        f"{v.loss_pct:.1f}", _csv_num(v.current), _csv_num(v.avg),
                        _csv_num(v.best), _csv_num(v.worst), _csv_num(v.jitter),
                        icmp.status_text(v.last_status) if v.last_status is not None else "",
                        f"{m:.2f}" if m is not None else "",
                        csv_safe(where.view(v).text),
                        csv_safe(gui_hopinfo.network(v.address, self.geo)),
                        _csv_num(v.p50), _csv_num(v.p95),
                    ])
        except OSError as exc:
            messagebox.showerror("Export failed", str(exc))
            return
        self._note(f"Exported {len(views)} hops")

    def _save_session(self) -> None:
        data = self.monitor.to_dict()
        if not data.get("hops"):
            messagebox.showinfo("Nothing to save", "No hop data yet.")
            return
        path = filedialog.asksaveasfilename(
            title="Save session", defaultextension=".json",
            initialfile=f"pingerplot_{data.get('target_input') or 'session'}.json".replace(":", "_"),
            filetypes=[("PingerPlot session", "*.json"), ("All files", "*.*")])
        if not path:
            return
        try:
            write_session(path, data)
        except OSError as exc:
            messagebox.showerror("Save failed", str(exc))
            return
        self._note(f"Saved session ({len(data['hops'])} hops)")

    def _load_session(self) -> None:
        path = filedialog.askopenfilename(
            title="Open a saved session",
            filetypes=[("PingerPlot session", "*.json"), ("All files", "*.*")])
        if not path:
            return
        try:
            with open(path, "r", encoding="utf-8-sig") as fh:
                data = json.load(fh)
        except (OSError, ValueError) as exc:
            messagebox.showerror("Load failed", str(exc))
            return
        if not isinstance(data, dict) or "hops" not in data:
            messagebox.showerror("Load failed", "Not a PingerPlot session file.")
            return
        name = f"{data.get('target_input') or 'loaded session'} (loaded)"
        # Loaded into a fresh Monitor and only then registered: registering
        # first left an empty "(loaded)" row behind whenever the load raised.
        mon = Monitor()
        try:
            mon.load_dict(data)
        except (ValueError, TypeError) as exc:
            messagebox.showerror("Load failed", f"Could not load that session: {exc}")
            return
        old = self._monitors.get(name)
        if old is not None:
            old.shutdown()
        self._monitors[name] = mon
        self._loaded.add(name)
        self.nav.select("targets", notify=True)
        self._activate(name)

    def _compare_with_baseline(self) -> None:
        """Diff the selected target against a session saved earlier: what says
        whether today's path differs from last Tuesday's."""
        views, _status, _ip, target_input = self.monitor.snapshot()
        if not views:
            messagebox.showinfo("Nothing to compare",
                                "Select a target with data first: there is nothing to compare yet.")
            return
        path = filedialog.askopenfilename(
            title="Choose a saved session to compare against",
            filetypes=[("PingerPlot session", "*.json"), ("All files", "*.*")])
        if not path:
            return
        try:
            with open(path, "r", encoding="utf-8-sig") as fh:
                data = json.load(fh)
        except (OSError, ValueError) as exc:
            messagebox.showerror("Compare failed", str(exc))
            return
        if not isinstance(data, dict):
            messagebox.showerror("Compare failed", "Not a PingerPlot session file.")
            return
        base = cmpmod.stats_from_session(data)
        if not base:
            messagebox.showerror("Compare failed", "That session has no hop data to compare against.")
            return
        base_target = str(data.get("target_input") or os.path.basename(path))
        if base_target and target_input and base_target != target_input:
            # Comparing two different destinations is almost always a mis-click,
            # and the per-hop numbers would be meaningless. Warn, but allow it:
            # the same host is legitimately reachable under two names.
            if not messagebox.askyesno(
                    "Different target",
                    f"The saved session is for '{base_target}' but this target is "
                    f"'{target_input}'.\n\nCompare anyway?"):
                return
        now = cmpmod.stats_from_views(views)
        self._show_comparison(cmpmod.compare(base, now, target=target_input), base_target)

    def _show_comparison(self, cmp_, baseline_label: str) -> None:
        S = self.s
        win = tk.Toplevel(self.root)
        win.title(f"Compare: now and {baseline_label}")
        win.transient(self.root)
        win.geometry(f"{S(920)}x{S(480)}")
        self.look.style_window(win)
        body = ttk.Frame(win, padding=(S(20), S(16)))
        body.pack(fill="both", expand=True)
        ttk.Label(body, text=cmp_.summary(), style="Strong.TLabel").pack(side="top", anchor="w")
        foot = ttk.Frame(body, padding=(0, S(12), 0, 0))
        foot.pack(side="bottom", fill="x")
        ttk.Button(foot, text="Copy as text", command=lambda: self._clip(
            "\n".join(cmpmod.format_comparison(cmp_, baseline_label)))).pack(side="left")
        ttk.Button(foot, text="Close", command=win.destroy).pack(side="right")
        card = self._card(body)
        card.pack(side="top", fill="both", expand=True, pady=(S(10), 0))
        cols = ("ttl", "address", "loss", "d_loss", "avg", "d_avg", "verdict")
        tree = ttk.Treeview(card, columns=cols, show="headings", selectmode="browse")
        # Logical pixels, like the rest: as wide as the longest address (IPv6).
        longest = max((self._text_px(r.address) for r in cmp_.rows if r.address), default=0)
        address_width = max(150, round((longest + S(16)) / self.look.scale))
        for key, title, width, anchor in (
            ("ttl", "Hop", 44, "center"), ("address", "Address", address_width, "w"),
            ("loss", "Loss", 62, "e"), ("d_loss", "Δ Loss", 74, "e"),
            ("avg", "Avg ms", 70, "e"), ("d_avg", "Δ Avg", 74, "e"),
            ("verdict", "Change", 260, "w"),
        ):
            tree.heading(key, text=title)
            tree.column(key, width=S(width), anchor=anchor, stretch=(key == "verdict"))
        for tag in ("bad", "warn", "ok", "dest"):
            tree.tag_configure(tag, background=COLORS[tag], foreground=COLORS["fg"])
        for r in cmp_.rows:
            side = r.now or r.base
            note = r.verdict
            if r.verdict == cmpmod.REROUTED and r.base and r.now:
                note = f"rerouted  {r.base.address} → {r.now.address}"
            tree.insert("", "end", values=(
                r.ttl, r.address or "*",
                "—" if side is None else f"{side.loss_pct:.0f}%",
                "" if r.d_loss is None else f"{r.d_loss:+.0f}%",
                "—" if side is None or side.avg is None else _ms(side.avg),
                "" if r.d_avg is None else f"{r.d_avg:+.1f}",
                note,
            ), tags=(self._verdict_tag(r.verdict),))
        vsb = ttk.Scrollbar(card, orient="vertical", command=tree.yview, style="Card.Vertical.TScrollbar")
        tree.configure(yscrollcommand=vsb.set)
        vsb.pack(side="right", fill="y")
        tree.pack(side="left", fill="both", expand=True)

    @staticmethod
    def _verdict_tag(verdict: str) -> str:
        """Red for a regression, amber for anything that moved, plain for the
        rest - so the eye lands on the hops that got worse."""
        if verdict == cmpmod.WORSE:
            return "bad"
        if verdict in (cmpmod.REROUTED, cmpmod.NEW, cmpmod.GONE):
            return "warn"
        if verdict == cmpmod.BETTER:
            return "dest"
        return "ok"

    # --- refresh loop -------------------------------------------------------------
    def _refresh(self) -> None:
        # Re-arm first-and-always: an exception in one redraw is reported by
        # Tk and must not also end the timer, which froze every target's
        # display while the monitors carried on probing behind it.
        try:
            tkthreads.drain()
            self._refresh_once()
        finally:
            self.root.after(REFRESH_MS, self._refresh)

    def _refresh_once(self) -> None:
        self._follow_system_theme()
        self._update_header()
        self._update_tray()
        self._apply_lookups()   # before the return: in the tray the Map isn't on screen
        if self.root.state() == "withdrawn":
            return              # in the tray: nothing on screen to update
        if self.history_page is not None:
            self.history_page.wake()     # its timer stops while the window is hidden
        self._feed_lookups()
        self._update_cards()
        views, status, target_ip, _target_input = self.monitor.snapshot()
        self._update_detail(views, status, target_ip)
        self._update_covers(views)
        self._update_elevate_button()
        self._update_tcp_offer(views)
        self._update_table(views)
        self._update_events()
        # Redraw the visible canvas only when its data changed since the last
        # tick (probes arrive every `interval`, but we tick faster). Resize and
        # view changes redraw through their own bindings.
        ver = draw_version(self._active, self._active_monitor(), self._selected_ttl,
                           self.theme, self.geo.count())
        if ver != self._draw_ver:
            self._draw_ver = ver
            self._draw_active_view()

    def _state_of(self, name: str, mon: Monitor) -> str:
        if name in self._loaded or not mon.running:
            return "idle"
        if mon.paused:
            return "paused"
        if mon.retrying:
            return "waiting"
        if mon.active_alerts():
            return "alert"
        n, loss, avg, _j, reached = mon.summary()
        if n and not reached:
            # The numbers are the last router's that answers, not the
            # target's: green on them said a host that was down was fine.
            return "silent"
        if n and loss is not None and (loss > 0 or (avg is not None and avg >= BAD_MS)):
            return "warn"
        return "ok"

    def _update_header(self) -> None:
        live = [(n, m) for n, m in self._monitors.items() if n not in self._loaded]
        running = sum(1 for _n, m in live if m.running and not m.paused)
        paused = sum(1 for _n, m in live if m.running and m.paused)
        alerting = sum(1 for _n, m in live if m.running and m.active_alerts())
        c = self.look.c
        if alerting:
            dot, text = c["red"], f"{alerting} alerting  ·  monitoring {running}"
        elif running:
            dot, text = c["green"], f"Monitoring {running} target{'s' if running != 1 else ''}"
        elif paused:
            dot, text = c["text3"], "Paused"
        elif live:
            dot, text = c["text3"], "Stopped"
        else:
            dot, text = c["text3"], "Not monitoring"
        self.status_dot.configure(foreground=dot)
        self.status_text.configure(text=text)
        title = "PingerPlot" + (" (Administrator)" if self._elevated else "") + (
            f" · {alerting} alerting" if alerting else "")
        if self.root.title() != title:
            self.root.title(title)
        if self._note_until and time.monotonic() > self._note_until:
            self.note_label.configure(text="")
            self._note_until = 0.0

    def _update_cards(self) -> None:
        for name in list(self._cards):
            if name not in self._monitors:
                self._cards.pop(name).destroy()
        S = self.s
        alerting = []
        for name, mon in self._monitors.items():
            card = self._cards.get(name)
            if card is None:
                card = TargetCard(self.cards_scroll.inner, self.look, name,
                                  self._select_card, self._target_menu, self._step_card)
                self._cards[name] = card
            state = self._state_of(name, mon)
            if state == "alert":
                alerting.append(name)
            n, loss, avg, jitter, reached = mon.summary()
            if name in self._loaded:
                stats = "Saved session" + (f"  ·  {n} hops" if n else "")
            elif not mon.running:
                stats = "Stopped"
            elif mon.paused:
                stats = "Paused"
            elif mon.retrying:
                stats = _short_reason(mon.retrying) + "  ·  trying again"
            elif not n:
                stats = "Tracing the route…"
            elif not reached:
                stats = (f"No reply from the destination  ·  {n} hop{'s' if n != 1 else ''} answer"
                         if not mon.final_hop_only else "No reply from the destination")
            else:
                score = mos(avg, jitter, loss) if reached else None
                parts = [f"{n} hop{'s' if n != 1 else ''}",
                         f"{loss:.0f}% loss" if loss is not None else "",
                         f"{fmt_ms(avg)} ms" if avg is not None else "no reply",
                         f"MOS {score:.1f}" if score is not None else ""]
                stats = "  ·  ".join(p for p in parts if p)
            label = self._target_labels.get(name, "")
            card.update_card(state, label or name, stats, selected=(name == self._active),
                             under=name if label else "")
        # With 25 targets the one alerting was often below the fold. They
        # go first, each group in the list's own order, so a clear puts a
        # target back where it was.
        order = list(self._cards)
        if self.alerting_first_var.get():
            order = alerting + [n for n in order if n not in alerting]
        if order != self._card_order:
            self._card_order = order
            for name in order:
                self._cards[name].pack_forget()
            for name in order:
                self._cards[name].pack(side="top", fill="x", pady=(0, S(8)))
        live = sum(1 for n in self._monitors if n not in self._loaded)
        self.targets_caption.configure(text=f"TARGETS  ·  {live}" if live else "TARGETS")
        runs = [m.running for n, m in self._monitors.items() if n not in self._loaded]
        shown = (not all(runs), any(runs))
        if shown != self._all_buttons:
            self._all_buttons = shown
            for button, wanted in zip((self.start_all_btn, self.stop_all_btn), shown):
                button.grid() if wanted else button.grid_remove()
        if self._monitors:
            self.cards_empty.pack_forget()
        elif not self.cards_empty.winfo_ismapped():
            self.cards_empty.pack(side="top", anchor="w")

    def _update_elevate_button(self) -> None:
        want = bool(getattr(self.monitor, "needs_admin", False)) and winplatform.can_elevate()
        if want != self._elevate_shown:
            self._elevate_shown = want
            if want:
                self.elevate_btn.pack(side="left", padx=(self.s(6), 0))
            else:
                self.elevate_btn.pack_forget()

    def _update_detail(self, views: List[HopView], status: str, target_ip: Optional[str]) -> None:
        mon = self._active_monitor()
        name = self._active
        loaded = name in self._loaded if name else False
        if mon is None:
            self.detail_title.configure(text="No target selected")
            self.detail_status.configure(text="Add one on the left, or choose one from the list.")
            for b in (self.pause_btn, self.stop_btn, self.edit_btn):
                b.state(["disabled"])
            self.mos_label_w.configure(text="")
            self.detail_stats.configure(text="")
            self._set_banner([])
            return
        shown = name if not target_ip or target_ip == name else f"{name}  ({target_ip})"
        label = self._target_labels.get(name, "")
        self.detail_title.configure(text=f"{label}  ·  {shown}" if label else shown)
        self.detail_status.configure(text=self._describe(mon, status))
        self.pause_btn.configure(text="Resume" if (mon.running and mon.paused) else "Pause")
        self.pause_btn.state(["!disabled"] if (mon.running and not loaded) else ["disabled"])
        self.stop_btn.configure(text="Stop" if mon.running else "Start")
        self.stop_btn.state(["disabled"] if loaded else ["!disabled"])
        self.edit_btn.state(["disabled"] if loaded else ["!disabled"])

        c = self.look.c
        dest = views[-1] if views else None
        score = mos(dest.avg, dest.jitter, dest.loss_pct) if (dest and mon.reached_target) else None
        if score is None:
            self.mos_label_w.configure(text="")
        else:
            colour = c["green"] if score >= 4.0 else c["amber"] if score >= 3.1 else c["red"]
            self.mos_label_w.configure(text=f"MOS {score:.1f} · {mos_label(score)}", foreground=colour)
        if dest is not None and not mon.reached_target and not mon.final_hop_only:
            # The last row is the deepest router that answers. Its numbers
            # under the word "Destination" read as the target's.
            avg = f"  ·  {fmt_ms(dest.avg)} ms average" if dest.avg is not None else ""
            self.detail_stats.configure(
                text=f"The destination isn't answering. Last hop that does: hop {dest.ttl}, "
                     f"{dest.loss_pct:.0f}% loss{avg}")
        elif dest is not None:
            jit = f"  ·  jitter {fmt_ms(dest.jitter)} ms" if dest.jitter is not None else ""
            avg = f"{fmt_ms(dest.avg)} ms average" if dest.avg is not None else "no reply yet"
            self.detail_stats.configure(
                text=f"Destination: {dest.loss_pct:.0f}% loss  ·  {avg}{jit}  ·  {dest.sent} probes")
        else:
            self.detail_stats.configure(text="")
        self._set_banner(mon.active_alerts())

    # The engine's status lines for a target that is working. It writes one a
    # round, so the last is still there after Stop and for up to an interval
    # after Pause or Resume: whether a target runs is read from the monitor.
    _WORKING = ("Monitoring", "Paused")
    _STARTING = ("Resolving", "Tracing route")

    def _update_covers(self, views: List[HopView]) -> None:
        """Say how far back the destination's numbers go, once they no longer
        go back to the start. A hop keeps its last 600 probes: from then on
        "600 probes" stands still and loss, average and jitter cover only the
        most recent 25 minutes or so, which nothing used to say."""
        mon, text = self._active_monitor(), ""
        if mon is not None and views and self._active not in self._loaded \
                and views[-1].sent >= DEFAULT_HISTORY:
            kept = mon.samples_for(views[-1].ttl)
            if kept:
                text = f"(the last {fmt_span(kept[-1].t - kept[0].t)})"
        if self.detail_covers.cget("text") != text:
            self.detail_covers.configure(text=text)

    @staticmethod
    def _describe(mon: Monitor, status: str) -> str:
        """How a monitoring target runs, in one line: "Stopped" for one the
        user stopped, "Paused" first for a paused one. The engine's own
        status for everything else (resolving, tracing, why it stopped
        itself). The engine's monitoring line repeats the name and address
        the title already shows, and the alert count the banner shows."""
        if not mon.running:
            return "Stopped" if status.startswith(App._WORKING + App._STARTING) else status
        if not status.startswith(App._WORKING):
            return status
        proto = mon.packet_type.upper() + (f" port {mon.port}" if mon.packet_type != "icmp" else "")
        parts = [proto, f"every {mon.interval:g} s",
                 "destination only" if mon.final_hop_only
                 else f"{mon.route_len} hop{'s' if mon.route_len != 1 else ''}"]
        if mon.paused:
            parts.insert(0, "Paused")
        if mon.dscp:
            parts.append(f"DSCP {mon.dscp}")
        if mon.source_ip:
            parts.append(f"from {mon.source_ip}")
        if not mon.reached_target:
            parts.append("the destination isn't answering")
        return "  ·  ".join(parts)

    # Probes at the last hop that answers before TCP is offered: by then the
    # search past it for the destination has run, and a reply lost in the
    # first trace hasn't made a target that answers pings look like one
    # that doesn't.
    TCP_OFFER_AFTER = 5

    def _tcp_offer_wanted(self, views: List[HopView]) -> bool:
        """Whether to offer TCP 443 to the selected target: running ICMP
        whose destination has never answered, not told "Not now". A saved
        session can't be restarted, and TCP and UDP targets have chosen."""
        name, mon = self._active, self._active_monitor()
        return (mon is not None and name not in self._loaded
                and name not in self._tcp_offer_dismissed
                and mon.running and not mon.paused and not mon.retrying
                and mon.packet_type == "icmp" and not mon.reached_target
                and bool(views) and views[-1].sent >= self.TCP_OFFER_AFTER)

    def _update_tcp_offer(self, views: List[HopView]) -> None:
        want = self._tcp_offer_wanted(views)
        if want != self._tcp_offer_shown:
            self._tcp_offer_shown = want
            if want:
                self.tcp_offer.pack(side="top", fill="x", pady=(self.s(10), 0),
                                    before=self._banner_anchor)
            else:
                self.tcp_offer.pack_forget()

    def _take_tcp_offer(self) -> None:
        """Restart the selected target in TCP to port 443, destination only
        (no administrator rights needed), with its other settings."""
        name, mon = self._active, self._active_monitor()
        if mon is None or name in self._loaded:
            return
        self._start(name, dict(mon.start_options(), packet_type="tcp", port=443,
                               final_hop_only=True))

    def _dismiss_tcp_offer(self) -> None:
        if self._active:
            self._tcp_offer_dismissed.add(self._active)
        self._update_tcp_offer(self.monitor.snapshot()[0])

    def _set_banner(self, alerts: List[str]) -> None:
        if alerts:
            self.banner_label.configure(text="\n".join(alerts))
            if not self._banner_shown:
                self.banner.pack(side="top", fill="x", pady=(self.s(10), 0), before=self._banner_anchor)
                self._banner_shown = True
        elif self._banner_shown:
            self.banner.pack_forget()
            self._banner_shown = False

    _row_tag = staticmethod(row_tag)

    def _update_table(self, views: List[HopView]) -> None:
        desired = {str(v.ttl) for v in views}
        for iid in self.tree.get_children():
            if iid not in desired:
                self.tree.delete(iid)
        # The last row is the destination's only once it has answered.
        last_ttl = views[-1].ttl if views and self.monitor.reached_target else None
        where = self._locator(views=views)
        for v in views:
            iid = str(v.ttl)
            hostname = v.hostname if v.hostname else ("(resolving…)" if v.address and v.hostname is None else "")
            values = (v.ttl, v.address or "*", hostname,
                      where.view(v).text,
                      gui_hopinfo.network(v.address, self.geo), f"{v.loss_pct:.0f}%", v.sent,
                      _ms(v.current), _ms(v.avg), _ms(v.p50), _ms(v.p95), _ms(v.best), _ms(v.worst),
                      _ms(v.jitter))
            tag = row_tag(v, is_dest=(v.ttl == last_ttl))
            if self.tree.exists(iid):
                self.tree.item(iid, values=values, tags=(tag,))
            else:
                self.tree.insert("", "end", iid=iid, values=values, tags=(tag,))
        self._last_ttl = last_ttl
        self._fit_address({v.address for v in views if v.address})
        if not self._pinned and last_ttl is not None:
            self._selected_ttl = last_ttl
            if self.tree.exists(str(last_ttl)):
                self.tree.selection_set(str(last_ttl))

    def _text_px(self, text: str) -> int:
        """How wide ``text`` is in a table's font, in screen pixels."""
        return int(self.root.tk.call("font", "measure", self.look.font(), text))

    def _fit_address(self, addresses) -> None:
        """The Address column, as wide as the widest address in it: IPv6
        ones run to 39 characters, and the width that holds IPv4's 15 cut
        them off. Measured, each of them: the font is proportional, and the
        longest isn't the widest (ffff is narrower than 8888). The text
        columns give up the room (fit_columns), but never so much that the
        numbers go out of sight: in a window too narrow for that, the
        addresses are cut off as the names are. Back to the IPv4 width when
        they're gone."""
        addresses = frozenset(a for a in addresses if len(a) > 15)
        table = self.tree.winfo_width()
        if (addresses, table) == self._address_texts:
            return
        self._address_texts = (addresses, table)
        base = self.s(ADDRESS_WIDTH)
        need = max([base] + [self._text_px(a) + self.s(16) for a in addresses])
        if need > base:
            others = sum(self.s(TEXT_MIN.get(key, width)) for key, _t, width, _a in COLUMNS
                         if key != "address")
            need = max(base, min(need, table - others - 4))
        if need != self._address_width:
            self._address_width = need
            self.tree.column("address", width=need)
            self._fit_hops()

    def _events_time_width(self, dated: bool) -> None:
        """The Time column: as wide as a time, or a day and a time once the
        list holds an event from another day."""
        if dated != self._events_dated:
            self._events_dated = dated
            self.events_tree.column("time", width=self.s(150 if dated else 90))

    def _update_events(self) -> None:
        new, last = self.monitor.events_after(self._last_event_seq)
        tree = self.events_tree
        # A time alone means today. The list can span days, so an event from
        # another day carries its date, and at midnight the rows already
        # there are written again: yesterday's 14:03:22 isn't today's.
        today = time.localtime()[:3]
        times = []
        if today != self._events_day:
            self._events_day = today
            for iid in tree.get_children():
                times.append(clock(float(tree.set(iid, "at"))))
                tree.set(iid, "time", times[-1])
        for e in new:
            times.append(clock(e.t))
            tag = e.kind if e.kind in ("alert", "clear", "route", "warn") else "info"
            tree.insert("", "end", values=(times[-1], e.kind.title(), e.text, repr(e.t)), tags=(tag,))
        if any(" " in t for t in times):        # "Tue 15 Dec 14:03:22" needs the room
            self._events_time_width(dated=True)
        if new:
            # As many rows as the monitor keeps events. Unbounded, an ECMP hop
            # whose responder alternates each round added a route event per
            # round: about 35,000 rows a day, for a Treeview to carry.
            rows = self.events_tree.get_children()
            if len(rows) > MAX_EVENT_ROWS:
                self.events_tree.delete(*rows[:len(rows) - MAX_EVENT_ROWS])
                self._show_event()      # the selected row may be one that went
            self.events_tree.yview_moveto(1.0)
        self._last_event_seq = last

    # --- drawing (see gui_charts) ------------------------------------------------
    def _draw_active_view(self) -> None:
        if not self.targets_page.winfo_ismapped() and self.settings_page is not None:
            return
        view = self.detail_nav.current
        if view == "hops":
            self._draw_graph()
        elif view == "timeline":
            self._draw_timeline()
        elif view == "map":
            self._draw_map()

    def _draw_graph(self) -> None:
        ttl = self._selected_ttl
        samples = self.monitor.samples_for(ttl) if ttl is not None else []
        draw_graph(self.canvas, self._ink(), ttl, samples)

    def _draw_timeline(self) -> None:
        views, _s, _ip, _in = self.monitor.snapshot()
        caption = draw_timeline(self.timeline_canvas, self._ink(), views, self.monitor.all_samples())
        if caption:
            self.timeline_header.configure(text=caption)

    def _draw_map(self) -> None:
        if self.detail_nav.current != "map":
            return
        self._apply_lookups()          # lookups off: ipwho.is is asked only while the Map shows
        views, _s, _ip, _in = self.monitor.snapshot()
        where = self._locator(views=views)
        caption = draw_map(self.map_canvas, self._ink(), views, self.geo,
                           locator=where, past=self._past_route_points(where))
        if caption:
            self.map_header.configure(text=caption)
        self._fill_trouble(views, where, self.monitor.reached_target)

    def _fill_trouble(self, views, where: Optional[locating.Locator] = None,
                      reached: bool = True) -> None:
        """Rank the places on the path: the delay each adds, and where loss
        that reaches the destination begins. ``reached``: whether the
        destination has answered (the hops end at the last router that did)."""
        tree = self.trouble_tree
        tree.delete(*tree.get_children())
        rows, verdict = self._where_trouble(views, where or self._locator(views=views), reached)
        self.trouble_label.configure(
            text=verdict or "Where the trouble is shows once hops have answered.")
        for r in rows[:8]:
            hops = ", ".join(str(t) for t in r.ttls)
            tree.insert("", "end", values=(
                r.place, f"hop{'s' if len(r.ttls) > 1 else ''} {hops}",
                f"+{r.delay_added:.0f} ms" if r.delay_added >= 0.5 else "",
                f"{r.loss_starts:.0f}%" if r.loss_starts >= 0.5 else ""))

    def _where_trouble(self, views, where: locating.Locator, reached: bool = True):
        """The Map's places, ranked, and its one-line verdict, with the router
        other targets lose packets at too when there is one: ``(rows,
        verdict)``. Copy report says the same as the Map."""
        def place(v):
            w = where.view(v)
            return w.text, w.point

        rows = trouble.rank(views, place, reached)
        verdict = trouble.verdict(rows, trouble.destination_silent(views, reached))
        found, total = self._shared_trouble()
        mine = next((s for s in found if self._active in s.targets), None)
        if verdict and mine is not None:
            verdict = f"{verdict} {mine.says(total)}"
        return rows, verdict

    SHARED_EVERY = 10.0       # seconds between comparing every target's path

    def _shared_trouble(self):
        """Routers where loss starts on several live targets' paths
        (trouble.shared) and how many live targets there are; worked out at
        most every SHARED_EVERY seconds, as it reads every target."""
        now = time.monotonic()
        if now - self._shared_at >= self.SHARED_EVERY:
            live = {n: m for n, m in self._monitors.items() if n not in self._loaded and m.running}
            self._shared = (trouble.shared({n: m.snapshot()[0] for n, m in live.items()},
                                           [n for n, m in live.items() if not m.reached_target]),
                            len(live))
            self._shared_at = now
        return self._shared

    # --- earlier routes, for the map --------------------------------------------
    def _past_route_points(self, where: Optional[locating.Locator] = None) -> list:
        """The active target's other routes from the last day, as points to
        draw faded: located like the current route's routers (``where`` gives
        the anchors), at draw time, so a lookup that lands later moves them
        too. Loaded off the window's thread, at most once a minute."""
        name = self._active
        if not name or name in self._loaded:
            return []
        entry = self._past_routes.get(name)
        if (entry is None or time.monotonic() - entry[0] > 60) and name not in self._past_loading:
            self._past_loading.add(name)
            threading.Thread(target=self._load_past_routes, args=(name,), name="past-routes",
                             daemon=True).start()
        found = (where or self._locator()).anchors
        out = []
        for route in (entry[1] if entry else []):
            pts = []
            loc = locating.Locator(self.geo, found, route)
            for ttl, addr, host, best in route:
                # Routers only an earlier route used were never in the hop
                # table, so nothing asked about them; the map needs them too.
                self.geo.request(addr)
                point = loc.where(addr, host, best, ttl).point
                if point is not None:
                    pts.append(point)
            if len(pts) >= 2:
                out.append(pts)
        return out

    def _load_past_routes(self, name: str) -> None:
        routes = []
        reader = history.Reader()
        try:
            now = time.time()
            rows = investigate.routes(reader, name, now - 86400, now, now=now)
            if len(rows) > 1:
                current = max(rows, key=lambda r: max(b for _a, b in r.spans))
                others = sorted((r for r in rows if r is not current),
                                key=lambda r: -max(b for _a, b in r.spans))[:3]
                names = reader.names(a for r in others for hop in r.hops for a in hop)
                best = {r.addr: r.rtt_min for hop in investigate.hops(reader, name, now - 86400, now)
                        for r in hop.routers}
                for r in others:
                    routes.append([(ttl, hop[0], names.get(hop[0]), best.get(hop[0]))
                                   for ttl, hop in enumerate(r.hops, 1) if hop])
        except Exception:
            routes = []          # a locked or damaged history: no earlier routes, no fuss
        finally:
            reader.close()

        def done():
            self._past_routes[name] = (time.monotonic(), routes)
            self._past_loading.discard(name)
            if routes:
                self._draw_ver = None
        self._post(done)


def _enable_windows_dpi_awareness() -> None:
    """Kept for callers of the 1.3 name; see winplatform.enable_dpi_awareness."""
    winplatform.enable_dpi_awareness()


def main() -> None:
    argv = sys.argv[1:]
    if "--finish-update" in argv:
        # The staged copy of a portable update: swap it into the program
        # folder, start it there, exit. No window, no settings of its own.
        i = argv.index("--finish-update")
        raise SystemExit(updater.finish_update(argv[i + 1], argv[i + 2]))
    if "--version" in argv:
        # Exits before Tk is touched, which makes this the one way to run the
        # windowed build without a display -- and therefore the way CI proves a
        # frozen binary's import graph is intact. gui imports geoip imports
        # urllib.request imports email, so a bad PyInstaller exclude fails here
        # rather than in a message box on a user's desktop. That is not
        # hypothetical: it is exactly how the first build of this was broken.
        print(f"PingerPlot {__version__}")
        return
    if "--self-test" in argv:
        # Before the single-instance check: a copy already running on the
        # machine mustn't stop a build being tested.
        from . import selfcheck
        winplatform.enable_dpi_awareness()
        raise SystemExit(selfcheck.run())
    winplatform.enable_dpi_awareness()
    winplatform.set_app_id()
    # One copy at a time: two would each restore and save the same target list
    # and probe every target twice. A second launch shows the first instead.
    restarted = winplatform.RESTARTED in argv
    # Restarted as administrator: the copy that started this one is closing,
    # so wait for its lock rather than show it and leave.
    instance = winplatform.wait_for_instance() if restarted else winplatform.SingleInstance()
    if instance.already_running and (instance.signal_existing() or not winplatform.IS_WINDOWS):
        # Off Windows the lock is only held by a live copy (an flock dies with
        # its process), so one that can't be reached still mustn't be joined.
        if not winplatform.IS_WINDOWS and sys.stderr is not None:
            print("PingerPlot is already running.", file=sys.stderr)
        return
    updated, failed = "--updated" in argv, "--update-failed" in argv
    errorlog.install("gui")
    errorlog.note(f"PingerPlot {__version__} started"
                  + (" as administrator" if winplatform.is_elevated() else "")
                  + (" after an update" if updated else " after a failed update" if failed else "")
                  + (", restarted by the previous copy" if restarted else ""))
    if updated or failed:
        updater.cleanup_after_update(remove_old=updated)
        updater.ulog(f"update: {__version__} started" + (" after a failed update" if failed else ""))
    # The X11 window class, so a Linux desktop matches the window to its
    # menu entry (StartupWMClass) and its icon in the dock.
    root = tk.Tk(className=xdg.WM_CLASS)
    root.report_callback_exception = errorlog.tk_callback
    app = App(root, use_tray=True, start_minimized="--minimized" in argv,
              resume=updated or failed or restarted)
    instance.serve(lambda: app._post(app._show_window))
    if updated:
        app._note(f"Updated to {__version__}", seconds=30)
    if failed:
        root.after(800, lambda: messagebox.showerror(
            "PingerPlot", "The update couldn't be installed, so this version was started again. "
                          f"Details are in {settings.config_dir() / updater.LOG_NAME}.", parent=root))
    root.mainloop()
    instance.release()


if __name__ == "__main__":
    main()
