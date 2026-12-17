"""The settings a target runs with, and the two places they're edited: the
Settings page (defaults for targets added from now on, plus the app's own
options) and a target's Edit dialog. One form definition serves both, so a
setting can't exist in one and be missing from the other."""
from __future__ import annotations

import math
import os
import threading
import tkinter as tk
import webbrowser
from tkinter import filedialog, messagebox, ttk
from typing import Callable, Dict, Optional

from . import __version__, monitor, settings, sharedhops, tcpudp, winplatform
from .gui_widgets import ScrollFrame, section, setting_row

REPO_URL = "https://github.com/jamesccupps/PingerPlot"
LABEL_MAX = 48      # characters: a label is for a card in a narrow list


def clean_label(text) -> str:
    """A target's label as it's kept: one line, trimmed, at most LABEL_MAX
    characters. Anything that isn't text (a hand-edited settings.json) is
    no label."""
    return " ".join(text.split())[:LABEL_MAX].rstrip() if isinstance(text, str) else ""

# start() keyword, kind, default, and the key it has always had in
# settings.json (the names predate this form, and old files must still load).
FIELDS = (
    ("packet_type", "str", "ICMP", "packet_type"),
    ("port", "str", "443", "port"),
    ("interval", "str", "2.5", "interval"),
    ("timeout_ms", "str", "1000", "timeout_ms"),
    ("max_hops", "str", "30", "max_hops"),
    ("packet_size", "str", "32", "packet_size"),
    ("send_delay_ms", "str", "0", "send_delay_ms"),
    ("dscp", "str", "0", "dscp"),
    ("source_ip", "str", "", "source_ip"),
    ("ip_version", "str", "Auto", "ip_version"),
    ("resolve_names", "bool", True, "resolve_names"),
    ("final_hop_only", "bool", False, "final_hop_only"),
    ("share_hops", "bool", True, "share_hops"),
    ("alert_enabled", "bool", True, "alerts_enabled"),
    ("alert_loss_pct", "str", "20", "alert_loss"),
    ("alert_latency_ms", "str", "250", "alert_latency"),
    ("alert_window", "str", "20", "alert_window"),
    ("alert_mos", "str", "0", "alert_mos"),
    ("alert_sound", "bool", True, "alert_sound"),
    ("log_path", "str", "", "log_path"),
    ("webhook_url", "str", "", "webhook_url"),
    ("webhook_format", "str", "json", "webhook_format"),
    ("webhook_remind_min", "str", "0", "webhook_remind_min"),
)
NUMBERS = {  # what each number field must parse as, and its name in an error
    "interval": (float, "Probe every"), "timeout_ms": (int, "Reply timeout"),
    "max_hops": (int, "Maximum hops"), "packet_size": (int, "Packet size"),
    "send_delay_ms": (int, "Delay between probes"), "port": (int, "Port"),
    "dscp": (int, "DSCP"), "alert_loss_pct": (float, "Packet loss"),
    "alert_latency_ms": (float, "Latency"), "alert_window": (int, "Over the last"),
    "alert_mos": (float, "MOS"),
    "webhook_remind_min": (int, "Remind me every"),
}


class OptionVars:
    """Tk variables for every start() option, and the conversions to and
    from a Monitor's options and the settings file."""

    def __init__(self, master) -> None:
        self.vars: Dict[str, tk.Variable] = {}
        for key, kind, default, _skey in FIELDS:
            cls = tk.BooleanVar if kind == "bool" else tk.StringVar
            self.vars[key] = cls(master=master, value=default)

    def __getitem__(self, key: str) -> tk.Variable:
        return self.vars[key]

    def to_options(self) -> dict:
        """start() keyword arguments. Raises ValueError naming the field
        whose text isn't a number."""
        out = {}
        for key, kind, _default, _skey in FIELDS:
            v = self.vars[key].get()
            if key in NUMBERS:
                conv, label = NUMBERS[key]
                try:
                    f = float(str(v).strip())
                    if not math.isfinite(f):        # "inf", "1e999", "nan"
                        raise ValueError
                    v = conv(f)
                except ValueError:
                    raise ValueError(f"{label} must be a number (it says {v!r}).") from None
            elif key == "packet_type":
                v = str(v).lower()
            elif key == "ip_version":
                # Shown by name; a value the box can't show is Auto.
                v = str(v).strip().lower()
                v = v if v in monitor.IP_VERSIONS else "auto"
            elif key == "webhook_format":
                # What the read-only box shows for a value a hand-edited
                # settings.json gave it, rather than a target that won't start.
                v = str(v).strip().lower()
                v = v if v in monitor.WEBHOOK_FORMATS else "json"
            elif kind == "str":
                v = str(v).strip()
            out[key] = v
        return out

    def load_options(self, opts: dict) -> None:
        """Show a Monitor's options (Monitor.start_options())."""
        for key, kind, _default, _skey in FIELDS:
            if key not in opts:
                continue
            v = opts[key]
            if key == "packet_type":
                v = str(v).upper()
            elif key == "ip_version":
                v = monitor.IP_VERSION_NAMES.get(str(v).lower(), "Auto")
            elif kind == "bool":
                v = bool(v)
            elif isinstance(v, float):
                v = f"{v:g}"
            self.vars[key].set(v)

    def load_settings(self, s: dict) -> None:
        for key, kind, _default, skey in FIELDS:
            val = s.get(skey)
            if val is None:
                continue
            if kind == "bool":
                if isinstance(val, bool):
                    self.vars[key].set(val)
            else:
                self.vars[key].set(str(val))

    def save_settings(self, s: dict) -> None:
        for key, kind, _default, skey in FIELDS:
            v = self.vars[key].get()
            s[skey] = bool(v) if kind == "bool" else v


