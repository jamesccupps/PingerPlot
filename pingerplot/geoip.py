"""Where a hop's router is and whose network it's on, from ipwho.is.

Public hop addresses are looked up (free, HTTPS, no key) on a background
thread, one at a time and 0.8 s apart. Since 1.5 this runs while monitoring,
not only when the Map is open, so the hop table, the History page and the map
can say where a router is and whose it is; Settings -> "Look up where routers
are" turns it off, and then only the Map asks, while it is on screen (the
window starts and stops the worker, and drops what's queued). Only router
addresses are sent: private, LAN, carrier-NAT and other non-global addresses
never are.

Answers are kept on disk (``lookups.json`` in the settings folder) and asked
again after 30 days, so a router is looked up about once a month, however
long you monitor. The free service's limits aren't well published, so the
resolver also stops itself at 500 requests a day that the service replied to
and, told it's asking too often (HTTP 429), waits an hour. A request that got
no reply (offline, the service blocked) doesn't use up the day; instead,
after a few in a row with nothing usable back, everything waits a minute,
then two, up to an hour, until an answer comes.
"""

from __future__ import annotations

import ipaddress
import json
import math
import os
import queue
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Optional

from . import settings

_URL = "https://ipwho.is/{ip}?fields=success,latitude,longitude,city,region,country,connection"
_MIN_INTERVAL = 0.8   # seconds between requests (be polite to the free API)
_MAX_BODY = 64 * 1024  # a location object is ~300 bytes; anything near this is wrong
_RETRY_S = 60.0       # after a failed lookup, wait this long before asking again
_UNSURE_RETRY_S = 3600.0   # ...and this long after a reply that wasn't an answer
_KEEP_S = 30 * 86400  # an answer is asked again after this long
_DAILY_CAP = 500      # requests a day the service replied to, whatever is being monitored
_BACKOFF_429_S = 3600.0
_FRUITLESS_LIMIT = 5  # failed lookups in a row before everything waits (_RETRY_S, doubling)
_SAVE_EVERY_S = 10.0
_MAX_KEPT = 20_000    # entries in the file; the oldest go first
CACHE_NAME = "lookups.json"


class LookupFailed(Exception):
    """The service could not be asked (offline, timeout, DNS, HTTP error, a
    captive portal's HTML). Says nothing about the address, so it is retried
    rather than remembered as "no location". ``replied``: an HTTP reply came
    back, whatever it said; only those count toward the day's allowance."""

    def __init__(self, message: str = "", replied: bool = False) -> None:
        super().__init__(message)
        self.replied = replied


class RateLimited(LookupFailed):
    """HTTP 429: the service says we've asked too often."""


class NotAnAnswer(LookupFailed):
    """A reply that says nothing recognizable about the address: JSON, but
    not the service's "success" with its fields. Its message about a used-up
    allowance looks like this, and so does a filter's block page, so it is
    never remembered as "no location": that kept a router blank for 30 days.
    What the service really sends at its limit isn't known, and isn't
    something to find out by asking it."""


@dataclass(slots=True)
class GeoInfo:
    lat: float
    lon: float
    city: str
    region: str
    country: str
    isp: str
    asn: Optional[int] = None    # the network's autonomous system number
    org: str = ""                # who the address block is assigned to

    def network(self) -> str:
        """"AS8075 Example Corp", or what's known of it: the network that
        runs the address (ipwho.is's isp), not whoever the block is assigned
        to (its org), which for a carrier's router is often a customer."""
        name = self.isp or self.org
        if self.asn:
            return f"AS{self.asn} {name}".strip()
        return name

    def place(self) -> str:
        return ", ".join(x for x in (self.city, self.region, self.country) if x)


def _geo_text(value) -> str:
    return value.strip() if isinstance(value, str) else ""


