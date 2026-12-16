"""Router lookups: whose network, kept on disk, polite to the service.
urlopen is faked; nothing goes to the network."""
import json
import time
import urllib.error

import pytest

from pingerplot import geoip
from pingerplot.geoip import GeoInfo, GeoResolver

PUBLIC = "8.8.8.8"          # a well-known public resolver: the lookup is faked


def _reply(monkeypatch, payload):
    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self, *a):
            return json.dumps(payload).encode()
    monkeypatch.setattr(geoip.urllib.request, "urlopen", lambda req, timeout=0: _Resp())


def test_the_network_owner_comes_with_the_place(monkeypatch):
    _reply(monkeypatch, {"success": True, "latitude": 41.9, "longitude": -87.6, "city": "Chicago",
                         "region": "Illinois", "country": "United States",
                         "connection": {"asn": 64500, "org": "Example Transit", "isp": "Example ISP"}})
    info = GeoResolver()._lookup(PUBLIC)
    assert info.asn == 64500 and info.org == "Example Transit"
    assert info.network() == "AS64500 Example ISP", "who runs it, not whom the block is assigned to"
    assert info.place() == "Chicago, Illinois, United States"


def test_a_missing_or_odd_asn_is_just_absent(monkeypatch):
    _reply(monkeypatch, {"success": True, "latitude": 1, "longitude": 2,
                         "connection": {"asn": "n/a", "isp": "Some ISP"}})
    info = GeoResolver()._lookup(PUBLIC)
    assert info.asn is None and info.network() == "Some ISP"


def test_an_answer_with_the_wrong_types_is_cleaned(monkeypatch):
    """A number or a list where text belongs raised inside the refresh."""
    _reply(monkeypatch, {"success": True, "latitude": "41.9", "longitude": -87.6, "city": 5,
                         "region": ["IL"], "country": {"x": 1},
                         "connection": {"asn": [1], "org": 7, "isp": None}})
    info = GeoResolver()._lookup(PUBLIC)
    assert (info.city, info.region, info.country, info.isp, info.org, info.asn) == \
        ("", "", "", "", "", None)
    assert info.lat == 41.9 and info.place() == "" and info.network() == ""


@pytest.mark.parametrize("lat, lon", [(91, 0), (0, 181), (float("nan"), 0), (1e400, 0), ("x", 0)])
def test_an_answer_with_no_real_position_is_no_answer(monkeypatch, lat, lon):
    _reply(monkeypatch, {"success": True, "latitude": lat, "longitude": lon})
    assert GeoResolver()._lookup(PUBLIC) is None


def test_a_cache_entry_with_the_wrong_types_is_cleaned_or_dropped(tmp_path):
    path = tmp_path / geoip.CACHE_NAME
    now = 1_700_000_000.0
    path.write_text(json.dumps({"hosts": {
        PUBLIC: {"t": now, "info": {"lat": 1, "lon": 2, "city": ["x"], "region": 3,
                                    "country": "US", "isp": None, "asn": "64500", "org": 9}},
        "1.1.1.1": {"t": now, "info": {"lat": 999, "lon": 2}},
        "9.9.9.9": {"t": now, "info": ["not", "an", "object"]},
    }}), encoding="utf-8")
    r = GeoResolver(path, clock=lambda: now)
    info = r.get(PUBLIC)
    assert info.place() == "US" and info.asn == 64500 and info.network() == "AS64500"
    assert "1.1.1.1" not in r.cache and "9.9.9.9" not in r.cache


def test_answers_survive_a_restart_and_age_out(tmp_path):
    path = tmp_path / geoip.CACHE_NAME
    now = [1_700_000_000.0]
    r = GeoResolver(path, clock=lambda: now[0])
    r.cache[PUBLIC] = GeoInfo(1.0, 2.0, "Chicago", "IL", "US", "ISP", 64500, "Org")
    r._looked_up[PUBLIC] = now[0]
    r.cache["1.1.1.1"] = None                       # looked up: no location
    r._looked_up["1.1.1.1"] = now[0]
    assert r.save()

    again = GeoResolver(path, clock=lambda: now[0] + 86400)
    assert again.get(PUBLIC).asn == 64500 and again.get(PUBLIC).city == "Chicago"
    assert "1.1.1.1" in again.cache and again.get("1.1.1.1") is None
    again.request(PUBLIC)
    assert again._q.empty(), "a router looked up yesterday is not asked again"

    month_later = GeoResolver(path, clock=lambda: now[0] + 31 * 86400)
    assert PUBLIC not in month_later.cache
    month_later.request(PUBLIC)
    assert month_later._q.qsize() == 1, "after 30 days it's asked again"