# --- the form ------------------------------------------------------------------

def _spin(look, var, lo, hi, step=1, width=7, fmt=None):
    def make(parent):
        kw = dict(from_=lo, to=hi, increment=step, width=width, textvariable=var)
        if fmt:
            kw["format"] = fmt
        return ttk.Spinbox(parent, style="Card.TSpinbox", **kw)
    return make


def _switch(var):
    return lambda parent: ttk.Checkbutton(parent, variable=var, style="Card.Switch.TCheckbutton")


def _entry(var, width=28):
    return lambda parent: ttk.Entry(parent, textvariable=var, width=width, style="Card.TEntry")


def full_log_path(typed: str) -> str:
    """Where the window writes a probe log typed as ``typed``: as typed when
    it names its folder, otherwise in settings.log_dir(). Not relative to
    wherever the program was started from, which is what open() does."""
    typed = typed.strip()
    return os.path.normpath(os.path.join(settings.log_dir(), typed)) if typed else ""


def log_path_note(typed: str, target: Optional[str] = None) -> str:
    """The line under the log setting: the file a target's probes go to, in
    full. ``target`` is the one being edited; without it, the pattern."""
    full = full_log_path(typed)
    if not full:
        return f"A name without a folder goes in {settings.log_dir()}."
    if target is not None:
        return f"This target's file: {monitor.per_target_log_path(full, target)}"
    root, ext = os.path.splitext(full)
    return f"Each target's file: {root}_<target>{ext}"