def make_info(lat, lon, city=None, region=None, country=None, isp=None, asn=None,
              org=None) -> GeoInfo:
    """A GeoInfo from values nobody checked: ipwho.is's answer, or
    lookups.json. A number or a list where text belongs reached
    ``", ".join`` in place() and the string code in the hop table, and
    raised inside the refresh (2026-11 review): text fields keep only text,
    the ASN only a real one. Raises ValueError for a position that isn't."""
    lat, lon = float(lat), float(lon)
    if not (math.isfinite(lat) and math.isfinite(lon) and -90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError(f"not a position: {lat}, {lon}")
    try:
        asn = int(asn) if isinstance(asn, (int, str)) and asn != "" else None
    except ValueError:
        asn = None
    if asn is not None and not 0 < asn < 2 ** 32:
        asn = None
    return GeoInfo(lat, lon, _geo_text(city), _geo_text(region), _geo_text(country),
                   _geo_text(isp), asn, _geo_text(org))


def _is_public(ip: str) -> bool:
    """Only globally routable unicast addresses go to ipwho.is.

    Excluding what is_private covers wasn't enough: carrier-grade NAT
    (100.64.0.0/10, which is also Tailscale's range) is neither private nor
    global, so a Starlink or mobile-carrier gateway or a tailnet peer went
    out. IPv6 site-local (fec0::/10) even counts as global to ipaddress, and
    an IPv4-mapped, 6to4, Teredo or zone-scoped address carries another
    address inside it."""
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if addr.version == 6 and (addr.scope_id or addr.is_site_local or addr.ipv4_mapped
                              or addr.sixtofour or addr.teredo):
        return False
    return addr.is_global and not (addr.is_multicast or addr.is_reserved or addr.is_loopback
                                   or addr.is_link_local or addr.is_unspecified)


class GeoResolver:
    def __init__(self, cache_path: Optional[os.PathLike] = None, clock=time.time) -> None:
        self.cache: dict[str, GeoInfo | None] = {}   # None == looked up, no data
        self.failures = 0                            # lookups that raised, not just missed
        self._q: queue.Queue[str] = queue.Queue()
        self._seen: set[str] = set()
        self._retry_at: dict[str, float] = {}        # ip -> monotonic time it may be retried
        self._lock = threading.Lock()
        self._save_lock = threading.Lock()           # stop() saves on the caller's thread
        self._stop = threading.Event()               # the current worker's; see start()
        self._thread: threading.Thread | None = None
        self._clock = clock
        self._cache_path = Path(cache_path) if cache_path is not None else None
        self._looked_up: dict[str, float] = {}       # ip -> when it was answered (epoch)
        self._dirty = False
        self._last_save = 0.0
        self._paused_until = 0.0                     # monotonic; after a 429, or failures in a row
        self._day = ""
        self._today = 0                              # requests today that got an HTTP reply
        self._answered = 0                           # ...and told us about the address
        self._fruitless = 0                          # failed lookups in a row
        self.paused = ""                             # why lookups are paused, if they are
        if self._cache_path is not None:
            self._load()

    # --- the cache on disk ----------------------------------------------------
    def _load(self) -> None:
        try:
            with open(self._cache_path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            hosts = data.get("hosts") if isinstance(data, dict) else None
        except (OSError, ValueError):
            return
        if not isinstance(hosts, dict):
            return
        now = self._clock()
        for ip, entry in hosts.items():
            try:
                when = float(entry["t"])
                raw = entry.get("info")
                info = None if raw is None else make_info(**{
                    k: raw[k] for k in GeoInfo.__dataclass_fields__ if k in raw})
            except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
                continue
            if not isinstance(ip, str) or now - when > _KEEP_S:
                continue                 # too old: asked again when next seen
            self.cache[ip] = info
            self._seen.add(ip)
            self._looked_up[ip] = when

    def save(self) -> bool:
        """Write the answers to disk (atomically). Never raises."""
        if self._cache_path is None:
            return False
        with self._lock:
            entries = sorted(self._looked_up.items(), key=lambda kv: kv[1])[-_MAX_KEPT:]
            hosts = {ip: {"t": t, "info": None if self.cache.get(ip) is None
                          else asdict(self.cache[ip])} for ip, t in entries}
            self._dirty = False
        tmp = self._cache_path.with_name(self._cache_path.name + ".tmp")
        with self._save_lock:
            try:
                self._cache_path.parent.mkdir(parents=True, exist_ok=True)
                # Never through a link planted as the temp file, like settings.json.
                with os.fdopen(settings.open_temp(tmp), "w", encoding="utf-8") as fh:
                    json.dump({"version": 1, "hosts": hosts}, fh)
                os.replace(tmp, self._cache_path)
                self._last_save = time.monotonic()
                return True
            except settings.LinkRefused:
                return False
            except (OSError, TypeError, ValueError):
                try:
                    tmp.unlink()
                except OSError:
                    pass
                return False

    def start(self) -> None:
        if self._thread and self._thread.is_alive() and not self._stop.is_set():
            return
        # A worker told to stop can be inside a lookup for another 6 s. It
        # counted as "running", so a start() in that time did nothing, and
        # when the lookup returned the worker saw its flag and left: no
        # lookups from then on. It keeps that flag; the new worker gets its
        # own, and the two overlap only until that one lookup returns.
        if self._stop.is_set():
            self._stop = threading.Event()
        self._thread = threading.Thread(target=self._worker, args=(self._stop,), daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._dirty:
            self.save()

    def request(self, ip: str | None) -> None:
        if not ip:
            return
        with self._lock:
            if ip in self._seen or self._retry_at.get(ip, 0.0) > time.monotonic():
                return
            self._seen.add(ip)
        if not _is_public(ip):
            with self._lock:
                self.cache[ip] = None
            return
        self._q.put(ip)

    def forget_queued(self) -> None:
        """Drop what is waiting to be asked; it can be asked for again. With
        lookups switched off only the Map asks, so what was queued before
        that, or for a Map since left, must not go out the next time the
        worker runs."""
        with self._lock:
            while True:
                try:
                    self._seen.discard(self._q.get_nowait())
                except queue.Empty:
                    return

    def get(self, ip: str | None) -> GeoInfo | None:
        if not ip:
            return None
        with self._lock:
            return self.cache.get(ip)

    def count(self) -> int:
        """How many lookups have resolved so far.

        Results arrive on the worker thread, seconds after the Map view asked
        for them. The GUI folds this into its redraw key so newly-located hops
        actually appear: nothing else about the app changes when a lookup
        lands, so without it the map never repaints to show them.
        """
        with self._lock:
            return len(self.cache)

    def _held(self) -> bool:
        """Whether lookups must wait: after a 429 or failures in a row, or
        with today's allowance used up. Says why in ``paused``."""
        if time.monotonic() < self._paused_until:
            return True
        day = time.strftime("%Y-%m-%d", time.localtime(self._clock()))
        if day != self._day:
            self._day, self._today, self._answered = day, 0, 0
        if self._today >= _DAILY_CAP:
            # Not "500 lookups" unless there were: behind a filter that
            # answers every request with its own page, none of them was.
            self.paused = (f"{_DAILY_CAP} lookups today; the rest wait until tomorrow"
                           if self._answered >= self._today else
                           f"asked {self._today} times today ({self._answered} answered); "
                           f"the rest wait until tomorrow")
            return True
        self.paused = ""
        return False

    def _count(self, answered: bool) -> None:
        """One request the service (or something in between) replied to."""
        with self._lock:
            self._today += 1
            self._answered += answered

    def _fruitless_again(self, why: str) -> None:
        """A lookup that brought nothing usable back. A few in a row and
        it's the service or the network, not the address: uncounted, a
        blocked service would be asked about every router every minute for
        as long as PingerPlot runs, so everything waits, longer each time."""
        self._fruitless += 1
        over = self._fruitless - _FRUITLESS_LIMIT
        if over >= 0:
            wait = min(_BACKOFF_429_S, _RETRY_S * 2 ** min(over, 16))
            self._paused_until = time.monotonic() + wait
            self.paused = f"{why}; trying again in {max(1, round(wait / 60))} min"

    def _worker(self, stop: threading.Event) -> None:
        while not stop.is_set():
            if self._held():
                stop.wait(5.0)
                continue
            try:
                ip = self._q.get(timeout=0.5)
            except queue.Empty:
                if self._dirty and time.monotonic() - self._last_save > _SAVE_EVERY_S:
                    self.save()
                continue
            if stop.is_set():
                # Told to stop while waiting for this one: stopped means
                # nothing more is sent. Forgotten, so it can be asked again.
                with self._lock:
                    self._seen.discard(ip)
                return
            self._process(ip)
            if self._dirty and time.monotonic() - self._last_save > _SAVE_EVERY_S:
                self.save()
            stop.wait(_MIN_INTERVAL)

    def _process(self, ip: str) -> None:
        try:
            info = self._lookup(ip)
        except RateLimited:
            # Everything waits, and this address goes back in the queue.
            self._count(answered=False)
            self._paused_until = time.monotonic() + _BACKOFF_429_S
            self.paused = "the lookup service asked us to slow down; trying again in an hour"
            with self._lock:
                self.failures += 1
            self._q.put(ip)
            return
        except Exception as exc:
            # Not an answer about this address. Caching it as "no location"
            # left every hop looked up while offline blank until restart, with
            # the failure counter still at 0. Count it, and let a later redraw
            # ask again once the back-off has passed.
            if not isinstance(exc, LookupFailed):
                # A reply _lookup didn't expect. This thread is started once
                # and never restarted, so nothing a third party sends may end
                # lookups for the session (silently: nothing is watching it).
                exc = NotAnAnswer(repr(exc), replied=True)
            if exc.replied:
                self._count(answered=False)
            unsure = isinstance(exc, NotAnAnswer)
            with self._lock:
                self.failures += 1
                self._seen.discard(ip)
                # An hour, not a minute, for a reply that wasn't an answer:
                # if that is how the service says it knows nothing of this
                # one address, asking every minute would use up the day.
                self._retry_at[ip] = time.monotonic() + (_UNSURE_RETRY_S if unsure else _RETRY_S)
            self._fruitless_again("the lookup service's replies aren't answers (its limit, or a filter?)"
                                  if unsure else "the lookup service gave an error" if exc.replied
                                  else "can't reach the lookup service")
            return
        self._count(answered=True)
        self._fruitless = 0
        with self._lock:
            self.cache[ip] = info
            self._looked_up[ip] = self._clock()
            self._dirty = True

    def _lookup(self, ip: str) -> GeoInfo | None:
        """The service's answer for ``ip``: None when it answered and has no
        position. Raises LookupFailed for anything that isn't its answer."""
        try:
            # The canonical form ipaddress gives, never the string as it
            # came in: a loaded session's address could carry "/" or "%".
            req = urllib.request.Request(_URL.format(ip=urllib.parse.quote(
                                             str(ipaddress.ip_address(ip)), safe=":")),
                                         headers={"User-Agent": "PingerPlot"})
            with urllib.request.urlopen(req, timeout=6) as resp:
                # Capped: this is one small JSON object from a third party, not
                # a download. urlopen's timeout applies to socket inactivity
                # rather than total transfer, so a slow-drip large body would
                # otherwise be read in full and then handed to json.loads.
                body = resp.read(_MAX_BODY)
        except urllib.error.HTTPError as exc:
            if exc.code == 429:
                raise RateLimited(str(exc), replied=True) from exc
            raise LookupFailed(str(exc), replied=True) from exc
        except (OSError, ValueError) as exc:
            # No reply: URLError (offline, DNS, refused) and timeouts are
            # OSErrors; ValueError is an address that isn't one.
            raise LookupFailed(str(exc)) from exc
        try:
            data = json.loads(body.decode("utf-8", "replace"))
        except ValueError as exc:
            # A body that is not JSON at all, e.g. a captive portal's login page.
            raise LookupFailed(str(exc), replied=True) from exc
        # json.loads returns whatever the body held: a captive portal, a proxy
        # error page or a CDN interstitial can all be valid JSON that is not an
        # object. Only an object has the fields below, and only the service's
        # own "success" makes it an answer about this address.
        if not isinstance(data, dict) or not data.get("success"):
            raise NotAnAnswer("no \"success\" in the reply", replied=True)
        # From here it is the service's answer. One with no usable position
        # is its "no location" for this address, and is remembered.
        try:
            conn = data.get("connection") or {}
            if not isinstance(conn, dict):
                conn = {}
            return make_info(data["latitude"], data["longitude"], data.get("city"),
                             data.get("region"), data.get("country"),
                             _geo_text(conn.get("isp")) or conn.get("org"),
                             conn.get("asn"), conn.get("org"))
        except (KeyError, TypeError, ValueError, OverflowError):
            return None