def test_a_damaged_cache_file_is_ignored(tmp_path):
    path = tmp_path / geoip.CACHE_NAME
    for junk in ("not json", "[]", '{"hosts": []}', '{"hosts": {"8.8.8.8": {"t": "x"}}}'):
        path.write_text(junk)
        assert GeoResolver(path).cache == {}


def test_too_many_requests_pauses_everything_for_an_hour(monkeypatch):
    def limited(req, timeout=0):
        raise urllib.error.HTTPError(req.full_url, 429, "Too Many Requests", {}, None)
    monkeypatch.setattr(geoip.urllib.request, "urlopen", limited)
    r = GeoResolver()
    with pytest.raises(geoip.RateLimited):
        r._lookup(PUBLIC)
    r.request(PUBLIC)
    r._process(r._q.get_nowait())
    assert r._held() and "slow down" in r.paused
    assert r._paused_until - time.monotonic() > 3500
    assert r._q.qsize() == 1, "the address waits its turn, it isn't dropped"


def test_the_daily_cap(monkeypatch):
    r = GeoResolver()
    assert not r._held()
    r._today = geoip._DAILY_CAP
    assert r._held() and "tomorrow" in r.paused
    r._day = "1999-01-01"                           # a new day
    assert not r._held()


def _offline(monkeypatch):
    calls = []

    def down(req, timeout=0):
        calls.append(req.full_url)
        raise urllib.error.URLError("getaddrinfo failed")
    monkeypatch.setattr(geoip.urllib.request, "urlopen", down)
    return calls


def _http_error(monkeypatch, code):
    def refused(req, timeout=0):
        raise urllib.error.HTTPError(req.full_url, code, "no", {}, None)
    monkeypatch.setattr(geoip.urllib.request, "urlopen", refused)


def test_requests_that_get_no_reply_dont_use_up_the_day(monkeypatch):
    """Offline, or the service blocked: every attempt counted toward the 500
    a day, so after half an hour lookups stopped until tomorrow."""
    calls = _offline(monkeypatch)
    monkeypatch.setattr(geoip, "_is_public", lambda ip: True)       # nothing is sent: urlopen is faked
    monkeypatch.setattr(geoip, "_DAILY_CAP", 10)
    monkeypatch.setattr(geoip, "_MIN_INTERVAL", 0.0)
    monkeypatch.setattr(geoip, "_FRUITLESS_LIMIT", 10 ** 6, raising=False)   # its back-off: tested below
    r = GeoResolver()
    for i in range(30):
        r.request(f"203.0.113.{i + 1}")
    r.start()
    try:
        deadline = time.monotonic() + 10
        while len(calls) < 30 and not r.paused and time.monotonic() < deadline:
            time.sleep(0.01)
    finally:
        r.stop()
    assert len(calls) == 30, f"stopped after {len(calls)}: {r.paused!r}"
    assert r._today == 0 and r.failures == 30 and not r._held()


def test_a_request_the_service_replied_to_counts_whatever_it_said(monkeypatch):
    r = GeoResolver()
    _http_error(monkeypatch, 503)
    r._process(PUBLIC)
    assert (r._today, r._answered) == (1, 0)
    _reply(monkeypatch, {"success": True, "latitude": 1, "longitude": 2})
    r._process(PUBLIC)
    assert (r._today, r._answered) == (2, 1)


def test_the_daily_pause_says_how_many_were_answered():
    r = GeoResolver()
    r._held()                                       # today begins
    r._today = r._answered = geoip._DAILY_CAP
    assert r._held() and r.paused == "500 lookups today; the rest wait until tomorrow"
    r._answered = 0                                 # a filter answered every one with its own page
    assert r._held() and r.paused == "asked 500 times today (0 answered); the rest wait until tomorrow"
    assert "lookups today" not in r.paused