def build_option_form(parent, look, ov: OptionVars, browse_log: Callable[[], None],
                      target: Optional[str] = None) -> None:
    """The Probing, Alerts and Logging sections, bound to ``ov``. ``target``
    is the target whose settings these are (Edit settings); None for the
    defaults."""
    def probe_type(row):
        box = ttk.Combobox(row, textvariable=ov["packet_type"], values=["ICMP", "TCP", "UDP"],
                           state="readonly", width=7, style="Card.TCombobox")

        def changed(_e=None):
            ptype = ov["packet_type"].get().lower()
            if ptype in tcpudp.DEFAULT_PORTS:
                ov["port"].set(str(tcpudp.DEFAULT_PORTS[ptype]))
        box.bind("<<ComboboxSelected>>", changed)
        return box

    card = section(parent, look, "Probing")
    setting_row(card, look, "Probe type",
                "ICMP needs no administrator rights. TCP and UDP follow the path a service's traffic "
                "takes; tracing every hop with them needs Administrator on Windows.",
                probe_type, first=True)
    setting_row(card, look, "Port",
                "TCP: the service's port. UDP: the port every probe goes to.",
                _spin(look, ov["port"], 1, 65535))
    setting_row(card, look, "Probe every (seconds)", "", _spin(look, ov["interval"], 0.5, 60, 0.5))
    setting_row(card, look, "Reply timeout (ms)",
                (f"TCP waits at least {monitor.TCP_REFUSAL_FLOOR_MS} ms: Windows takes about 2 s to "
                 "report a closed port, and a shorter wait can't tell one from an unreachable host.")
                if monitor.tcp_refusal_is_slow() else "",
                _spin(look, ov["timeout_ms"], 100, 10000, 100))
    setting_row(card, look, "Maximum hops", "", _spin(look, ov["max_hops"], 1, 64))
    setting_row(card, look, "Packet size (bytes)", "", _spin(look, ov["packet_size"], 0, 1472, 8))
    setting_row(card, look, "Delay between probes (ms)",
                "Spreads each round's probes out, for routers that rate-limit.",
                _spin(look, ov["send_delay_ms"], 0, 1000, 5))
    setting_row(card, look, "DSCP",
                "Marks probes as a traffic class: 46 is EF (voice), 34 AF41 (video), 0 best effort. "
                "Windows ignores it on TCP and UDP unless DisableUserTOSSetting is cleared.",
                _spin(look, ov["dscp"], 0, 63))
    setting_row(card, look, "IP version",
                "Which of a host name's addresses to probe. Auto takes the one this computer "
                "would use, as other programs do. An address typed as the target is probed as "
                "typed. IPv6 is experimental in this version.",
                lambda row: ttk.Combobox(row, textvariable=ov["ip_version"],
                                         values=list(monitor.IP_VERSION_NAMES.values()),
                                         state="readonly", width=7, style="Card.TCombobox"))
    setting_row(card, look, "Source address",
                "Blank lets the system choose the interface. An address this computer doesn't "
                "have is refused, never quietly replaced.",
                _entry(ov["source_ip"], 36))
    setting_row(card, look, "Look up hostnames", "Reverse DNS for every hop.", _switch(ov["resolve_names"]))
    setting_row(card, look, "Destination only",
                "Ping just the destination, without mapping the route.", _switch(ov["final_hop_only"]))
    setting_row(card, look, "Probe shared hops once",
                "Targets that start out through the same routers (your gateway, your ISP) share one "
                "probe a round for each of those hops instead of sending one each. Each still probes "
                f"them itself in turn: once every {sharedhops.SELF_CHECK_ROUNDS} rounds, or every 25 "
                "when 25 targets share them. Fewer probes, and a gateway that limits its replies "
                "stops showing loss that isn't there. ICMP only.",
                _switch(ov["share_hops"]))

    card = section(parent, look, "Alerts")
    setting_row(card, look, "Alert on the destination",
                "Alerts judge the last hop only: loss at a router in the middle is usually that "
                "router deprioritising ICMP, not a problem on the path.",
                _switch(ov["alert_enabled"]), first=True)
    setting_row(card, look, "Packet loss at or above (%)", "0 turns it off.",
                _spin(look, ov["alert_loss_pct"], 0, 100, 5))
    setting_row(card, look, "Average latency at or above (ms)", "0 turns it off.",
                _spin(look, ov["alert_latency_ms"], 0, 5000, 25))
    setting_row(card, look, "MOS at or below",
                "The voice-quality score, 1 to 5: under 3.6 is poor for a call. 0 turns it off.",
                _spin(look, ov["alert_mos"], 0, 5, 0.1, fmt="%.1f"))
    setting_row(card, look, "Over the last (probes)",
                "How long a problem has to last before it alerts.",
                _spin(look, ov["alert_window"], 2, 300))
    setting_row(card, look, "Play a sound", "", _switch(ov["alert_sound"]))

    def log_control(row):
        box = ttk.Frame(row, style="Card.TFrame")
        ttk.Entry(box, textvariable=ov["log_path"], width=24, style="Card.TEntry").pack(side="left")
        ttk.Button(box, text="Browse…", style="Card.TButton", command=browse_log).pack(
            side="left", padx=(look.S(6), 0))
        return box

    card = section(parent, look, "Logging and webhooks")
    row = setting_row(card, look, "Also log every probe to",
                      "Everything is in the history already (see Recording); this adds a plain CSV "
                      "per target, flushed as it goes: probe.csv becomes probe_<target>.csv. Rolls "
                      "over at 25 MB, keeping one backup.", log_control, first=True)
    # The whole path, as it will be opened: "probe.csv" alone doesn't say
    # which folder, and it used to be whichever the program started in.
    where = ttk.Label(row, style="Card.Muted.TLabel", wraplength=look.S(640), justify="left")
    where.grid(row=2, column=0, columnspan=2, sticky="w", pady=(look.S(4), 0))

    def show_where(*_a) -> None:
        if where.winfo_exists():
            where.configure(text=log_path_note(str(ov["log_path"].get()), target))
    ov["log_path"].trace_add("write", show_where)
    show_where()
    setting_row(card, look, "Webhook",
                "An http(s) address that gets a POST when an alert starts or ends. Delivery "
                "failures show in the target's Events.", _entry(ov["webhook_url"], 30))

    def send_test() -> None:
        url = str(ov["webhook_url"].get()).strip()
        if not url:
            test_note.configure(text="Type the webhook's address first.")
            return
        fmt = str(ov["webhook_format"].get())
        test_note.configure(text="Sending a test message…")
        said: list = []
        # Off the Tk thread, which only reads the answer: the POST can take
        # its whole 8 s timeout. Nothing from Tk goes with it.
        threading.Thread(target=lambda: said.append(monitor.send_test_webhook(url, fmt, target or "")),
                         name="webhook-test", daemon=True).start()

        def show() -> None:
            if not test_note.winfo_exists():
                return
            if not said:
                test_note.after(100, show)
                return
            test_note.configure(text=said[0])
        test_note.after(100, show)

    def format_control(row):
        box = ttk.Frame(row, style="Card.TFrame")
        names = monitor.WEBHOOK_FORMATS
        keys = {name: key for key, name in names.items()}
        shown = tk.StringVar(master=row, value=names.get(ov["webhook_format"].get(), names["json"]))
        combo = ttk.Combobox(box, textvariable=shown, values=list(names.values()),
                             state="readonly", width=16, style="Card.TCombobox")
        combo.pack(side="left")
        combo.bind("<<ComboboxSelected>>", lambda _e: ov["webhook_format"].set(keys[shown.get()]))

        def follow(*_a) -> None:
            if combo.winfo_exists():
                shown.set(names.get(ov["webhook_format"].get(), names["json"]))
        ov["webhook_format"].trace_add("write", follow)
        ttk.Button(box, text="Send test", style="Card.TButton", command=send_test).pack(
            side="left", padx=(look.S(6), 0))
        return box
    row = setting_row(card, look, "Format",
                      "Generic JSON is for your own scripts. ntfy, Slack, Microsoft Teams and Discord "
                      "get a message to read. Send test posts a test message, marked as one, in this "
                      "format.", format_control)
    # Whether the test got there, by host: Slack, Teams and ntfy keep the
    # secret in the rest of the address.
    test_note = ttk.Label(row, style="Card.Muted.TLabel", wraplength=look.S(640), justify="left")
    test_note.grid(row=2, column=0, columnspan=2, sticky="w", pady=(look.S(4), 0))
    setting_row(card, look, "Remind me while an alert lasts (minutes)",
                "Sends the webhook the alerts again this often until they clear. 0 turns it off.",
                _spin(look, ov["webhook_remind_min"], 0, monitor.WEBHOOK_REMIND_MAX_MIN, 5))


