"""Monitoring engine: discover the route, then probe every hop continuously.

Mirrors the MTR model — each round re-probes the destination with an
increasing TTL (1..route_len). The router at each TTL answers "TTL exceeded",
so one round is effectively a full traceroute, and we accumulate latency/loss
per hop over time. The final hop (TTL == route_len) is the destination itself.

Because every round is a full retrace, route changes are detected continuously:
  * a hop whose responding address changes  -> reroute (logged)
  * the destination answering at a lower TTL -> route shortened
  * the destination no longer answering      -> probe deeper for a longer route

Sustained-degradation alerts are evaluated on the *destination* hop only — the
one measurement that isn't muddied by routers that deprioritise/ignore ICMP.
An alert is gated on the destination having actually been reached at least once,
so a target that simply blocks ICMP does not raise a false alarm.

Threading model:
  * One worker thread runs :meth:`_run` (trace, then the round loop).
  * Probes within a round fan out across a small thread pool.
  * Reverse-DNS lookups run on their own pool; they never block probing.
  * All shared state is guarded by ``self._lock`` (re-entrant). The GUI never
    touches Hop objects directly — it calls the snapshot accessors, which copy.
"""
from __future__ import annotations

import base64
import ipaddress
import json
import logging
import math
import os
import re
import socket
import sys
import threading
import time
import urllib.parse
import urllib.request
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Deque, Dict, List, Optional, Set, Tuple

try:
    import winsound  # Windows stdlib; used for the alert beep
except ImportError:  # pragma: no cover - non-Windows
    winsound = None  # type: ignore[assignment]

from . import __version__, history, icmp, inet, locating, sharedhops, tcpudp, trouble
from .routes import RouteTracker
from .model import (DEFAULT_HISTORY, Event, Hop, HopView, Sample, hop_from_session, mos,
                    host_name, mos_label, opt_str, plausible_time)

UNREACHED_BEFORE_GROW = 3  # consecutive dest-miss rounds before probing deeper
# A destination answers a probe with any TTL at or past its distance, so a
# reply from farther out does not by itself mean it moved: its own TTL's
# probe may just have been lost. Without a router answering at the old
# distance (which settles it), the route is only lengthened after this many
# searches in a row found the old distance silent and a farther one answering.
GROW_CONFIRM = 3
# While the destination stays away, the searches thin out: after 3 missed
# rounds, then 6, 12, 24, 48, and every 48 after that (two minutes at the
# default interval). Searching on every round sent a down target's probes
# 2.5 times over, for as long as it was down, and to all of them at once
# when the trouble was at this end.
SEARCH_GAP_MAX = 48
MAX_HOPS_CEILING = 64      # hard cap on max_hops, and so on the probe pool width
FINAL_HOP_TTL = 255        # TTL used to ping the destination directly
# The first trace probes this many TTLs at once. One at a time, every silent
# hop cost a full reply timeout in series: 20 to 30 s before a target that
# filters pings started, 90 s in TCP. Wider waves would be faster still, but
# a destination answers every TTL past its distance, so each wave that
# reaches it sends it up to this many probes more than it needs.
TRACE_WAVE = 8
# An alert clears once its measure has been back on the good side for this
# many alert windows' worth of rounds, at most ALERT_CLEAR_MAX rounds. Raising
# and clearing on the same threshold made a path that sat near it one alert
# every few probes: at a steady 20% loss against a 20% threshold and a
# 20-probe window, 48 alerts an hour, each with its sound, notification and
# webhook. Two windows of clean rounds brings that to about 3; a lower clear
# threshold alone only halved it, because 20 probes measure a loss rate too
# coarsely for a margin to help.
ALERT_CLEAR_WINDOWS = 2
ALERT_CLEAR_MAX = 60
RECOVERING = " (recovering)"
# Windows does not hand a connecting socket the RST the instant it arrives — it
# finishes retransmitting the SYN first, then surfaces WSAECONNREFUSED. Measured
# at ~2.0 s on Windows 11. Below that a *closed* port is indistinguishable from
# an unreachable host, which is the wrong answer in the most common diagnostic
# case ("the service is down but the box is fine"). Shortening the window with
# TCP_MAXRT does not help: it replaces WSAECONNREFUSED with WSAETIMEDOUT and
# destroys the very distinction the probe exists to draw. Probes that are one
# SYN each (tcpudp._one_syn) hear the RST at once; only a Windows where that
# option doesn't take still waits it out.
MAX_TIMEOUT_MS = 10_000      # the Settings field's own ceiling
# The largest ICMP payload a 1500-byte link carries in one packet: 1472 for
# IPv4 (20-byte header, 8 of ICMP), the Settings field's ceiling; 1452 for
# IPv6 (a 40-byte header), whose routers never fragment.
MAX_PAYLOAD_V6 = 1452
# Said once a run over IPv6: its traces were checked against this computer's
# own address (::1) and fakes, never yet across real routers (1.9.0).
V6_EXPERIMENTAL = ("IPv6 is experimental in this version: tested against this computer's own "
                   "address, not yet across real routers. If a trace looks wrong, compare it with "
                   "tracert -6 (traceroute -6 on Linux and macOS), and please report it on GitHub.")
TCP_REFUSAL_FLOOR_MS = 3000


def tcp_refusal_is_slow() -> bool:
    """Whether a closed TCP port takes Windows' ~2 s to show here, so TCP
    mode can't wait less than TCP_REFUSAL_FLOOR_MS. Elsewhere the RST is
    reported when it arrives."""
    return sys.platform == "win32" and not tcpudp.one_syn_supported()
MAX_LOAD_HISTORY = 50_000  # cap a loaded session's per-hop ring buffer (DoS guard)
MAX_LOG_BYTES = 25 * 1024 * 1024  # roll the probe CSV past ~25 MB (one backup kept)
LOG_ROTATE_RETRY_S = 60.0  # after a failed rollover, keep appending this long before retrying
MAX_LOAD_HOPS = 1024       # cap hops loaded from a session file (defense-in-depth)
# A hostname target is looked up again this often. Big services (Microsoft,
# CDNs) move clients between front ends by DNS; without this a run kept
# probing the address it started with and never saw the move.
DNS_RECHECK_S = 300.0
# ...and the move is followed when the address being probed has stopped
# answering, or has been missing from every lookup for this long. Not at the
# first lookup without it: big services answer with a few addresses out of a
# larger pool, a different few each time, and following those was a restart
# (hop statistics, alerts, a new run in the history) every six to nine
# minutes for names like outlook.office365.com and github.com, so the live
# window never covered more than a few minutes.
DNS_FOLLOW_AFTER_S = 3600.0
# With auto_retry on, a target that can't be started (its name doesn't
# resolve, there's no route, nothing answers) is tried again after this long,
# doubling to the ceiling while it keeps failing: the headless runner's
# figures, for the same reason (see headless.supervise).
RETRY_DELAY_S = 30.0
RETRY_DELAY_MAX_S = 300.0
# What a webhook is sent as: the key a setting stores, and its name on the
# Settings page. "json" is the payload webhooks have always had.
WEBHOOK_FORMATS = {"json": "Generic JSON", "ntfy": "ntfy", "slack": "Slack",
                   "teams": "Microsoft Teams", "discord": "Discord"}
WEBHOOK_REMIND_MAX_MIN = 1440      # "remind me every N minutes": at most once a day
DISCORD_MAX = 2000                 # characters Discord takes in a message's content


# start() keyword -> the attribute it lands in. One table, so saving a target's
# options and validating them on restore cannot disagree about what exists.
_START_OPTIONS = {
    "interval": "interval", "timeout_ms": "timeout_ms", "max_hops": "max_hops",
    "resolve_names": "resolve_names", "packet_size": "packet_size",
    "send_delay_ms": "send_delay_ms", "final_hop_only": "final_hop_only",
    "packet_type": "packet_type", "port": "port", "dscp": "dscp",
    "source_ip": "source_ip", "ip_version": "ip_version", "log_path": "log_path",
    "alert_enabled": "alert_enabled", "alert_loss_pct": "alert_loss_pct",
    "alert_latency_ms": "alert_latency_ms", "alert_window": "alert_window",
    "alert_sound": "alert_sound", "alert_mos": "alert_mos",
    "webhook_url": "webhook_url", "webhook_format": "webhook_format",
    "webhook_remind_min": "webhook_remind_min", "share_hops": "share_hops",
}
START_OPTION_KEYS = frozenset(_START_OPTIONS)

# Which of a host name's addresses to probe: the setting's values, the
# address family each asks the resolver for, and their names on screen.
IP_VERSIONS = {"auto": socket.AF_UNSPEC, "ipv4": socket.AF_INET, "ipv6": socket.AF_INET6}
IP_VERSION_NAMES = {"auto": "Auto", "ipv4": "IPv4", "ipv6": "IPv6"}


def _log_suffix(target: str) -> str:
    """``target`` reduced to characters that are safe in a file name on every
    platform. Hostnames and IPv4 literals pass through unchanged."""
    safe = re.sub(r"[^A-Za-z0-9.-]", "_", target.strip()).strip(".")
    return "_" + (safe or "target")


def per_target_log_path(path: str, target: str) -> str:
    """``logs/probe.csv`` -> ``logs/probe_<target>.csv``.

    The probe CSV has no target column, so two monitors sharing one file
    interleave rows that cannot be told apart (the first hops are the same
    gateways for every target), and one monitor's rollover renames the file
    out from under the others. Idempotent, so a path that already carries the
    suffix -- as Edit settings shows it -- is not suffixed twice.
    """
    if not path:
        return path
    root, ext = os.path.splitext(path)
    suffix = _log_suffix(target)
    if root.endswith(suffix):
        return path
    return f"{root}{suffix}{ext}"


def log_path_template(path: str, target: str) -> str:
    """Inverse of :func:`per_target_log_path`, for showing the configured path
    back in the Engine dialog."""
    root, ext = os.path.splitext(path)
    suffix = _log_suffix(target)
    return f"{root[:-len(suffix)]}{ext}" if root.endswith(suffix) else path


class _Names:
    """Routers' names by address, for every monitor in the process.

    A hop dropped its router's name whenever the responder changed, and
    looked the new one up again: on a hop that takes turns between two
    routers, that was a lookup every round for as long as it was watched,
    and the name was missing for most of them. Targets that share their
    first hops each looked those up for themselves. And a lookup that failed
    once (DNS not up yet at sign-in) was remembered as "no name" for good.

    A name is kept for a day; "no name" or a failure for ten minutes, then
    asked again."""

    KEEP_S = 86400.0
    RETRY_S = 600.0
    MAX = 4096

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._names: Dict[str, Tuple[str, float]] = {}

    def get(self, address: str) -> Optional[str]:
        """The name, "" for none as of the last few minutes, or None when it
        should be looked up."""
        with self._lock:
            entry = self._names.get(address)
            if entry is None:
                return None
            name, until = entry
            if time.monotonic() >= until:
                del self._names[address]
                return None
            return name

    def put(self, address: str, name: str, found: bool) -> None:
        with self._lock:
            if len(self._names) >= self.MAX and address not in self._names:
                del self._names[next(iter(self._names))]
            keep = self.KEEP_S if (found and name) else self.RETRY_S
            self._names[address] = (name, time.monotonic() + keep)

    def clear(self) -> None:
        with self._lock:
            self._names.clear()


NAMES = _Names()


def _addresses_of(name: str, family: int = socket.AF_UNSPEC) -> List[str]:
    """Every address of ``family`` that ``name`` resolves to, in the
    resolver's order; AF_UNSPEC is both, in the order the system prefers
    them (RFC 6724), which is the order a program connecting to the name
    tries them in. The whole set, not one: round-robin DNS rotates the
    order on every lookup, and only an address leaving the set is a move."""
    seen: List[str] = []
    for info in socket.getaddrinfo(name, None, family, socket.SOCK_STREAM):
        if info[0] not in (socket.AF_INET, socket.AF_INET6):
            continue
        addr = inet.show(info[4][0])
        if addr not in seen:
            seen.append(addr)
    return seen


def _version_of(ip: str) -> str:
    return "IPv6" if inet.is_v6(ip) else "IPv4"


def _is_address(text: str) -> bool:
    try:
        ipaddress.ip_address(text)
        return True
    except ValueError:
        return False