def test_failures_in_a_row_make_everything_wait_longer_each_time(monkeypatch):
    """Not counted toward the day, a service that can't be reached would be
    asked about every router every minute, for good."""
    _offline(monkeypatch)
    r = GeoResolver()
    for _ in range(geoip._FRUITLESS_LIMIT - 1):
        r._process(PUBLIC)
    assert not r._held(), "a few failures are the address's, or a blip"
    r._process(PUBLIC)
    assert r._held() and r.paused == "can't reach the lookup service; trying again in 1 min"
    assert 50 < r._paused_until - time.monotonic() <= 60 + 1e-6
    r._process(PUBLIC)                              # still down when the minute is up
    assert r.paused.endswith("trying again in 2 min")
    for _ in range(20):
        r._process(PUBLIC)
    assert r.paused.endswith("trying again in 60 min") and r._paused_until - time.monotonic() <= 3600 + 1e-6
    assert r._today == 0

    _reply(monkeypatch, {"success": True, "latitude": 1, "longitude": 2})
    r._paused_until = 0.0                           # the wait is over, and the service is back
    r._process(PUBLIC)
    assert r.get(PUBLIC) is not None and r._fruitless == 0 and not r._held() and r.paused == ""


def test_an_error_page_in_a_row_waits_too_and_says_which(monkeypatch):
    _http_error(monkeypatch, 403)
    r = GeoResolver()
    for _ in range(geoip._FRUITLESS_LIMIT):
        r._process(PUBLIC)
    assert r._held() and r.paused == "the lookup service gave an error; trying again in 1 min"
    assert r._today == geoip._FRUITLESS_LIMIT, "replies count toward the day"


@pytest.mark.parametrize("reply", [
    {"success": False, "message": "You've hit the monthly limit"},       # what a quota might look like
    {"error": "blocked by policy", "category": "uncategorized"},         # a web filter's block page
    ["not", "the", "service"],
])
def test_a_reply_that_is_not_an_answer_is_never_kept_as_no_location(monkeypatch, tmp_path, reply):
    """Any JSON without "success" was remembered as "no location" for 30
    days, in lookups.json: a day over the service's limit, or behind a
    filter, blanked every router looked up that day for a month."""
    _reply(monkeypatch, reply)
    path = tmp_path / geoip.CACHE_NAME
    r = GeoResolver(path)
    r.request(PUBLIC)
    r._process(r._q.get_nowait())
    assert PUBLIC not in r.cache and r.failures == 1 and r._today == 1
    r._dirty = True
    assert r.save() and json.loads(path.read_text(encoding="utf-8"))["hosts"] == {}
    # Asked again, but not for an hour: if this is how the service says it
    # has nothing on one address, a retry a minute would use up the day.
    r.request(PUBLIC)
    assert r._q.empty() and 3500 < r._retry_at[PUBLIC] - time.monotonic() <= 3600
    again = GeoResolver(path)
    again.request(PUBLIC)
    assert again._q.qsize() == 1, "nothing on disk stops it being asked after a restart"


def test_the_services_own_no_location_is_kept(monkeypatch, tmp_path):
    # "success" from the service, with no position: its answer for this address.
    _reply(monkeypatch, {"success": True, "city": "", "connection": {}})
    path = tmp_path / geoip.CACHE_NAME
    r = GeoResolver(path)
    r.request(PUBLIC)
    r._process(r._q.get_nowait())
    assert PUBLIC in r.cache and r.get(PUBLIC) is None and r.failures == 0
    assert r.save() and json.loads(path.read_text(encoding="utf-8"))["hosts"][PUBLIC]["info"] is None
    again = GeoResolver(path)
    again.request(PUBLIC)
    assert again._q.empty(), "not asked again for 30 days"


def test_replies_that_are_not_answers_in_a_row_make_everything_wait(monkeypatch):
    _reply(monkeypatch, {"success": False})
    r = GeoResolver()
    for _ in range(geoip._FRUITLESS_LIMIT):
        r._process(PUBLIC)
    assert r._held() and r.paused == ("the lookup service's replies aren't answers (its limit, or a "
                                      "filter?); trying again in 1 min")


def test_nothing_private_is_ever_queued():
    r = GeoResolver()
    for ip in ("10.0.0.1", "100.64.0.1", "192.168.1.1", "172.16.5.4"):
        r.request(ip)
    assert r._q.empty()