def browse_log_into(var: tk.Variable, parent=None) -> None:
    path = filedialog.asksaveasfilename(
        parent=parent, title="Log probes to CSV", defaultextension=".csv",
        initialfile="probe.csv", confirmoverwrite=False,
        filetypes=[("CSV files", "*.csv"), ("All files", "*.*")])
    if path:
        var.set(path)


# --- the Settings page -----------------------------------------------------------

class SettingsPage(ScrollFrame):
    """Defaults for new targets, and the app's own options."""

    def __init__(self, parent, app) -> None:
        super().__init__(parent, app.look)
        look, S = app.look, app.look.S
        body = ttk.Frame(self.inner, padding=(S(24), 0, S(24), S(24)))
        body.pack(fill="both", expand=True)
        ttk.Label(body, text="New targets use these settings. To change a target that's already "
                             "running, right-click it and choose Edit settings.",
                  style="Muted.TLabel", wraplength=S(680), justify="left").pack(
            side="top", anchor="w", pady=(S(8), 0))
        build_option_form(body, look, app.defaults,
                          lambda: browse_log_into(app.defaults["log_path"], app.root))
        from .gui_recording import build_section as build_recording
        build_recording(body, look, app)

        card = section(body, look, "App")

        def theme_control(row):
            labels = {"system": winplatform.THEME_LABEL, "dark": "Dark", "light": "Light"}
            shown = tk.StringVar(master=row, value=labels.get(app.theme_var.get(), labels["system"]))
            box = ttk.Combobox(row, textvariable=shown, values=list(labels.values()),
                               state="readonly", width=17, style="Card.TCombobox")
            back = {v: k for k, v in labels.items()}
            box.bind("<<ComboboxSelected>>", lambda _e: app._apply_theme(back[shown.get()]))
            app.theme_var.trace_add("write", lambda *_a: shown.set(labels.get(app.theme_var.get(), "")))
            return box
        setting_row(card, look, "Theme", "", theme_control, first=True)
        setting_row(card, look, "Resume targets when the app starts",
                    "Each with the settings it was running with.", _switch(app.resume_var))
        setting_row(card, look, "Alerting targets first",
                    "A target that's alerting moves to the top of the list until it clears. "
                    "The others keep their order.", _switch(app.alerting_first_var))
        setting_row(card, look, "Look up where routers are",
                    "Each public router's location and network owner, from ipwho.is, for the hop "
                    "table, Details, History and the map. Only hop addresses are sent, the "
                    "destination's included (never private or LAN ones), each about once a "
                    "month; router names are read for "
                    "their city without sending anything. Off, the Map looks up only while open.",
                    _switch(app.lookup_var))
        app.build_app_settings(card)
        app.updates.build_section(body)

        card = section(body, look, "About")

        def links(row):
            box = ttk.Frame(row, style="Card.TFrame")
            for text, url in (("Project page", REPO_URL),
                              ("What's new", f"{REPO_URL}/releases"),
                              ("Report a problem", app.report_url())):
                lab = ttk.Label(box, text=text, style="Card.Link.TLabel", cursor="hand2")
                lab.pack(side="left", padx=(S(14), 0))
                lab.bind("<Button-1>", lambda _e, u=url: webbrowser.open(u))
            return box
        setting_row(card, look, f"PingerPlot {__version__}",
                    "MIT licensed. No third-party dependencies.", links, first=True)