def text_option(value, name: str) -> str:
    """A text option: a string, or nothing. Anything else (a hand-edited
    settings.json with ``"source_ip": 5``) is refused like a bad number, with
    TypeError, so the caller's fall-back to defaults runs; ``.strip()`` on it
    raised AttributeError, which nothing caught, and the window never opened
    (2026-11 review)."""
    if value is None:
        return ""
    if not isinstance(value, str):
        raise TypeError(f"{name} must be text, not {type(value).__name__}")
    return value.strip()


def _build_payload(size: int) -> bytes:
    """An ICMP data payload of ``size`` bytes (repeating, recognisable text)."""
    if size <= 0:
        return b""
    base = b"PingerPlot probe "
    return (base * (size // len(base) + 1))[:size]


def _send_webhook(url: str, payload: dict) -> Optional[str]:
    """POST ``payload`` as JSON to ``url`` (http/https only). Never raises.
    Returns None when delivered (2xx/3xx), otherwise why not -- so a mistyped
    URL is reported instead of discovered when the alert you needed never
    arrives. Lets the monitor *tell* you when the destination degrades instead
    of only beeping."""
    return _post(url, lambda: json.dumps(payload).encode("utf-8"),
                 {"Content-Type": "application/json"})


def _post(url: str, body: Callable[[], bytes], headers: Dict[str, str]) -> Optional[str]:
    """The POST under every webhook format; see _send_webhook. ``body`` is
    built inside the handler, so nothing about it can raise either."""
    if not url.lower().startswith(("http://", "https://")):
        return "not an http(s) URL"
    if any(c.isspace() or ord(c) < 0x20 or c == "" for c in url):
        # http.client would refuse it with an InvalidURL that quotes the
        # path, and for Slack, Teams and ntfy the path is the secret.
        return "the URL contains a space or a control character"
    try:
        req = urllib.request.Request(url, data=body(), method="POST",
                                     headers={**headers, "User-Agent": "PingerPlot"})
        with urllib.request.urlopen(req, timeout=8) as resp:
            status = getattr(resp, "status", 200)
            return None if 200 <= status < 400 else f"HTTP {status}"
    except Exception as exc:   # any failure is reported, never raised
        return _scrub_url(str(exc) or type(exc).__name__, url)


def send_webhook(url: str, payload: dict, fmt: str = "json") -> Optional[str]:
    """``payload`` (the generic one, see Monitor._fire_webhook) to ``url`` as
    ``fmt``; see _send_webhook for what comes back."""
    if fmt not in WEBHOOK_FORMATS or fmt == "json":
        return _send_webhook(url, payload)
    data, headers = webhook_message(fmt, payload)
    return _post(url, lambda: data, headers)


_TITLES = {"alert": "PingerPlot alert", "clear": "PingerPlot all clear",
           "reminder": "PingerPlot still alerting", "test": "PingerPlot test message"}
# ntfy's priority (1-5 by name) and tags (emoji short codes) per event.
_NTFY = {"alert": ("high", "warning"), "reminder": ("high", "warning"),
         "clear": ("default", "white_check_mark"), "test": ("default", "test_tube")}


def webhook_message(fmt: str, payload: dict) -> Tuple[bytes, Dict[str, str]]:
    """The body and headers that carry ``payload`` to a service that shows
    messages to people, rather than one that reads JSON fields: a raw JSON
    body is what ntfy displayed as the message. Not for "json"."""
    event = str(payload.get("event", ""))
    target = str(payload.get("target") or "")
    title = _TITLES.get(event, "PingerPlot")
    if target and event != "test":
        title += f": {target}"
    text = str(payload.get("text", ""))
    if fmt == "ntfy":
        priority, tags = _NTFY.get(event, ("default", ""))
        headers = {"Content-Type": "text/plain; charset=utf-8", "Title": _header_text(title),
                   "Priority": priority}
        if tags:
            headers["Tags"] = tags
        return text.encode("utf-8"), headers
    if fmt == "slack":
        # Slack reads <...> as links and mentions (<!channel>), and a
        # router's name is whatever its owner put in DNS.
        def esc(t: str) -> str:
            return t.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        body: dict = {"text": f"*{esc(title)}*\n{esc(text)}"}
    elif fmt == "teams":
        # An Adaptive Card message, not {"text": ...}: the Workflows
        # webhooks that replace Teams' Office 365 connectors post the cards
        # in "attachments", and a {"text": ...} body has none. The
        # connectors took this form too. Not tried against a real Teams.
        card = {"$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
                "type": "AdaptiveCard", "version": "1.2",
                "body": [{"type": "TextBlock", "text": title, "weight": "Bolder", "wrap": True},
                         {"type": "TextBlock", "text": text, "wrap": True}]}
        body = {"type": "message", "attachments": [
            {"contentType": "application/vnd.microsoft.card.adaptive", "contentUrl": None,
             "content": card}]}
    elif fmt == "discord":
        # No mentions at all: a router named "@everyone" would ping a server.
        body = {"content": f"**{title}**\n{text}"[:DISCORD_MAX], "allowed_mentions": {"parse": []}}
    else:
        raise ValueError(f"no message format {fmt!r}")
    return json.dumps(body).encode("utf-8"), {"Content-Type": "application/json"}


def _header_text(text: str) -> str:
    """``text`` for an HTTP header: one line, and anything outside ASCII as
    an RFC 2047 encoded word, which ntfy decodes. http.client encodes header
    values as Latin-1, so a target named in Chinese would fail every send."""
    text = "".join(" " if not c.isprintable() else c for c in text)
    if text.isascii():
        return text
    return "=?UTF-8?B?" + base64.b64encode(text.encode("utf-8")).decode("ascii") + "?="


def send_test_webhook(url: str, fmt: str, target: str = "") -> str:
    """Send a test message, for the Settings page's Send test button, and
    say how it went: the host it went to and never the rest of the URL,
    which for Slack, Teams and ntfy holds the secret."""
    payload = {
        "app": "PingerPlot", "event": "test", "target": target, "target_ip": None,
        "text": "This is a test message from PingerPlot"
                + (f" for {target}" if target else "")
                + ". If you can read it, alerts will reach you here.",
        "time": time.time(),
    }
    error = send_webhook(url, payload, fmt)
    where = _webhook_host(url)
    return f"Delivered to {where}." if error is None else f"Not delivered to {where}: {error}"


def _scrub_url(text: str, url: str) -> str:
    """``text`` without the parts of ``url`` past the host: an error message
    that quotes the URL goes into events, the console and saved sessions."""
    parts = urllib.parse.urlsplit(url)
    secrets = [url, parts.path + ("?" + parts.query if parts.query else ""),
               parts.path, parts.query]
    for secret in sorted({s for s in secrets if len(s) > 1}, key=len, reverse=True):
        text = text.replace(secret, "/...")
    return text


def _webhook_host(url: str) -> str:
    """Where a webhook points, for messages. Never the whole URL: Slack, Teams
    and ntfy put the secret in the path, and these messages are printed."""
    try:
        host = urllib.parse.urlsplit(url).hostname
    except ValueError:
        host = None
    return host or "(unparseable URL)"


class _RoundShare:
    """One round's hops shared with other targets (Monitor._share_plan)."""

    __slots__ = ("member", "keys", "own", "max_age", "taken")

    def __init__(self, member: sharedhops.Member, keys: Dict[int, tuple], own: Set[int],
                 max_age: float) -> None:
        self.member = member
        self.keys = keys            # ttl -> the hop's key (sharedhops)
        self.own = own              # the hops whose turn it is: probed itself, offered to the others
        self.max_age = max_age
        # ttl -> when the probe applied was sent, for the hops whose result
        # came from another target's probe. Written by the probe threads,
        # one TTL each, read once they're all done.
        self.taken: Dict[int, float] = {}


class Monitor:
    def __init__(self, on_update: Optional[Callable[[], None]] = None,
                 recorder: "Optional[history.Recorder]" = None) -> None:
        self.on_update = on_update
        # The history database, shared by every target; None records nothing
        # (a loaded session, the self-test, most tests).
        self.recorder = recorder
        # generation -> run handle. Per generation, not one slot: a worker
        # that outlives stop() must still close its own run, after a new
        # start() has already opened the next one.
        self._rec_runs: Dict[int, Optional[int]] = {}
        self._rec_problem_seen = 0
        # Which routers answer at each hop, so a reroute is reported once and
        # a load-balanced hop isn't reported at all (see routes.py).
        self._routes = RouteTracker()
        self._recorded_route: Optional[list] = None
        self._dns_check = None          # the pending re-lookup (a Future), if any
        self._dns_next = 0.0            # monotonic time of the next one
        self._dns_failing = False

        # configuration (set on start)
        self.target_input = ""
        self.target_ip: Optional[str] = None
        self.interval = 2.5
        self.timeout_ms = 1000
        self.max_hops = 30
        self.resolve_names = True
        self.packet_size = 32
        self.send_delay_ms = 0
        self.final_hop_only = False
        self.packet_type = "icmp"   # "icmp" | "tcp" | "udp"
        self.port = 443
        self.dscp = 0               # DiffServ code point (0-63); 0 = best effort
        self.source_ip = ""         # pin the outgoing interface; "" = let the stack pick
        # Probe a hop other targets share once for all of them (sharedhops;
        # ICMP only). The broker is the process's; a test gives a monitor its own.
        self.share_hops = True
        self.hop_broker = sharedhops.BROKER
        self._share_member: Optional[sharedhops.Member] = None
        self._share_keys: Dict[int, tuple] = {}     # the last round's shared hops, for shared_hops()
        self._own_round: Dict[tuple, int] = {}      # key -> the round it last probed that hop itself
        self.ip_version = "auto"    # an IP_VERSIONS key: which of a name's addresses to probe
        self._choice_note = ""      # why the address probed isn't the one this computer would use
        self._local_ip = "0.0.0.0"
        self._tos = 0               # derived from dscp; the byte that goes on the wire
        self._payload = icmp.DEFAULT_PAYLOAD
        self.log_path = ""
        self.timeout_note = ""   # set when start() raises a too-short timeout
        self.needs_admin = False  # stopped because full TCP/UDP needs Administrator
        # Try again by itself when a start fails for a reason that can pass
        # (signed in before the network was up, a VPN not connected yet). The
        # window turns this on; the headless runner restarts its targets
        # itself. While it waits, `retrying` holds the reason.
        self.auto_retry = False
        self.retrying = ""
        self._can_retry = False
        self._start_failure = ""
        self._noted = False
        self.interval_note = ""  # set when the interval is shorter than a round can be
        self.size_note = ""      # set when an IPv6 target lowers the packet size
        self.log_note = ""       # set when the probe log could not be opened
        self._log_fh = None
        self._rotate_retry_at = 0.0  # monotonic time before which not to retry a rollover
        self._rotate_failing = False
        self._round = 0   # 0 = initial trace; 1,2,3… = monitoring rounds
        # Goes up whenever the hops' data changes: what a redraw waits for
        # (model.draw_version). Not _round, which goes up when a round
        # starts, a reply timeout before its results are in.
        self.data_version = 0
        self.alert_enabled = True
        self.alert_loss_pct = 20.0
        self.alert_latency_ms = 250.0
        self.alert_window = 20
        self.alert_sound = True
        self.alert_mos = 0.0        # 0 disables; MOS alerts BELOW this score
        self.webhook_url = ""
        self.webhook_format = "json"    # a WEBHOOK_FORMATS key
        self.webhook_remind_min = 0     # 0: no reminders
        self._alerting_since: Optional[float] = None   # monotonic; while any alert is active
        self._remind_at: Optional[float] = None

        # live state
        self.status = "Idle"
        self.route_len = 0
        self.reached_target = False
        self.running = False
        self.paused = False

        self._hops: List[Hop] = []
        self._events: Deque[Event] = deque(maxlen=1000)
        self._event_seq = 0
        self._active_alerts: Dict[Tuple[int, str], str] = {}
        self._alert_clean: Dict[Tuple[int, str], int] = {}   # clean rounds in a row, while raised
        self._unreached = 0     # rounds in a row the destination has missed
        self._grow_votes = 0    # searches in a row that found the destination farther out
        self._search_at = UNREACHED_BEFORE_GROW   # the missed-round count the next search waits for
        self._router_seen = False   # a router answered at the destination's TTL, and was acted on
        self._told_unreachable: Optional[str] = None   # the router last named as reporting "unreachable"
        self._dns_absent_since: Optional[float] = None  # when a lookup first left out the address probed
        self._dns_stay_told = False
        self._port_closed = False   # the destination's last answer was a refused TCP connection
        # When this computer's network went down (time.time()), None while
        # it's up; and rounds since, whose probes left it and got no answer.
        self._offline_since: Optional[float] = None
        self._offline_quiet = 0

        self._lock = threading.RLock()
        self._thread: Optional[threading.Thread] = None
        self._generation = 0   # bumped each start(); a worker ignores stale gens
        # Pools are created on start() and torn down on shutdown(); a Monitor
        # that never starts (e.g. the GUI's placeholder) allocates none.
        self._ping_pool: Optional[ThreadPoolExecutor] = None
        self._ping_workers = 0   # width of the live probe pool (see _ensure_pools)
        self._dns_pool: Optional[ThreadPoolExecutor] = None

    def _ensure_pools(self) -> None:
        """(Re)create the probe and DNS thread pools if absent. Lets a Monitor
        be reused after shutdown(), and keeps a never-started one pool-free.

        The probe pool is sized to ``max_hops`` so a whole route fits in ONE
        wave. It used to be a flat 16 while max_hops defaults to 30 and may go
        to 64, so any route past 16 hops silently split into two or more waves
        — and a wave costs a full reply timeout, because a silent router never
        answers. That turned the engine's core promise (a round costs about one
        timeout, not the sum) into a 2x-4x overrun on ordinary internet paths.

        Sizing to the ceiling is free: ThreadPoolExecutor spawns its threads
        lazily as work is submitted, so a 6-hop route still only ever runs six.
        """
        want = max(1, min(int(self.max_hops), MAX_HOPS_CEILING))
        if self._ping_pool is not None and self._ping_workers < want:
            # A later start() asked for a longer route than the live pool can
            # probe at once. Replace it rather than quietly serialising; the
            # old one drains its in-flight probes and exits.
            self._ping_pool.shutdown(wait=False)
            self._ping_pool = None
        if self._ping_pool is None:
            self._ping_pool = ThreadPoolExecutor(max_workers=want, thread_name_prefix="ping")
            self._ping_workers = want
        if self._dns_pool is None:
            self._dns_pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="dns")

    # --- lifecycle ---------------------------------------------------------
    def start(
        self,
        target: str,
        interval: float = 2.5,
        timeout_ms: int = 1000,
        max_hops: int = 30,
        resolve_names: bool = True,
        packet_size: int = 32,
        send_delay_ms: int = 0,
        final_hop_only: bool = False,
        packet_type: str = "icmp",
        port: int = 443,
        dscp: int = 0,
        source_ip: str = "",
        ip_version: str = "auto",
        log_path: str = "",
        alert_enabled: bool = True,
        alert_loss_pct: float = 20.0,
        alert_latency_ms: float = 250.0,
        alert_window: int = 20,
        alert_sound: bool = True,
        alert_mos: float = 0.0,
        webhook_url: str = "",
        webhook_format: str = "json",
        webhook_remind_min: int = 0,
        share_hops: bool = True,
    ) -> None:
        self.stop()
        # Every numeric option, before any is used: int(inf) raises
        # OverflowError, which nothing expects, and an infinite interval or
        # threshold would quietly do nothing. A settings file can hold
        # Infinity or 1e999 (json writes and reads both).
        for name, value in list(locals().items()):
            if isinstance(value, float) and not math.isfinite(value):
                raise ValueError(f"{name} must be a finite number, not {value}")
        self.target_input = target.strip()
        self.interval = max(0.25, float(interval))
        # Ceilings as well as floors. A timeout of 100 s made every round, and
        # closing the window, take that long; an alert window longer than the
        # samples a hop keeps (DEFAULT_HISTORY) could never fill, so it
        # silently turned every alert off.
        self.timeout_ms = max(100, min(int(timeout_ms), MAX_TIMEOUT_MS))
        self.max_hops = max(1, min(int(max_hops), MAX_HOPS_CEILING))
        self.resolve_names = bool(resolve_names)
        self.packet_size = max(0, min(int(packet_size), 1472))
        self.send_delay_ms = max(0, min(int(send_delay_ms), 1000))
        self.final_hop_only = bool(final_hop_only)
        self.packet_type = packet_type if packet_type in ("icmp", "tcp", "udp") else "icmp"
        self.port = max(1, min(int(port), 65535))
        self.dscp = max(0, min(int(dscp), 63))
        self._tos = icmp.dscp_to_tos(self.dscp)
        self.source_ip = text_option(source_ip, "source_ip")
        self.share_hops = bool(share_hops)
        version = text_option(ip_version, "ip_version").lower() or "auto"
        version = {"4": "ipv4", "6": "ipv6"}.get(version, version)
        if version not in IP_VERSIONS:
            raise ValueError(f"ip_version must be one of {', '.join(IP_VERSIONS)}, not {version!r}")
        self.ip_version = version
        self._payload = _build_payload(self.packet_size)
        self.timeout_note = ""
        self.needs_admin = False
        if (self.packet_type == "tcp" and self.timeout_ms < TCP_REFUSAL_FLOOR_MS
                and tcp_refusal_is_slow()):
            # Raise it rather than let the probe report a closed port as an
            # unreachable host. Silently overriding a setting the user typed
            # would be its own bug, so record why for the status line.
            self.timeout_note = (
                f"reply timeout raised {self.timeout_ms} -> {TCP_REFUSAL_FLOOR_MS} ms: "
                f"below that, Windows has not yet surfaced a TCP reset and a closed "
                f"port is indistinguishable from an unreachable host"
            )
            self.timeout_ms = TCP_REFUSAL_FLOOR_MS
        self.interval_note = ""
        self.size_note = ""
        if self.interval * 1000 < self.timeout_ms:
            # A round waits for every hop, so a silent one holds it to the reply
            # timeout and the next starts straight after. Silent hops are the
            # norm on real paths, and in TCP mode the floor above may set that
            # timeout to 3 s whatever the user typed: say why "every 1 s" isn't.
            self.interval_note = (
                f"probing every {self.interval:g} s, but each round waits up to "
                f"{self.timeout_ms} ms for hops that don't answer, so while one is "
                f"silent the rounds start about every {self.timeout_ms / 1000:g} s"
            )
        self.log_path = text_option(log_path, "log_path")
        self.alert_enabled = bool(alert_enabled)
        self.alert_loss_pct = max(0.0, float(alert_loss_pct))
        self.alert_latency_ms = max(0.0, float(alert_latency_ms))
        self.alert_window = max(1, min(int(alert_window), DEFAULT_HISTORY))
        self.alert_sound = bool(alert_sound)
        # MOS runs 1.0-5.0; anything above 5 would alert permanently.
        self.alert_mos = max(0.0, min(float(alert_mos), 5.0))
        self.webhook_url = text_option(webhook_url, "webhook_url")
        fmt = text_option(webhook_format, "webhook_format").lower() or "json"
        if fmt not in WEBHOOK_FORMATS:
            raise ValueError(f"webhook_format must be one of {', '.join(WEBHOOK_FORMATS)}, not {fmt!r}")
        self.webhook_format = fmt
        self.webhook_remind_min = max(0, min(int(webhook_remind_min), WEBHOOK_REMIND_MAX_MIN))
        self._alerting_since = self._remind_at = None
        self._rotate_retry_at = 0.0
        self._rotate_failing = False
        with self._lock:
            self._generation += 1
            gen = self._generation
            self._hops = []
            self.data_version += 1
            self._routes = RouteTracker()
            self._recorded_route = None
            self._dns_check = None
            self._dns_next = time.monotonic() + DNS_RECHECK_S
            self._dns_failing = False
            self._dns_absent_since = None
            self._dns_stay_told = False
            self._port_closed = False
            self._offline_since = None
            self._offline_quiet = 0
            self._events.clear()
            self._active_alerts.clear()
            self._alert_clean.clear()
            self._event_seq = 0
            self._found()
            self.route_len = 0
            self.reached_target = False
            self.target_ip = None
            self.paused = False
            self.retrying = ""
        self._open_log()
        self._ensure_pools()
        self._join_sharing(gen)
        self.running = True
        self._thread = threading.Thread(target=self._run, args=(gen,), name="monitor", daemon=True)
        self._thread.start()

    def request_stop(self) -> None:
        """Tell the worker to stop, without waiting for it. To stop several
        monitors, call this on all of them before stop() on each: a worker
        mid-round takes up to a reply timeout to wind down, and signalling
        them together makes those waits overlap instead of adding up."""
        self.running = False
        self._leave_sharing()

    def stop(self) -> None:
        self.running = False
        # First: a probe this monitor is leading for others is abandoned
        # now, so they probe the hop themselves instead of waiting it out.
        self._leave_sharing()
        t = self._thread
        if t and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=self.timeout_ms / 1000 + 2)
        self._thread = None
        self._close_log()

    def shutdown(self) -> None:
        self.stop()
        for pool in (self._ping_pool, self._dns_pool):
            if pool is not None:
                pool.shutdown(wait=False, cancel_futures=True)
        self._ping_pool = None
        self._ping_workers = 0
        self._dns_pool = None

    def _join_sharing(self, gen: int) -> None:
        """Take part in probing shared hops once (sharedhops), as run ``gen``,
        if this run can: ICMP, tracing the route."""
        self._leave_sharing()
        if self.share_hops and self.packet_type == "icmp" and not self.final_hop_only:
            member = self.hop_broker.register(gen, self.interval, self.timeout_ms / 1000)
            with self._lock:
                self._share_member = member

    def _leave_sharing(self, gen: Optional[int] = None) -> None:
        """Stop taking part; with ``gen``, only if that run is the one taking
        part (a worker ending must not take a newer run out)."""
        with self._lock:
            member = self._share_member
            if member is None or (gen is not None and member.gen != gen):
                return
            self._share_member = None
            self._share_keys = {}
        self._own_round = {}
        self.hop_broker.unregister(member)

    def shared_hops(self) -> Dict[int, int]:
        """The hops whose probe this target shares with others: TTL -> how
        many targets that one probe serves, this one included."""
        with self._lock:
            member, keys = self._share_member, self._share_keys
        if member is None:
            return {}
        counts = {ttl: self.hop_broker.sharers(key) for ttl, key in keys.items()}
        return {ttl: n for ttl, n in counts.items() if n > 1}

    def pause(self) -> None:
        """Halt probing but keep the worker thread and accumulated history.
        resume() continues without the reset a fresh start() would do."""
        self.paused = True

    def resume(self) -> None:
        self.paused = False

    # --- snapshots for the UI thread --------------------------------------
    def snapshot(self) -> Tuple[List[HopView], str, Optional[str], str]:
        with self._lock:
            views = [HopView.of(h) for h in self._hops]
            return views, self.status, self.target_ip, self.target_input

    def summary(self) -> Tuple[int, Optional[float], Optional[float], Optional[float], bool]:
        """Cheap sidebar snapshot: only the destination hop's stats, with no
        per-hop HopView allocation (the grid doesn't need the intermediate hops).
        Returns ``(n_hops, dest_loss, dest_avg, dest_jitter, reached)``; the
        dest values are None when there are no hops yet."""
        with self._lock:
            n = len(self._hops)
            if n == 0:
                return (0, None, None, None, self.reached_target)
            _, _, loss, _, avg, _, _, jitter = self._hops[-1].compute()
            return (n, loss, avg, jitter, self.reached_target)

    def hop_addresses(self) -> List[str]:
        """The routers answering at each hop now (for looking them up)."""
        with self._lock:
            return [h.address for h in self._hops if h.address]

    def routers(self) -> List[Tuple[Optional[str], Optional[float]]]:
        """Each hop's current router as (name, its own best round trip), for
        checking locations (locating.anchors). Cheap: no samples are read."""
        with self._lock:
            return [(h.hostname, h.best_by_addr.get(h.address)) for h in self._hops if h.address]

    def samples_for(self, ttl: int) -> List[Sample]:
        with self._lock:
            for h in self._hops:
                if h.ttl == ttl:
                    return list(h.samples)
        return []

    def all_samples(self) -> Dict[int, List[Sample]]:
        with self._lock:
            return {h.ttl: list(h.samples) for h in self._hops}

    def events_after(self, seq: int) -> Tuple[List[Event], int]:
        """Events with id > ``seq``, plus the newest id seen (for the caller)."""
        with self._lock:
            new = [e for e in self._events if e.seq > seq]
            last = self._event_seq - 1 if self._event_seq else seq
            return new, last

    def active_alerts(self) -> List[str]:
        with self._lock:
            return list(self._active_alerts.values())

    def start_options(self) -> dict:
        """The keyword arguments that reproduce this monitor's configured run
        through :meth:`start` -- what the GUI saves per target, so a relaunch
        restores each target as configured rather than from the toolbar."""
        return {key: getattr(self, attr) for key, attr in _START_OPTIONS.items()}

    def run_summary(self) -> dict:
        """Run conditions + the wall-clock window the current samples cover, so
        an export can document exactly how it was produced (the missing context
        that made two runs impossible to compare after the fact)."""
        with self._lock:
            times = [s.t for h in self._hops for s in h.samples]
            return {
                "version": __version__,
                "target_input": self.target_input,
                "target_ip": self.target_ip,
                "packet_type": self.packet_type,
                "port": self.port,
                "interval": self.interval,
                "timeout_ms": self.timeout_ms,
                "packet_size": self.packet_size,
                "send_delay_ms": self.send_delay_ms,
                "max_hops": self.max_hops,
                "dscp": self.dscp,
                "source_ip": self.source_ip,
                "final_hop_only": self.final_hop_only,
                "samples": max((h.sent for h in self._hops), default=0),
                "window_start": min(times) if times else None,
                "window_end": max(times) if times else None,
            }

    # --- session persistence ----------------------------------------------
    def to_dict(self) -> dict:
        """Serialisable snapshot of the whole session (config + per-hop samples
        + events) for Save. The GUI json-dumps this."""
        with self._lock:
            return {
                "app": "PingerPlot",
                "version": __version__,
                "saved_at": time.time(),
                "target_input": self.target_input,
                "target_ip": self.target_ip,
                "route_len": self.route_len,
                "reached_target": self.reached_target,
                "final_hop_only": self.final_hop_only,
                "config": {
                    "interval": self.interval,
                    "timeout_ms": self.timeout_ms,
                    "max_hops": self.max_hops,
                    "packet_size": self.packet_size,
                    "send_delay_ms": self.send_delay_ms,
                    "packet_type": self.packet_type,
                    "port": self.port,
                    "dscp": self.dscp,
                    "source_ip": self.source_ip,
                },
                "hops": [
                    {
                        "ttl": h.ttl,
                        "address": h.address,
                        "hostname": h.hostname,
                        "last_status": h.last_status,
                        "samples": [[round(s.t, 3), s.rtt] for s in h.samples],
                    }
                    for h in self._hops
                ],
                "events": [[e.seq, e.t, e.kind, e.text] for e in self._events],
            }

    def load_dict(self, data: dict) -> None:
        """Replace live state with a saved session (for offline review). Stops
        any running monitor first; the result renders through the normal
        snapshot path, just with ``running == False``.

        The file is not necessarily ours, so every field is type-checked and a
        bad one falls back to its default. Everything is parsed before any
        state changes: one non-numeric config value used to raise after the
        target, address and route length had already been replaced, leaving a
        half-loaded monitor. Raises ValueError only for something that is not
        a session object at all.
        """
        if not isinstance(data, dict):
            raise ValueError("not a PingerPlot session (expected a JSON object)")
        cfg = data.get("config")
        cfg = cfg if isinstance(cfg, dict) else {}

        def _cfg(key, conv, current, lo=None, hi=None):
            # Within the same floors and ceilings start() applies: shown and
            # exported as the session's settings, so an interval of Infinity
            # or a port of 99999 would be a header that can't be true.
            try:
                value = conv(cfg[key]) if key in cfg else current
            except (TypeError, ValueError, OverflowError):
                return current
            if isinstance(value, float) and not math.isfinite(value):
                return current
            if lo is not None:
                value = max(lo, min(value, hi))
            return value

        def _int(value) -> int:
            try:
                return int(value or 0)
            except (TypeError, ValueError, OverflowError):
                return 0

        raw_hops = data.get("hops")
        raw_hops = raw_hops if isinstance(raw_hops, list) else []
        # Clamp the ring buffers so a crafted/corrupt session can't blow up
        # memory; the most recent samples are kept.
        hops = [h for h in (hop_from_session(hd, MAX_LOAD_HISTORY)
                            for hd in raw_hops[:MAX_LOAD_HOPS]) if h is not None]
        raw_events = data.get("events")
        events: List[Event] = []
        for ev in (raw_events if isinstance(raw_events, list) else []):
            try:
                event = Event(int(ev[0]), float(ev[1]), str(ev[2]), str(ev[3]))
            except (IndexError, KeyError, ValueError, TypeError, OverflowError):
                continue
            if plausible_time(event.t):
                events.append(event)
        target = data.get("target_input")

        self.stop()
        with self._lock:
            self.target_input = "" if target is None else str(target)
            self.target_ip = opt_str(data.get("target_ip"))
            self.route_len = _int(data.get("route_len"))
            self.reached_target = bool(data.get("reached_target", False))
            self.final_hop_only = bool(data.get("final_hop_only", False))
            self.interval = _cfg("interval", float, self.interval, 0.25, float("inf"))
            self.timeout_ms = _cfg("timeout_ms", int, self.timeout_ms, 100, MAX_TIMEOUT_MS)
            self.max_hops = _cfg("max_hops", int, self.max_hops, 1, MAX_HOPS_CEILING)
            self.packet_size = _cfg("packet_size", int, self.packet_size, 0, 1472)
            self.send_delay_ms = _cfg("send_delay_ms", int, self.send_delay_ms, 0, 1000)
            packet_type = _cfg("packet_type", str, self.packet_type)
            self.packet_type = packet_type if packet_type in ("icmp", "tcp", "udp") else "icmp"
            self.port = _cfg("port", int, self.port, 1, 65535)
            self.dscp = _cfg("dscp", int, self.dscp, 0, 63)
            self.source_ip = opt_str(cfg.get("source_ip")) or ""
            self._hops = hops
            self.data_version += 1
            self._events.clear()
            self._events.extend(events)
            self._event_seq = max((e.seq + 1 for e in events), default=0)
            self._active_alerts.clear()
            self._alert_clean.clear()
            self.status = f"Loaded session: {self.target_input} [{self.target_ip}] - {len(self._hops)} hops"
        self._notify()

    # --- crash-safe probe log ---------------------------------------------
    def _open_log(self) -> None:
        self._close_log()
        self.log_note = ""
        if not self.log_path:
            return
        try:
            fresh = (not os.path.exists(self.log_path)) or os.path.getsize(self.log_path) == 0
            self._log_fh = open(self.log_path, "a", encoding="utf-8", newline="")
            if fresh:
                self._log_fh.write("epoch,iso_time,round,hop,ip,rtt_ms,status\n")
                self._log_fh.flush()
        except OSError as exc:
            self._log_fh = None
            # NOT self.status: _open_log runs inside start(), and the first
            # thing the worker does is set "Resolving ...", so this survived a
            # few milliseconds and was gone. The run then looked entirely
            # normal while writing nothing -- which is the failure the
            # unattended mode exists to avoid. Same treatment as timeout_note:
            # timestamped in the Events tab, where it stays.
            self.log_note = (f"Probe logging DISABLED - cannot open "
                             f"{self.log_path}: {exc}")

    def _close_log(self) -> None:
        fh = self._log_fh
        self._log_fh = None
        if fh is not None:
            try:
                fh.close()
            except OSError:
                pass

    def _log_probe(self, ttl: int, r: icmp.PingResult, sent: Optional[float] = None) -> None:
        fh = self._log_fh
        if fh is None:
            return
        now = time.time() if sent is None else sent
        iso = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(now))
        # Microsecond precision, trailing zeros dropped: the POSIX and TCP/UDP
        # timings are sub-millisecond (".0f" logged a 0.17 ms LAN hop as 0),
        # while Windows ICMP's whole milliseconds still log exactly as before.
        rtt = "" if r.rtt_ms is None else f"{r.rtt_ms:.3f}".rstrip("0").rstrip(".")
        try:
            fh.write(f"{now:.3f},{iso},{self._round},{ttl},{r.address or ''},{rtt},{r.status}\n")
            fh.flush()
        except (OSError, ValueError):
            # ValueError is "I/O operation on closed file". stop() joins the
            # worker with a bounded timeout and then closes the log regardless,
            # so a probe that outlived the join can still be holding this
            # handle. Losing one line to a shutdown race is fine; letting it
            # escape is not — it aborts the round and surfaces as
            # "Monitor error" for what is a benign teardown.
            return
        self._rotate_log_if_needed()

    def _rotate_log_if_needed(self) -> None:
        """Roll the probe CSV over once it passes MAX_LOG_BYTES so an unattended
        multi-week run can't fill the disk. Keeps a single backup
        (``log.csv`` -> ``log.1.csv``); best-effort, skipped on any error."""
        fh = self._log_fh
        if fh is None:
            return
        try:
            if fh.tell() < MAX_LOG_BYTES:
                return
        except (OSError, ValueError):
            return   # same shutdown race as _log_probe: tell() on a closed file
        now = time.monotonic()
        if now < self._rotate_retry_at:
            # A rollover just failed. Keep appending rather than close, fail
            # and reopen on every probe until whatever holds the file lets go.
            return
        self._close_log()
        root, ext = os.path.splitext(self.log_path)
        try:
            # os.replace overwrites an existing backup atomically, so the old
            # backup is only lost if the rollover actually happens.
            os.replace(self.log_path, f"{root}.1{ext}")
        except OSError as exc:
            # On Windows this is the CSV (or its backup) being open in Excel.
            self._rotate_retry_at = now + LOG_ROTATE_RETRY_S
            if not self._rotate_failing:
                self._rotate_failing = True
                self._log_event(
                    "warn",
                    f"Probe log rollover failed ({exc}); still appending to "
                    f"{self.log_path} past the {MAX_LOG_BYTES // (1024 * 1024)} MB "
                    f"cap, retrying every {LOG_ROTATE_RETRY_S:.0f}s")
        else:
            self._rotate_retry_at = 0.0
            if self._rotate_failing:
                self._rotate_failing = False
                self._log_event("info", f"Probe log rolled over to {root}.1{ext}")
        self._open_log()   # reopen (writes a new header if the rollover happened)
        if self._log_fh is None:
            # _open_log's note is otherwise only read at start-up, so logging
            # would stop here mid-run with nothing saying so.
            self._log_event("warn", self.log_note)

    # --- worker ------------------------------------------------------------
    def _notify(self) -> None:
        if self.on_update is not None:
            try:
                self.on_update()
            except Exception:
                pass

    def _set_status(self, text: str, gen: Optional[int] = None) -> None:
        """``gen`` is the caller's run generation: a worker that outlived
        stop()'s join must not overwrite the status of the run replacing it."""
        if gen is not None and gen != self._generation:
            return
        self.status = text
        self._notify()

    def _log_event(self, kind: str, text: str, where: Optional[list] = None) -> None:
        """``where``: for an alert, the path's places (trouble.PlaceRow), for
        the webhook."""
        with self._lock:
            ev = Event(self._event_seq, time.time(), kind, text)
            self._event_seq += 1
            self._events.append(ev)
        if self.recorder is not None:
            self.recorder.event(self._rec_runs.get(self._generation), ev.t, kind, text)
        if kind == "alert":
            self._beep()
        if kind in ("alert", "clear"):
            self._fire_webhook(kind, text, where)

    def _beep(self) -> None:
        if self.alert_sound and winsound is not None:
            try:
                winsound.MessageBeep(winsound.MB_ICONHAND)
            except Exception:
                pass

    def _fire_webhook(self, kind: str, text: str, where: Optional[list] = None) -> None:
        """Notify a configured webhook (off the worker thread) when a
        destination alert raises or clears, or is still raised (_remind)."""
        url = self.webhook_url
        if not url:
            return
        payload = {
            "app": "PingerPlot",
            "event": kind,            # "alert" | "clear" | "reminder"
            "target": self.target_input,
            "target_ip": self.target_ip,
            "text": text,
            "time": time.time(),
        }
        if where is not None:
            payload["where"] = [{"place": r.place, "hops": list(r.ttls),
                                 "delay_added_ms": round(r.delay_added, 1),
                                 "loss_starts_pct": round(r.loss_starts, 1)} for r in where[:8]]
        threading.Thread(target=self._deliver_webhook, args=(url, payload, self.webhook_format),
                         name="webhook", daemon=True).start()

    def _deliver_webhook(self, url: str, payload: dict, fmt: str = "json") -> None:
        error = send_webhook(url, payload, fmt)
        if error:
            # "warn", not "alert": it must not beep, and it must not fire the
            # webhook that just failed.
            self._log_event("warn", f"Webhook to {_webhook_host(url)} failed "
                                    f"({payload.get('event')}): {error}")

    def _alive(self, gen: int) -> bool:
        """True while ``gen`` is still the active run (and we haven't stopped).
        Workers test this instead of ``running`` so a slow worker from a prior
        start() can't keep mutating state once a new run has begun."""
        return self.running and gen == self._generation

    def _run(self, gen: int) -> None:
        try:
            self._begin_recording(gen)
            self._noted = False
            self._start_failure = ""
            delay = RETRY_DELAY_S
            while True:
                route_len = self._start_up(gen)
                if route_len:
                    break
                if not (self.auto_retry and self._can_retry and self._alive(gen)):
                    if gen == self._generation:
                        self.running = False
                    return
                self.retrying = self.status
                wait = f"{delay:.0f} s" if delay < 120 else f"{delay / 60:.0f} min"
                self._set_status(f"{self.retrying.rstrip('.')}. Trying again in {wait}.", gen)
                self._notify()
                self._interruptible_sleep(delay, gen)
                if not self._alive(gen):
                    return
                delay = min(delay * 2, RETRY_DELAY_MAX_S)
            if self.retrying:
                self.retrying = ""
                self._log_event("info", f"{self.target_input} could be started: monitoring")

            while self._alive(gen):
                t0 = time.perf_counter()
                if self.paused:
                    self._set_status(f"Paused - {self.target_input} [{self.target_ip}] "
                                     f"({len(self._hops)} hops, numbers kept)", gen)
                    self._notify()
                    self._interruptible_sleep(self.interval, gen)
                    continue
                route_len = self._check_dns(route_len, gen)
                if not self._alive(gen):
                    break
                route_len = self._probe_round(route_len, gen)
                if not self._alive(gen):
                    break       # stopped or superseded mid-round: judge nothing
                self._record_route(route_len, gen)
                self._evaluate_alerts(route_len)
                self._remind()
                self._check_recorder()
                self._set_status(self._monitor_status(route_len), gen)
                self._notify()
                self._interruptible_sleep(self.interval - (time.perf_counter() - t0), gen)
        except Exception as exc:  # never let the worker die silently
            logging.getLogger("pingerplot.monitor").exception("the monitor for %s stopped", self.target_input)
            self._set_status(f"Monitor error: {exc!r}", gen)
        finally:
            if gen == self._generation:   # don't clobber a newer run's flag
                self.running = False
                self.retrying = ""
            self._leave_sharing(gen)
            self._end_recording(gen)
            self._notify()

    def _start_up(self, gen: int) -> int:
        """Everything before the first round: the name, the source address,
        the capture, the first trace. Returns the route's length, or 0 when
        monitoring can't begin: the status then says why, and ``_can_retry``
        whether waiting could change that."""
        self._can_retry = True
        self._set_status(f"Resolving {self.target_input}...", gen)
        try:
            ip = self._choose_address()
        except OSError as exc:
            why = f"Cannot resolve '{self.target_input}'{self._wanted()}: {exc.strerror or exc}"
            # An event as well as the status: a name that stopped
            # resolving at 3 a.m. belongs in the history.
            return self._cant_start(why, gen)
        # Resolution is the one step stop()'s join cannot bound: with DNS
        # down it can outlast the join, and a new start() may have begun
        # in the meantime. Its answer is not this run's to record.
        with self._lock:
            if gen != self._generation:
                return 0
            self.target_ip = ip
        if self.recorder is not None:
            self.recorder.set_target_ip(self._rec_runs.get(gen), ip)
        if self.packet_type == "icmp" and inet.is_v6(ip) and self.packet_size > MAX_PAYLOAD_V6:
            # Known only now the address is: lowered rather than sent in
            # fragments, which some paths drop, and said, as the timeout's
            # floor is. TCP sends no payload and UDP isn't sent over IPv6.
            self.size_note = (
                f"packet size lowered {self.packet_size} -> {MAX_PAYLOAD_V6} bytes: over IPv6 "
                f"that is the most a 1500-byte link carries in one packet (40-byte header, "
                f"8 of ICMPv6), and IPv6 routers never fragment")
            self.packet_size = MAX_PAYLOAD_V6
            self._payload = _build_payload(self.packet_size)

        if not self._noted:             # once a run, however many tries it takes to start
            self._noted = True
            if self.timeout_note:
                # Timestamped in the Events tab rather than appended to the
                # status line, which would repeat it on every round.
                self._log_event("info", self.timeout_note)
            if self.interval_note:
                self._log_event("info", self.interval_note)
            if inet.is_v6(ip) and not self._needs_capture():
                self._log_event("info", V6_EXPERIMENTAL)
            if self.size_note:
                self._log_event("info", self.size_note)
            if self.log_note:
                self._log_event("warn", self.log_note)
            if self._choice_note:
                self._log_event("info", self._choice_note)

        if self._needs_capture() and inet.is_v6(self.target_ip):
            # These modes read the routers' errors from a receive-all
            # capture, and the one here is IPv4's; an IPv6 one can only be
            # tested elevated, so not yet. Refused here, as a missing
            # Administrator is, rather than traced as hop after silent hop.
            self._can_retry = False
            if self.ip_version == "ipv6" and not _is_address(self.target_input):
                fix = "Switch to ICMP, use TCP with Destination only, or set IP version to IPv4."
            else:
                fix = "Switch to ICMP or use TCP with Destination only."
            self._set_status(f"Full {self.packet_type.upper()} traceroute over IPv6 isn't "
                             f"supported yet. {fix}", gen)
            return 0

        # An explicit source pins the outgoing interface -- the point of
        # the setting on a multi-homed box, where the route table would
        # otherwise decide for you and you could not ask "what does this
        # path look like from the other VLAN".
        if self.source_ip:
            # Checked here, in every mode, because each mode otherwise
            # failed with the wrong explanation: ICMP traced nothing and
            # blamed the target, TCP/UDP's capture bind failed and blamed
            # a lack of Administrator.
            problem = tcpudp.source_problem(self.source_ip)
            if problem:
                # Worth trying again: the address may be a VPN's or a dock's.
                return self._cant_start(
                    f"Source IP {self.source_ip} is not an address on this machine "
                    f"({problem}). Fix the source address in its settings, or leave it blank.",
                    gen, event=False)
            if inet.family(self.source_ip) != inet.family(self.target_ip):
                # Both backends would refuse every probe from it; saying
                # why once beats a trace of "source not on this machine".
                self._can_retry = False
                return self._cant_start(
                    f"Source and target IP versions differ: {self.source_ip} is "
                    f"{_version_of(self.source_ip)} and {self.target_ip} is "
                    f"{_version_of(self.target_ip)}. Choose a source address of the same "
                    f"version, or leave it blank.", gen, event=False)
        try:
            self._local_ip = self.source_ip or tcpudp.local_ip_for(self.target_ip)
        except OSError as exc:
            # No route: cable out, Wi-Fi down, or signed in before the
            # network was up. Said as such, because every mode otherwise
            # blamed something else (see the source check above).
            return self._cant_start(f"No route to {self.target_ip} from this computer "
                                    f"({exc.strerror or exc}). Check the network connection.", gen)
        if self._needs_capture() and not tcpudp.capture_supported(self._local_ip):
            kind = self.packet_type.upper()
            # The option names are the Settings page's. Elevation is the
            # fix only where the capture exists: SIO_RCVALL is Windows'.
            if sys.platform == "win32":
                self.needs_admin = True     # the window offers to restart elevated
                why = (f"Full {kind} traceroute needs Administrator (raw capture). Run "
                       "PingerPlot as administrator, switch")
            else:
                why = (f"Full {kind} traceroute is Windows-only for now: the raw capture it "
                       "uses doesn't exist here. Switch")
            self._can_retry = False         # waiting won't grant Administrator
            self._set_status(why + " to ICMP, or use TCP with Destination only.", gen)
            return 0

        if self.final_hop_only:
            with self._lock:
                self._ensure_hop(1)
                self.route_len = 1
            route_len = 1
        else:
            self._set_status(f"Tracing route to {self.target_input} [{self.target_ip}]...", gen)
            route_len = self._trace(gen)
            if not self._alive(gen):
                return 0
            if route_len == 0:
                return self._cant_start(
                    f"No reply from {self.target_input} - target may block ICMP or be down.",
                    gen, event=False)
        return route_len

    def _choose_address(self) -> str:
        """The address to probe. A typed address is probed as typed. For a
        name, Auto takes the first address the resolver gives for both
        families: the system's own preference (RFC 6724), so the probes go
        where a program connecting to the name goes, IPv6 included when
        this computer would use it. Auto with a source address chosen keeps
        to that address's family: no other can leave from it. Raises
        OSError when there's no such address."""
        self._choice_note = ""
        if _is_address(self.target_input):
            return inet.show(self.target_input)
        family = self._family_wanted()
        addrs = _addresses_of(self.target_input, family)
        if not addrs:
            raise OSError("no address")
        if family == socket.AF_UNSPEC and self._needs_capture() and inet.is_v6(addrs[0]):
            # Not over IPv6 yet (see _start_up), and these modes always
            # probed IPv4: a name that has an IPv4 address keeps being
            # probed there, and the event says it isn't what this
            # computer would use.
            v4 = next((a for a in addrs if not inet.is_v6(a)), None)
            if v4 is not None:
                self._choice_note = (
                    f"Full {self.packet_type.upper()} traceroute over IPv6 isn't supported yet: "
                    f"probing {self.target_input}'s IPv4 address {v4}, though this computer "
                    f"would use {addrs[0]}")
                return v4
        return addrs[0]

    def _needs_capture(self) -> bool:
        """Whether this mode reads the routers' errors from the raw capture:
        TCP and UDP, except TCP to the destination only."""
        return self.packet_type != "icmp" and not (
            self.final_hop_only and self.packet_type == "tcp")

    def _family_wanted(self) -> int:
        family = IP_VERSIONS.get(self.ip_version, socket.AF_UNSPEC)
        if family == socket.AF_UNSPEC and self.source_ip:
            return inet.family(self.source_ip)
        return family

    def _wanted(self) -> str:
        """For a message: which family is asked for, when only one will do."""
        family = self._family_wanted()
        if family == socket.AF_UNSPEC:
            return ""
        return f" to an {'IPv6' if family == socket.AF_INET6 else 'IPv4'} address"

    def _cant_start(self, why: str, gen: int, event: bool = True) -> int:
        """A start that failed for a reason that can pass. The event is
        logged once for a reason, not once a try."""
        if event and why != self._start_failure:
            self._log_event("warn", why)
        self._start_failure = why
        self._set_status(why, gen)
        return 0

    # --- history -------------------------------------------------------------
    def _begin_recording(self, gen: int) -> None:
        if self.recorder is None:
            return
        options = self.start_options()
        # Never into the history file: a webhook URL can carry a secret
        # (Slack, Teams and ntfy put it in the path). Whether one was set is
        # all an investigation needs.
        options["webhook_url"] = bool(options.get("webhook_url"))
        self._rec_runs[gen] = self.recorder.begin_run(
            self.target_input, self.packet_type,
            None if self.packet_type == "icmp" else self.port, options)
        self._check_recorder()

    # --- following the target's name -----------------------------------------
    def _check_dns(self, route_len: int, gen: int) -> int:
        """Every DNS_RECHECK_S, look a hostname target up again (on the DNS
        pool, so a slow resolver never holds up a round) and follow it if the
        address being probed is no longer one it resolves to."""
        if _is_address(self.target_input) or self._dns_pool is None:
            return route_len
        fut = self._dns_check
        if fut is None:
            if time.monotonic() >= self._dns_next:
                # Within the family being probed: a name that also has
                # addresses of the other is not a move.
                self._dns_check = self._dns_pool.submit(_addresses_of, self.target_input,
                                                        inet.family(self.target_ip))
            return route_len
        if not fut.done():
            return route_len
        self._dns_check = None
        self._dns_next = time.monotonic() + DNS_RECHECK_S
        try:
            addrs = fut.result()
        except OSError as exc:
            if not self._dns_failing:
                self._dns_failing = True
                self._log_event("warn", f"Can't look up {self.target_input} again "
                                        f"({exc.strerror or exc}); still probing {self.target_ip}")
            return route_len
        if self._dns_failing:
            self._dns_failing = False
            self._log_event("info", f"{self.target_input} can be looked up again")
        if not addrs or self.target_ip in addrs:
            self._dns_absent_since = None
            return route_len
        now = time.monotonic()
        if self._dns_absent_since is None:
            self._dns_absent_since = now
        if not (self._gone_quiet(route_len) or now - self._dns_absent_since >= DNS_FOLLOW_AFTER_S):
            if not self._dns_stay_told:
                self._dns_stay_told = True      # once: a pooled name says this every lookup
                self._log_event("info", f"{self.target_input} now resolves to {', '.join(addrs)}; "
                                        f"staying with {self.target_ip} while it answers")
            return route_len
        return self._follow(addrs, gen)

    def _gone_quiet(self, route_len: int) -> bool:
        """Whether the destination had been answering and has now missed
        several probes in a row."""
        with self._lock:
            if not 1 <= route_len <= len(self._hops):
                return False
            dest = self._hops[route_len - 1]
            return (dest.answered and dest.sent >= UNREACHED_BEFORE_GROW
                    and dest.recent_received(UNREACHED_BEFORE_GROW) == 0)

    def _follow(self, addrs: List[str], gen: int) -> int:
        """The name moved: say so, start a new recorded run for the new
        address, and trace the route to it from scratch."""
        old, new = self.target_ip, addrs[0]
        self._dns_absent_since = None
        self._dns_stay_told = False
        self._port_closed = False
        self._log_event("route", f"{self.target_input} now resolves to {', '.join(addrs)} "
                                 f"(was {old}); following it to {new}")
        # A run per destination, so every run in the history has one address.
        self._end_recording(gen)
        self._begin_recording(gen)
        if self.recorder is not None:
            self.recorder.set_target_ip(self._rec_runs.get(gen), new)
        with self._lock:
            if gen != self._generation:
                return 0
            self.target_ip = new
            self._hops = []
            self.data_version += 1
            self._routes = RouteTracker()
            self._recorded_route = None
            self.reached_target = False
            self._found()
            self.route_len = 0
        self._retire_alerts(keep_ttl=None, reason=f"{self.target_input} moved to {new}")
        if self.final_hop_only:
            with self._lock:
                self._ensure_hop(1)
                self.route_len = 1
            return 1
        self._set_status(f"Tracing route to {self.target_input} [{new}]...", gen)
        route_len = self._trace(gen)
        # Nothing answered yet: keep probing every hop, and the round logic
        # settles the length once the destination replies.
        return route_len or self.max_hops

    def _record_route(self, route_len: int, gen: int) -> None:
        """Tell the history when the route differs from the one it has: the
        first round, a reroute, a newly seen load-balanced router, a route
        that got longer or shorter."""
        if self.final_hop_only:
            return
        self._routes.trim(route_len)
        route = self._routes.signature(route_len)
        if route != self._recorded_route and any(route):
            self._recorded_route = route
            if self.recorder is not None:
                self.recorder.route(self._rec_runs.get(gen), time.time(), route)

    def set_recorder(self, recorder: "Optional[history.Recorder]") -> None:
        """Start or stop recording a target that may already be running (the
        Settings page's switch): the run in progress closes in the old
        recorder and carries on in the new one."""
        if recorder is self.recorder:
            return
        gen = self._generation
        self._end_recording(gen)
        self.recorder = recorder
        self._rec_problem_seen = 0        # say what's wrong with the new one, if anything
        self._recorded_route = None       # so the new one learns the current route
        if recorder is not None and self.running:
            self._begin_recording(gen)
            if self.target_ip:
                recorder.set_target_ip(self._rec_runs.get(gen), self.target_ip)

    def _end_recording(self, gen: int) -> None:
        handle = self._rec_runs.pop(gen, None)
        if self.recorder is not None and handle is not None:
            self.recorder.end_run(handle)

    def _check_recorder(self) -> None:
        """Put a new recording problem (or its recovery) in this target's
        Events, once."""
        rec = self.recorder
        if rec is not None and rec.problem_seq != self._rec_problem_seen:
            self._rec_problem_seen = rec.problem_seq
            self._log_event(rec.problem_kind, rec.problem)

    def _monitor_status(self, route_len: int) -> str:
        proto = self.packet_type.upper()
        if self.packet_type != "icmp":
            proto += f":{self.port}"
        if self.dscp:
            proto += f" DSCP {self.dscp}"
        if self.source_ip:
            proto += f" from {self.source_ip}"
        scope = "destination only" if self.final_hop_only else f"{route_len} hops"
        base = f"Monitoring {self.target_input} [{self.target_ip}] via {proto} - {scope}"
        if self._offline_since is not None:
            base += " (this computer's network is down: alerts held)"
        elif not self.reached_target:
            base += " (destination not answering)"
        n_alerts = len(self._active_alerts)
        if n_alerts:
            base += f"  -  {n_alerts} active alert{'s' if n_alerts != 1 else ''}"
        return base

    def _ensure_hop(self, ttl: int) -> Hop:
        # Caller holds the lock. Hops are stored densely, index == ttl-1.
        while len(self._hops) < ttl:
            self._hops.append(Hop(len(self._hops) + 1))
        return self._hops[ttl - 1]

    def _apply_probe(self, ttl: int, r: icmp.PingResult, gen: int,
                     sent: Optional[float] = None) -> None:
        """Record one probe result and react to any route change at this hop.
        A result carrying a superseded generation is dropped, so a slow worker
        from a previous start() cannot corrupt the freshly-reset new run.

        ``sent`` is when the probe went out. A round's results are applied
        together once the slowest is in, so stamping them then put every
        sample, CSV row and history row up to one reply timeout late (1 s in
        ICMP whenever a hop is silent, 3 s in TCP), to the millisecond."""
        if sent is None:
            sent = time.time()
        with self._lock:
            if gen != self._generation:
                return
            hop = self._ensure_hop(ttl)
            # The hop's own responder: a router answering "TTL exceeded", or
            # the destination (which may have refused a TCP connection: no
            # round trip, but it answered). Not a router reporting the
            # destination unreachable, which isn't this hop's router.
            hop.record(r.rtt_ms, r.address if (r.responded or r.reached) else None, r.status, sent)
            if r.reached:
                hop.answered = True
            self.data_version += 1
            handle = self._rec_runs.get(gen)
        if self.recorder is not None:
            self.recorder.probe(handle, sent, self._round, ttl, r.address, r.rtt_ms, r.status)
        self._log_probe(ttl, r, sent)
        if r.reached:
            self.reached_target = True
        if r.responded:
            self._maybe_resolve(ttl, r.address)

    def _trace(self, gen: int) -> int:
        """Walk TTLs upward, TRACE_WAVE at a time, until a wave reaches the
        destination or a router reports it unreachable. Returns route length
        (the lowest TTL that reached the target), the deepest responding TTL
        if the destination never replies, or 0 if nothing answered at all.

        Each wave's results are taken in TTL order and stop where a probe
        one at a time would have stopped: the replies from past that point
        (the destination answers every TTL beyond its distance) are not
        recorded, as a search's aren't (_extend)."""
        self._round = 0
        reached_ttl = 0
        deepest = 0
        lo = 1
        while lo <= self.max_hops and self._alive(gen):
            hi = min(lo + TRACE_WAVE - 1, self.max_hops)
            self._set_status(f"Tracing route... hops {lo}-{hi}", gen)
            sent = time.time()
            results = self._gather_range(lo, hi, gen)
            ended = False
            for ttl in range(lo, hi + 1):
                if not self._alive(gen):
                    break
                r = results.get(ttl) or icmp.PingResult(icmp.IP_REQ_TIMED_OUT, None, None, False)
                self._apply_probe(ttl, r, gen, sent)
                if r.responded:
                    deepest = ttl
                self._set_status(f"Tracing route... hop {ttl}: {(r.responded and r.address) or '*'}", gen)
                if r.reached:
                    reached_ttl = ttl
                    ended = True
                    break
                if self._unreachable(r):
                    # Every deeper TTL gets the same answer from the same
                    # router: carrying on listed it at each of them, to
                    # max_hops.
                    self._note_unreachable(r)
                    ended = True
                    break
            if ended:
                break
            lo = hi + 1

        route_len = reached_ttl or deepest
        with self._lock:
            if gen != self._generation:
                # Superseded: the hop list now belongs to the new run, and an
                # aborted trace's route_len of 0 would delete all of it.
                return 0
            del self._hops[route_len:]  # trim trailing all-timeout hops
            self.route_len = route_len
        return route_len

    def _do_probe(self, ttl: int, ip_ttl: Optional[int] = None) -> icmp.PingResult:
        """One probe via the configured backend. ``ip_ttl`` overrides the IP TTL
        (used for final-hop-only, which pings the destination at full TTL)."""
        actual_ttl = ttl if ip_ttl is None else ip_ttl
        if self.packet_type == "icmp":
            return icmp.ping(self.target_ip, actual_ttl, self.timeout_ms,
                             self._payload, self._tos, self.source_ip or None)
        return tcpudp.probe(
            self.target_ip, actual_ttl, self.timeout_ms,
            self.packet_type, self.port, self._local_ip, self._payload, self._tos,
            strict_source=bool(self.source_ip),
        )

    def _follow_local_ip(self) -> None:
        """TCP and UDP probes leave from, and their replies are captured on,
        this computer's address toward the target. It was read once, at the
        start: a laptop moved from Wi-Fi to a dock, or a VPN coming up, left
        every later round binding an address that was gone, so the capture
        failed, the round fell back to one hop at a time (15 hops at 3 s
        each), the routers read 100% loss, and nothing said why. Asked again
        each round (no packet is sent to ask), unless the user chose it."""
        if self.source_ip or not self.target_ip:
            return
        try:
            now = tcpudp.local_ip_for(self.target_ip)
        except OSError:
            return                      # no route this instant: the probes will say so
        if now != self._local_ip:
            if self._local_ip and not inet.unspecified(self._local_ip):
                self._log_event("info", f"This computer's address toward {self.target_input} changed "
                                        f"from {self._local_ip} to {now}; probing from {now}")
            self._local_ip = now

    def _gather_range(self, lo: int, hi: int, gen: Optional[int] = None,
                      shared: Optional[_RoundShare] = None) -> Dict[int, icmp.PingResult]:
        """Probe TTLs lo..hi. ICMP fans out across the pool (honouring send
        delay); TCP/UDP go through one parallel round on a shared capture socket
        (~one timeout total instead of the sum).

        ``gen`` is the caller's run generation, so the submit loop can stop for
        the same reason the rest of the worker does. Optional only because a
        test may call this directly with no run in progress. ``shared``: the
        round's hops shared with other targets (ICMP only), each got through
        the broker on its probe thread, so waiting for another target's probe
        overlaps the rest of the round as a probe does."""
        if self.packet_type != "icmp":
            self._follow_local_ip()
            return tcpudp.probe_path(self.target_ip, range(lo, hi + 1), self.timeout_ms,
                                     self.packet_type, self.port, self._local_ip,
                                     self._payload, self._tos,
                                     strict_source=bool(self.source_ip))
        results: Dict[int, icmp.PingResult] = {}
        if self._ping_pool is None:     # pools torn down (e.g. mid-shutdown)
            return {ttl: icmp.PingResult(icmp.IP_REQ_TIMED_OUT, None, None, False)
                    for ttl in range(lo, hi + 1)}
        futures = {}
        for ttl in range(lo, hi + 1):
            # _alive(gen), not running: a superseded worker sees running ==
            # True again the moment a new start() flips it, and would keep
            # submitting probes for a run that is over. _apply_probe's
            # generation check discards the results, so this only ever cost a
            # few wasted probes -- but every other loop in the worker uses
            # _alive, and one that does not is the kind of inconsistency
            # somebody later reads as significant.
            if not (self._alive(gen) if gen is not None else self.running):
                break
            if shared is not None and ttl in shared.keys:
                futures[ttl] = self._ping_pool.submit(self._shared_probe, ttl, shared)
            else:
                futures[ttl] = self._ping_pool.submit(self._do_probe, ttl)
            if self.send_delay_ms and ttl < hi:
                time.sleep(self.send_delay_ms / 1000.0)
        for ttl, fut in futures.items():
            try:
                results[ttl] = fut.result()
            except Exception:
                results[ttl] = icmp.PingResult(icmp.IP_REQ_TIMED_OUT, None, None, False)
        return results

    def _shared_probe(self, ttl: int, share: _RoundShare) -> icmp.PingResult:
        """A shared hop's result for this round: another target's probe, or
        this monitor's own (sharedhops.SharedHops.probe)."""
        key = share.keys[ttl]
        router = key[-1][-1]        # a key ends with the routers up to its hop
        r, sent = self.hop_broker.probe(share.member, key, router, lambda: self._do_probe(ttl),
                                        max_age=share.max_age, timeout_s=self.timeout_ms / 1000,
                                        own=ttl in share.own)
        if sent is not None:
            share.taken[ttl] = sent
        return r

    def _share_plan(self, route_len: int, gen: int) -> Optional[_RoundShare]:
        """The hops this round can share with other targets, or None. From
        hop 1 on, every hop whose router this monitor knows for certain (one
        router, nothing new on probation there), up to the one before the
        destination: a silent or load-balanced hop could be different routers
        for different targets, so it ends the shared part. A hop is keyed by
        the settings that change what a probe measures (the source address
        and this computer's address toward the target, the packet's size and
        DSCP, the reply timeout), its TTL, and the routers up to it."""
        member = self._share_member
        if member is None or member.gen != gen:
            return None
        base = (self.source_ip, self._local_ip, self.packet_size, self._tos, self.timeout_ms)
        keys: Dict[int, tuple] = {}
        path: List[str] = []
        for ttl in range(1, route_len):
            address = self._routes.settled(ttl)
            if address is None or address == self.target_ip:
                break
            path.append(address)
            keys[ttl] = base + (ttl, tuple(path))
        with self._lock:
            self._share_keys = keys
        if not keys:
            return None
        own = set()
        last = self._own_round
        self._own_round = {key: last.get(key, self._round) for key in keys.values()}
        for ttl, key in keys.items():
            every, slot = self.hop_broker.turn(member, key)
            if sharedhops.due(self._round, self._own_round[key], every, slot):
                own.add(ttl)
                self._own_round[key] = self._round
        return _RoundShare(member, keys, own, sharedhops.FRESH * self.interval)

    def _probe_round(self, route_len: int, gen: int) -> int:
        """One monitoring round across all hops. Returns the (possibly adjusted)
        route length so the caller tracks grow/shrink continuously."""
        self._round += 1
        sent = time.time()
        if self.final_hop_only:
            r = self._do_probe(1, ip_ttl=FINAL_HOP_TTL)
            if self._held({1: r}, sent):
                return 1
            self._apply_probe(1, r, gen, sent)
            self._note_port(r)
            return 1

        share = self._share_plan(route_len, gen)
        # With nothing to share, the round is the same call it always was.
        results = (self._gather_range(1, route_len, gen) if share is None
                   else self._gather_range(1, route_len, gen, share))
        taken = share.taken if share is not None else {}
        if taken and any(icmp.failed_here(r) for ttl, r in results.items() if ttl not in taken):
            # This computer couldn't send a probe of its own: its network may
            # be going down, and another target's result from a moment ago
            # would read as the path still answering. Holding the round
            # (_held) is judged on what this monitor's own probes get.
            results.update(self._gather_range(min(taken), max(taken), gen))
            taken = {}
        if self._alive(gen) and self._held(results, sent):
            return route_len
        min_reached: Optional[int] = None
        for ttl in range(1, route_len + 1):
            if not self._alive(gen):    # stop()/superseded during the round:
                break                   # don't keep recording a stale round
            r = results.get(ttl)
            if r is None:
                r = icmp.PingResult(icmp.IP_REQ_TIMED_OUT, None, None, False)
            # Another target's probe is stamped with when it was sent.
            self._apply_probe(ttl, r, gen, taken.get(ttl, sent))
            if r.reached and min_reached is None:
                min_reached = ttl

        if self._alive(gen):
            for change in self._routes.observe(
                    {ttl: (results[ttl].address if ttl in results and results[ttl].responded else None)
                     for ttl in range(1, route_len + 1)}):
                self._log_event("route" if change.kind == "reroute" else "info", change.text)
            self._note_unreachable(results.get(route_len))
            self._note_port(results.get(route_len))

        if min_reached is not None:
            self._found()
            if min_reached < route_len:
                return self._shrink_route(route_len, min_reached, gen)
            return route_len

        # Destination missed this round. If we have ever reached it, the route
        # may have grown; otherwise it is ordinary loss and the alert path deals
        # with it.
        if self.reached_target:
            self._unreached += 1
            behind_a_router = self._a_router(results.get(route_len))
            # A router newly answering where the destination did is worth a
            # search now, whatever the back-off says: once.
            news = behind_a_router and not self._router_seen and self._unreached >= UNREACHED_BEFORE_GROW
            if self._unreached >= self._search_at or news:
                self._router_seen = self._router_seen or behind_a_router
                grown = self._grow_route(route_len, gen, behind_a_router)
                if grown:
                    self._found()
                    return grown
                if self._grow_votes:
                    self._search_at = self._unreached + 1     # it answered from farther out: ask again
                else:
                    self._search_at = self._unreached + min(self._unreached, SEARCH_GAP_MAX)
        else:
            # It has never answered: down since before we started, or it
            # ignores pings. The rounds only go as far as the last router
            # that answered the first trace, so without this a target that
            # was down at the start was never seen to come back.
            self._unreached += 1
            if self._unreached >= self._search_at:
                found = self._first_contact(route_len, gen)
                if found:
                    self._found()
                    return found
                self._search_at = self._unreached + min(self._unreached, SEARCH_GAP_MAX)
        return route_len

    # --- this computer's own network ------------------------------------------
    def _held(self, results: Dict[int, icmp.PingResult], sent: float) -> bool:
        """Whether a round is held back because this computer's network is
        down. Sleep, wake and a Wi-Fi drop failed every probe of every target
        here, which read as loss on all of them at once: a loss alert each,
        with its sound, notification and webhook.

        A held round is in the probe CSV, with the status each probe got,
        and nowhere else: not in the hops' samples (statistics and the alert
        window), not in the history (whose loss it would be), not in the
        route or the search for a missing destination. What the path did
        then is unknown, not lost; the down and back events say why the
        record has a gap. The rounds are held until something on the path
        answers again (hop 1, usually), so the minute after a reconnect that
        waits on DHCP or ARP doesn't count either, or until the probes have
        left this computer for an alert window of rounds with nothing
        answering: that is no longer this computer's network."""
        answered = any(r.responded or r.reached for r in results.values())
        if self._offline_since is None:
            why = None if answered else self._cut_off(results.values())
            if why is None:
                return False
            self._offline_since = time.time()
            self._offline_quiet = 0
            self._log_event("warn", f"This computer's network is down ({why}). "
                                    f"Alerts for {self.target_input} are held until it's back.")
        elif answered:
            self._back_online()
            return False
        elif self._cut_off(results.values()) is None:
            self._offline_quiet += 1
            if self._offline_quiet >= self.alert_window:
                self._back_online(f"; nothing on the path to {self.target_input} has answered since")
                return False
        else:
            self._offline_quiet = 0
        for ttl in sorted(results):
            self._log_probe(ttl, results[ttl], sent)
        return True

    def _back_online(self, note: str = "") -> None:
        down = time.time() - (self._offline_since or time.time())
        self._offline_since = None
        self._offline_quiet = 0
        took = f"{down:.0f} s" if down < 120 else f"{down / 60:.0f} min"
        self._log_event("info", f"This computer's network is back (it was down for {took}){note}")

    def _cut_off(self, results) -> Optional[str]:
        """Why none of a round's probes left this computer, or None if any
        may have. Nothing answered, not even hop 1, and every probe failed
        here: a status only the local stack gives (icmp.failed_here), or this
        computer itself saying the target can't be reached (it got no answer
        to its ARP for the gateway). TCP and UDP probes report a failed
        connect or send as a timeout, so for a round that timed out the
        route table is asked instead, which sends nothing: no route from
        here is as local as a failure gets."""
        rs = list(results)
        if not rs or any(r.responded or r.reached for r in rs):
            return None
        if all(icmp.failed_here(r) or self._said_here(r) for r in rs):
            r = rs[0]
            return ("this computer reports " if r.address else "") + icmp.status_text(r.status)
        if any(r.address for r in rs):
            return None     # a router answered: the network past this computer is there
        return self._no_route()

    def _said_here(self, r: icmp.PingResult) -> bool:
        """An "unreachable" that this computer gave itself. Binding to an
        address asks the stack whether it holds it, and sends nothing."""
        return (r.status in icmp.UNREACHABLE and bool(r.address)
                and (r.address == self._local_ip or tcpudp.source_problem(r.address) is None))

    def _no_route(self) -> Optional[str]:
        if not self.target_ip:
            return None
        try:
            tcpudp.local_ip_for(self.target_ip)
        except OSError as exc:
            return f"no route to {self.target_ip}: {exc.strerror or exc}"
        return None

    def _found(self) -> None:
        """The destination answered (or the run starts over): nothing is being
        searched for."""
        self._unreached = 0
        self._grow_votes = 0
        self._search_at = UNREACHED_BEFORE_GROW
        self._router_seen = False
        self._told_unreachable = None

    def _note_port(self, r: Optional[icmp.PingResult]) -> None:
        """Say when the destination starts refusing TCP connections, and when
        it accepts them again. A refused probe counts as lost (the check
        failed), and this is what tells it from a host that doesn't answer."""
        if r is None or not r.reached:
            return
        closed = r.status == icmp.TCP_REFUSED
        if closed and not self._port_closed:
            self._log_event("warn", f"Port {self.port} on {self.target_input} is closed: "
                                    "the host answers and refuses the connection")
        elif self._port_closed and not closed:
            self._log_event("info", f"Port {self.port} on {self.target_input} accepts connections again")
        self._port_closed = closed

    @staticmethod
    def _unreachable(r: Optional[icmp.PingResult]) -> bool:
        return r is not None and bool(r.address) and r.status in icmp.UNREACHABLE

    def _note_unreachable(self, r: Optional[icmp.PingResult]) -> None:
        """Say which router reports the destination unreachable: once, until
        it answers again or another router says so. That router is not the
        hop's own, so the hop table doesn't show it; this is where it's named."""
        if not self._unreachable(r) or r.address == self._told_unreachable:
            return
        self._told_unreachable = r.address
        self._log_event("warn", f"{r.address} reports that {self.target_input} can't be reached "
                                f"({icmp.status_text(r.status)})")

    def _shrink_route(self, old_len: int, new_len: int, gen: int) -> int:
        with self._lock:
            if gen != self._generation:
                return old_len
            # Did a router ever answer between the new end and the old one?
            # If not, nothing says the destination was ever farther away: a
            # probe to it was lost while its distance was being found (the
            # first trace stops at the first TTL that reaches it), and this
            # is a correction, not a change of route.
            moved = any(addr != self.target_ip
                        for hop in self._hops[new_len - 1:old_len - 1] for addr in hop.best_by_addr)
            del self._hops[new_len:]
            self.route_len = new_len
        if moved:
            self._log_event("route", f"Route shortened {old_len} -> {new_len} hops (destination now closer)")
        else:
            self._log_event("info", f"The destination is at hop {new_len}, not {old_len}: "
                                    "a probe to it had been lost while its distance was measured")
        return new_len

    def _a_router(self, r: Optional[icmp.PingResult]) -> bool:
        """Whether ``r`` is a router's "TTL exceeded". Seen at the TTL where
        the destination used to answer, it means the destination is certainly
        farther away now."""
        return (r is not None and r.status == icmp.IP_TTL_EXPIRED_TRANSIT
                and bool(r.address) and r.address != self.target_ip)

    def _grow_route(self, route_len: int, gen: int, behind_a_router: bool) -> Optional[int]:
        """The destination has missed several rounds: see whether it answers
        from farther away. Returns the new length, or None to stay as we are.

        One wave from the current distance to max_hops (the probe pool is
        that wide, so it costs one reply timeout). The current distance is
        asked again in the same wave unless a router already answered there
        this round: if the destination answers at it, nothing moved and its
        round probe was lost. That is the usual case on a lossy path, and
        taking the lowest TTL past the end that reached it (as this did)
        reported "Route lengthened" and then "shortened" for it, 28 times an
        hour at 30% loss, each clearing and re-raising the alert and writing
        a route to the history that never existed."""
        lo = route_len + 1 if behind_a_router else route_len
        if route_len >= self.max_hops:
            return None
        sent = time.time()
        results = self._gather_range(lo, self.max_hops, gen)
        reached = [ttl for ttl, r in results.items() if r.reached]
        if not reached or min(reached) <= route_len:
            self._grow_votes = 0
            return None
        if not (behind_a_router or self._a_router(results.get(route_len))):
            # Silent at its old distance, answering past it. A hop that never
            # answers may have been added in front of it, or its reply was
            # lost again: only a run of these says which.
            self._grow_votes += 1
            if self._grow_votes < GROW_CONFIRM:
                return None
        self._grow_votes = 0
        new_len = min(reached)
        if not self._extend(route_len, new_len, results, gen, sent):
            return None
        self._log_event("route", f"Route lengthened {route_len} -> {new_len} hops (destination now farther)")
        return new_len

    def _first_contact(self, route_len: int, gen: int) -> Optional[int]:
        """Look past the last router that answers for a destination that has
        never answered. Returns the route's length if it does now."""
        if route_len >= self.max_hops:
            return None
        sent = time.time()
        results = self._gather_range(route_len + 1, self.max_hops, gen)
        reached = [ttl for ttl, r in results.items() if r.reached]
        if not reached:
            return None
        if min(reached) > route_len + 1:
            # It answers every TTL from its distance on, and a reply from a
            # nearer one may have been lost in that wave: ask those again, so
            # the length isn't put too far out and corrected a round later.
            results.update(self._gather_range(route_len + 1, min(reached) - 1, gen))
            reached = [ttl for ttl, r in results.items() if r.reached]
        new_len = min(reached)
        if not self._extend(route_len, new_len, results, gen, sent):
            return None
        self._log_event("info", f"{self.target_input} is answering now, at hop {new_len}")
        return new_len

    def _extend(self, route_len: int, new_len: int, results: Dict[int, icmp.PingResult], gen: int,
                sent: float) -> bool:
        """Record a search's replies for the hops it added, and take the new
        length. False if the run was superseded meanwhile."""
        for ttl in range(route_len + 1, new_len + 1):
            r = results.get(ttl)
            if r is None:
                sent = time.time()
                r = self._do_probe(ttl)
            self._apply_probe(ttl, r, gen, sent)
        with self._lock:
            if gen != self._generation:
                return False
            del self._hops[new_len:]
            self.route_len = new_len
        return True

    # --- alerts ------------------------------------------------------------
    def _evaluate_alerts(self, route_len: int) -> None:
        if self._offline_since is not None:
            # Held: a round this computer couldn't send says nothing about
            # the path, so it neither raises, refreshes nor clears an alert.
            return
        if not self.alert_enabled or not self.reached_target or route_len < 1:
            self._clear_all_alerts()
            return
        with self._lock:
            if route_len > len(self._hops):
                # Returning before _retire_alerts is deliberate. route_len and
                # _hops are only ever mutated by this same worker thread, so
                # this is a defensive guard against a state that should not
                # occur -- and in it there is no destination TTL to keep, so
                # retiring would have to guess which alerts are stale. Doing
                # nothing costs at most one extra round of a stale banner and
                # the next round resolves it, which is strictly better than
                # guessing wrong. (Raised as F14 by an external audit; kept.)
                return
            dest = self._hops[route_len - 1]
            # Only samples since the destination took this TTL. After a
            # reroute the TTL's history can belong to a router that held it,
            # and that router's rate-limited replies are not the destination's
            # loss. A responder change therefore restarts the "enough history
            # to call it sustained" wait below.
            sent_window = min(self.alert_window, dest.sent, dest.since_change)
            # Has it ever answered: a destination that never has is one that
            # ignores pings, and gets no alert. Asked of the hop, not of its
            # sample window (`received`): 600 lost probes in a row emptied
            # the window of replies, and the alert for a target that had been
            # down for half an hour cleared itself as "recovered".
            ever = dest.answered
            # One pass for all three: the MOS alert needs jitter as well, and
            # the E-model wants latency, jitter and loss from the same window.
            r_loss, r_avg, r_jitter = dest.recent_stats(self.alert_window)
            ttl = dest.ttl
            name = dest.hostname or dest.address or "?"
            refused = dest.last_status == icmp.TCP_REFUSED

        # Alerts are keyed by TTL, and only the destination's TTL is ever
        # evaluated. A reroute that changes the path length moves the
        # destination to a different TTL, orphaning the previous key: nothing
        # would revisit it, so the banner kept reporting loss on a hop that no
        # longer exists. Retire those explicitly, before the history check
        # below — the new destination not having enough history yet is a reason
        # to say nothing about it, not a reason to keep showing the old one.
        self._retire_alerts(keep_ttl=ttl, reason="route changed")

        if sent_window < self.alert_window:
            return  # not enough history yet to call anything "sustained"

        loss_active = ever and self.alert_loss_pct > 0 and r_loss >= self.alert_loss_pct
        self._set_alert(
            (ttl, "loss"),
            loss_active,
            f"Hop {ttl} ({name}): {r_loss:.0f}% packet loss over last {self.alert_window} probes"
            + (f" (port {self.port} is closed: the host refuses the connection)" if refused else ""),
        )

        lat_active = self.alert_latency_ms > 0 and r_avg is not None and r_avg >= self.alert_latency_ms
        self._set_alert(
            (ttl, "lat"),
            lat_active,
            f"Hop {ttl} ({name}): avg {r_avg:.0f} ms over last {self.alert_window} probes"
            if r_avg is not None else "",
        )

        # MOS folds latency, jitter and loss into one number, so it catches the
        # combination that ruins a call while each ingredient sits under its own
        # threshold. Note the direction: 1.0-5.0, and *lower* is worse, so this
        # one fires at or BELOW its threshold. Gated on ever > 0 like the loss
        # alert — a destination that has never answered has no score to judge.
        r_mos = mos(r_avg, r_jitter, r_loss) if ever else None
        mos_active = self.alert_mos > 0 and r_mos is not None and r_mos <= self.alert_mos
        self._set_alert(
            (ttl, "mos"),
            mos_active,
            f"Hop {ttl} ({name}): MOS {r_mos:.1f} ({mos_label(r_mos)}) "
            f"over last {self.alert_window} probes" if r_mos is not None else "",
        )

    def _remind(self, now: Optional[float] = None) -> None:
        """Send the webhook the active alerts again every webhook_remind_min
        minutes while any lasts: one message at the start of an outage that
        lasts all night is easy to sleep through. The webhook only: not an
        event, a sound or a notification each time. Not while this
        computer's network is down, when it couldn't be delivered."""
        if not (self.webhook_url and self.webhook_remind_min) or self._offline_since is not None:
            return
        now = time.monotonic() if now is None else now
        with self._lock:
            alerts = list(self._active_alerts.values())
        if not alerts:
            self._alerting_since = self._remind_at = None
            return
        every = self.webhook_remind_min * 60.0
        if self._remind_at is None:
            self._alerting_since, self._remind_at = now, now + every
            return
        if now < self._remind_at:
            return
        self._remind_at = now + every
        lasted = (now - (self._alerting_since or now)) / 60.0
        took = f"{lasted:.0f} min" if lasted < 120 else f"{lasted / 60:.1f} h"
        self._fire_webhook("reminder", f"Still alerting after {took}: " + "; ".join(alerts))

    def _set_alert(self, key: Tuple[int, str], active: bool, text: str) -> None:
        fire = False
        cleared: Optional[str] = None
        with self._lock:
            present = key in self._active_alerts
            if active:
                self._active_alerts[key] = text   # set, or refresh the live value
                self._alert_clean.pop(key, None)
                fire = not present
            elif present:
                # Back under the threshold, but not cleared until it has
                # stayed there (see ALERT_CLEAR_WINDOWS). The banner shows
                # the live value meanwhile, marked as recovering.
                clean = self._alert_clean.get(key, 0) + 1
                need = max(1, min(ALERT_CLEAR_WINDOWS * self.alert_window, ALERT_CLEAR_MAX))
                if clean < need:
                    self._alert_clean[key] = clean
                    if text:
                        self._active_alerts[key] = text + RECOVERING
                    return
                held = self._active_alerts.pop(key)
                self._alert_clean.pop(key, None)
                cleared = text or held.removesuffix(RECOVERING)
            else:
                return
        # Outside the lock, both ways. _log_event beeps and starts a webhook
        # thread, and neither should happen holding it -- the rule
        # _retire_alerts states in its own docstring. The clear branch used to
        # break it, which was not a deadlock (the lock is an RLock and neither
        # call blocks) but left the next person to add work to _log_event
        # reasonably assuming an invariant that did not hold everywhere.
        if cleared is not None:
            self._log_event("clear", f"Cleared: {cleared}")
        elif fire:
            verdict, rows = self._where(key[0])
            self._log_event("alert", f"ALERT: {text}" + (f". {verdict}" if verdict else ""), where=rows)

    def _where(self, route_len: int):
        """Where on the path the trouble is, for an alert: the Map's verdict
        (trouble.py) and its rows. Places come from routers' names alone, as
        the IP database is the window's and the headless runner has none,
        checked against this path's round trips as the window checks them; a
        router whose name names no city stands for itself."""
        with self._lock:
            views = [HopView.of(h) for h in self._hops[:route_len]]
            reached = self.reached_target
        where = locating.Locator(None, locating.anchors((v.hostname, v.best_here) for v in views),
                                 locating.path_of(views))

        def label(v):
            return where.view(v).text or None       # rank names what has no place

        rows = trouble.rank(views, label, reached)
        return trouble.verdict(rows, trouble.destination_silent(views, reached), quiet=True), rows

    def _clear_all_alerts(self) -> None:
        self._retire_alerts(keep_ttl=None)

    def _retire_alerts(self, keep_ttl: Optional[int], reason: str = "") -> None:
        """Clear active alerts that will never be evaluated again.

        ``keep_ttl=None`` clears everything (alerts switched off, destination
        no longer reachable). Otherwise only ``keep_ttl`` survives — every
        other key belongs to a hop that is no longer the destination.

        The lock is released between the pop and the log, because _log_event
        beeps and fires the webhook and neither should happen holding it.
        """
        with self._lock:
            stale = [k for k in self._active_alerts
                     if keep_ttl is None or k[0] != keep_ttl]
        suffix = f" ({reason})" if reason else ""
        for key in stale:
            with self._lock:
                cleared = self._active_alerts.pop(key, None)
                self._alert_clean.pop(key, None)
            if cleared:
                self._log_event("clear", f"Cleared{suffix}: {cleared.removesuffix(RECOVERING)}")

    # --- reverse DNS (best effort, off the probe path) --------------------
    def _maybe_resolve(self, ttl: int, address: str) -> None:
        if not self.resolve_names or self._dns_pool is None:
            return
        known = NAMES.get(address)
        with self._lock:
            if ttl > len(self._hops):
                return
            hop = self._hops[ttl - 1]
            if hop.address != address:
                return
            if known is not None:
                hop.hostname = known        # "" = looked up lately, and it has none
                return
            if hop.resolving:
                return
            hop.resolving = True
        self._dns_pool.submit(self._resolve_worker, ttl, address)

    def _resolve_worker(self, ttl: int, address: str) -> None:
        name, ok = "", False
        try:
            name = host_name(socket.gethostbyaddr(address)[0]) or ""
            ok = True
        except Exception:   # noqa: BLE001 - no PTR record, DNS down, or a name that can't be decoded
            pass
        finally:
            NAMES.put(address, name, ok)
            with self._lock:
                if ttl <= len(self._hops):
                    hop = self._hops[ttl - 1]
                    if hop.address == address:
                        hop.hostname = name
                    hop.resolving = False
        if self.recorder is not None:
            self.recorder.name(address, name)

    def _interruptible_sleep(self, seconds: float, gen: int) -> None:
        end = time.perf_counter() + max(0.0, seconds)
        while self._alive(gen):
            remaining = end - time.perf_counter()
            if remaining <= 0:
                break
            time.sleep(min(0.1, remaining))