# --- one target's settings ---------------------------------------------------------

class EditTargetDialog(tk.Toplevel):
    """A running (or stopped) target's own settings, and its label. Applying
    restarts it with them (a new label alone doesn't): its hops, graph and
    events start over, as a restart always has, and what it recorded stays
    in History. "Its history starts again" read as
    the recorded History being lost."""

    def __init__(self, app, name: str) -> None:
        super().__init__(app.root)
        self.app, self.name = app, name
        look, S = app.look, app.look.S
        self.title(f"Settings for {name}")
        self.transient(app.root)
        self.geometry(f"{S(720)}x{S(640)}")
        look.style_window(self)
        self.ov = OptionVars(self)
        mon = app._monitors.get(name)
        self.ov.load_options(mon.start_options() if mon is not None else app.defaults.to_options())
        if mon is not None:
            self.ov["log_path"].set(monitor.log_path_template(mon.log_path, name))
        self.label_var = tk.StringVar(master=self, value=app.target_label(name))
        try:
            self._loaded_options = self.ov.to_options()
        except ValueError:
            self._loaded_options = None

        foot = ttk.Frame(self, padding=(S(24), S(12)))
        foot.pack(side="bottom", fill="x")
        ttk.Button(foot, text="Cancel", command=self.destroy).pack(side="right")
        ttk.Button(foot, text="Apply and restart", style="Accent.TButton",
                   command=self.apply).pack(side="right", padx=(0, S(8)))
        ttk.Label(foot, text="Applying restarts the target: its hops, graph and events start over. "
                             "What it has recorded stays in History.",
                  style="Muted.TLabel", wraplength=S(400), justify="left").pack(side="left")

        scroll = ScrollFrame(self, look)
        scroll.pack(side="top", fill="both", expand=True)
        body = ttk.Frame(scroll.inner, padding=(S(24), 0, S(24), S(16)))
        body.pack(fill="both", expand=True)
        card = section(body, look, "Target")
        setting_row(card, look, "Label",
                    f"Shown on its card above {name}, like Front office router. {name} is still "
                    "what's probed and what History lists. A new label alone doesn't restart it.",
                    _entry(self.label_var, 24), first=True)
        build_option_form(body, look, self.ov, lambda: browse_log_into(self.ov["log_path"], self),
                          target=name)
        self.bind("<Escape>", lambda _e: self.destroy())

    def apply(self) -> None:
        try:
            opts = self.ov.to_options()
        except ValueError as exc:
            messagebox.showwarning("Check the settings", str(exc), parent=self)
            return
        self.destroy()
        self.app.set_target_label(self.name, self.label_var.get())
        mon = self.app._monitors.get(self.name)
        if opts == self._loaded_options and mon is not None and mon.running:
            self.app._refresh_once()        # only the label changed: no restart for that
            return
        self.app._start(self.name, opts)
