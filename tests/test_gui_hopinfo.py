"""Where a hop's router is and whose network: the table columns, the Details
window, and the lookups that feed them (faked: nothing goes to the network)."""
import json
import threading
import time

from pingerplot import geoip, gui_hopinfo, history
from pingerplot.locating import Locator
from pingerplot.geoip import GeoInfo, GeoResolver

PUBLIC = "8.8.8.8"
CHICAGO_NAME = "ae-5.r21.chcgil09.us.bb.example.net"


def _geo(**known):
    g = GeoResolver()
    for ip, info in known.items():
        g.cache[ip] = info
    return g


DENVER = GeoInfo(39.7, -105.0, "Denver", "Colorado", "United States", "Example ISP", 64500, "Example Transit")


def test_the_name_beats_the_ip_database_in_a_table():
    g = _geo(**{PUBLIC: DENVER})
    where = Locator(g)
    assert where.where(PUBLIC, CHICAGO_NAME).text == "Chicago, US"
    assert where.where(PUBLIC, "dns.example.net").text == "Denver, US", "written as a name's place is"
    assert gui_hopinfo.network(PUBLIC, g) == "AS64500 Example ISP"
    assert where.where("10.0.0.1", None).text == "" and gui_hopinfo.network(None, g) == ""


def test_details_show_both_witnesses_and_their_disagreement():
    rows = dict(gui_hopinfo.facts(PUBLIC, CHICAGO_NAME,
                                  Locator(_geo(**{PUBLIC: DENVER})).where(PUBLIC, CHICAGO_NAME)))
    assert rows["Location, from its hostname"].startswith("Chicago, US")
    assert "chcgil09" in rows["Location, from its hostname"]
    assert rows["Location, from the IP database"] == "Denver, Colorado, United States"
    assert "disagree" in rows[""]
    assert rows["Network"] == "AS64500 Example ISP"
    assert rows["Block assigned to"] == "Example Transit"


def test_details_say_why_the_databases_answer_is_left_out():
    from pingerplot.locating import Anchor
    new_york = Anchor(40.71, -74.01, 9.0, "New York", "cr1.nyc1.example.net")
    where = Locator(_geo(**{PUBLIC: DENVER}), [new_york]).where(PUBLIC, "dns.example.net", 10.0)
    rows = gui_hopinfo.facts(PUBLIC, "dns.example.net", where)
    assert ("Location, from the IP database", "Denver, Colorado, United States") in rows
    (why,) = [v for k, v in rows if v.startswith("Not possible")]
    assert why.endswith("The tables and the map leave it out.")


def test_details_say_why_the_names_place_is_left_out():
    """A name's place the round trips rule out: Details says so under the
    name, as it does for a database answer, and doesn't call the name
    "usually right" against the database."""
    from pingerplot.locating import Anchor
    boston = Anchor(42.36, -71.06, 3.0, "Boston", "ae1.cr1.bos1.example.net")
    portland = GeoInfo(43.66, -70.26, "Portland", "Maine", "United States", "Example ISP", 64500, "")
    where = Locator(_geo(**{PUBLIC: portland}), [boston]).where(PUBLIC, "sto1.dc.example.net", 1.0)
    rows = gui_hopinfo.facts(PUBLIC, "sto1.dc.example.net", where)
    labels = [k for k, _v in rows]
    assert rows[labels.index("Location, from its hostname")][1].startswith("Stockholm, SE")
    why = rows[labels.index("Location, from its hostname") + 1]
    assert why[0] == "" and why[1].startswith("Not possible: it answers in 1 ms")
    assert why[1].endswith("The tables and the map leave it out.")
    assert ("Location, from the IP database", "Portland, Maine, United States") in rows
    assert not any("disagree" in v for _k, v in rows)
    assert where.text == "Portland, US"


def test_one_metro_under_two_names_is_no_disagreement():
    def rows(name, info):
        return dict(gui_hopinfo.facts(PUBLIC, name, Locator(_geo(**{PUBLIC: info})).where(PUBLIC, name)))
    nyc = GeoInfo(40.71, -74.0, "New York City", "New York", "United States", "Example ISP")
    washington = GeoInfo(38.9, -77.04, "Washington", "District of Columbia", "United States", "Example ISP")
    assert "" not in rows("ae1.cr1.nyc1.example.net", nyc)
    assert "" not in rows("be9.owr02.iad11.example.net", washington), "Ashburn: 42 km"
    assert "disagree" in rows("ae1.cr1.bos1.example.net", washington)[""]


def test_details_for_a_router_not_yet_looked_up():
    rows = dict(gui_hopinfo.facts(PUBLIC, None, Locator(_geo()).where(PUBLIC, None)))
    assert rows["Hostname"] == "looking it up…"
    assert "not looked up" in rows["Location, from the IP database"]


def test_details_say_when_the_hops_probe_is_shared():
    where = Locator(_geo()).where(PUBLIC, CHICAGO_NAME)
    rows = dict(gui_hopinfo.facts(PUBLIC, CHICAGO_NAME, where, shared=25))
    assert rows["Probed"] == ("once for the 25 targets that go through it, not by each "
                              "(each still probes it itself once every 25 rounds, taking turns)")
    rows = dict(gui_hopinfo.facts(PUBLIC, CHICAGO_NAME, where, shared=3))
    assert "once every 10 rounds" in rows["Probed"]
    assert "Probed" not in dict(gui_hopinfo.facts(PUBLIC, CHICAGO_NAME, where, shared=1))
    assert "Probed" not in dict(gui_hopinfo.facts(PUBLIC, CHICAGO_NAME, where))


# --- in the window ----------------------------------------------------------------

class _Mon:
    running = True

    def __init__(self, addrs):
        self._addrs = addrs

    def hop_addresses(self):
        return list(self._addrs)

    def routers(self):
        return []


def test_lookups_are_on_by_default_and_saved(app, tmp_path):
    assert app.lookup_var.get() is True
    app.lookup_var.set(False)
    app._save_settings()
    saved = json.loads(next(tmp_path.rglob("settings.json")).read_text(encoding="utf-8"))
    assert saved["lookup_hops"] is False


def test_running_targets_routers_are_queued_and_private_ones_never(app):
    app.geo.stop()
    app._monitors["svc.example.com"] = _Mon([PUBLIC, "10.0.0.1", "192.168.1.1"])
    app._geo_fed = 0.0
    app._feed_lookups()
    queued = []
    while not app.geo._q.empty():
        queued.append(app.geo._q.get_nowait())
    assert queued == [PUBLIC]
    del app._monitors["svc.example.com"]


def test_nothing_is_queued_with_lookups_off(app):
    app.lookup_var.set(False)
    app._monitors["svc.example.com"] = _Mon([PUBLIC])
    app._geo_fed = 0.0
    app._feed_lookups()
    assert app.geo._q.empty()
    del app._monitors["svc.example.com"]


def test_the_hop_table_has_location_and_network(app):
    cols = app.tree["columns"]
    assert "place" in cols and "network" in cols


def test_details_list_the_routers_seen_at_that_hop(app):
    now = time.time()
    rec = app.recorder
    run = rec.begin_run("svc.example.com", "icmp", None, {})
    for i, addr in enumerate(["198.51.100.1", "198.51.100.2"] * 30):
        rec.probe(run, now - 3600 + i, i, 3, addr, 5.0, 0)
    rec.end_run(run)
    rec.flush()
    app._active = "svc.example.com"
    win = gui_hopinfo.HopDetails(app, "svc.example.com", 3, "198.51.100.1", CHICAGO_NAME)
    try:
        trees = [w for w in win.winfo_children()[0].winfo_children() if w.winfo_class() == "Treeview"]
        (tree,) = trees
        routers = sorted(tree.item(i, "values")[0] for i in tree.get_children())
        assert routers == ["198.51.100.1", "198.51.100.2"]
    finally:
        win.destroy()
    assert history.Reader().runs("svc.example.com")


# --- "Look up where routers are" off: only the Map asks, while it's on screen ------

def _faked_lookups(app, monkeypatch):
    """Lookups that go nowhere, and documentation addresses standing in for
    public ones: the worker may run in these tests."""
    asked = []
    monkeypatch.setattr(geoip, "_is_public", lambda ip: True)
    monkeypatch.setattr(geoip, "_MIN_INTERVAL", 0.0)
    app.geo._lookup = lambda ip: asked.append(ip)
    return asked


def test_with_lookups_off_the_worker_stops_when_the_map_is_left(app, monkeypatch):
    """It was started by the first look at the Map and never stopped, so from
    then on whatever anything queued went out. The test window is withdrawn,
    as in the tray: the Map isn't on screen."""
    asked = _faked_lookups(app, monkeypatch)
    out, back = threading.Event(), threading.Event()

    def lookup(ip):
        asked.append(ip)
        out.set()
        back.wait(10)                       # the answer is slow to come

    app.geo._lookup = lookup
    app.lookup_var.set(False)
    assert not app._geo_started
    app.geo._thread.join(5)                 # the worker lookups-on started has left
    showing = [True]
    monkeypatch.setattr(app, "_map_showing", lambda: showing[0], raising=False)
    app.detail_nav.select("map")
    try:
        app._draw_map()
        assert app._geo_started and app.geo._thread.is_alive(), "the Map asks while it's on screen"
        app._refresh_once()
        assert app._geo_started, "and goes on asking while it stays there"
        app.geo.request("203.0.113.7")
        assert out.wait(5)
        app.geo.request("203.0.113.8")      # still waiting its turn when the Map is left
        showing[0] = False                  # another view, the Settings page, the tray
        app._refresh_once()
        assert not app._geo_started and app.geo._stop.is_set()
        back.set()
        app.geo._thread.join(5)
        assert asked == ["203.0.113.7"], "nothing goes out once the Map is left"
        assert app.geo._q.empty() and "203.0.113.8" not in app.geo._seen, "nor at the next Map visit"
    finally:
        back.set()
        app.detail_nav.select("hops")
        app.geo.stop()


def test_the_real_check_is_whether_the_map_canvas_is_on_screen(app):
    assert app._map_showing() is False, "a withdrawn window shows no Map"


def test_switching_lookups_off_drops_what_was_queued(app, monkeypatch):
    _faked_lookups(app, monkeypatch)
    app.geo._thread.join(5)                 # the fixture stopped the worker: nothing takes from the queue
    app.geo.request("203.0.113.7")          # queued while lookups were on
    assert app.geo._q.qsize() == 1
    app.lookup_var.set(False)
    assert app.geo._q.empty(), "it would have gone out at the next Map visit"
    app.geo.request("203.0.113.7")
    assert app.geo._q.qsize() == 1, "the Map can still ask about it"
    app.geo.forget_queued()


def test_details_ask_about_routers_only_with_lookups_on(app, monkeypatch):
    """Details queued every router seen at the hop, whatever the setting."""
    _faked_lookups(app, monkeypatch)
    now = time.time()
    rec = app.recorder
    run = rec.begin_run("svc.example.com", "icmp", None, {})
    for i, addr in enumerate(["198.51.100.1", "198.51.100.2"] * 30):
        rec.probe(run, now - 3600 + i, i, 3, addr, 5.0, 0)
    rec.end_run(run)
    rec.flush()
    app._active = "svc.example.com"
    seen_at_the_hop = {"198.51.100.1", "198.51.100.2"}
    app.lookup_var.set(False)
    app.geo._thread.join(5)                 # the stopped worker has left
    gui_hopinfo.HopDetails(app, "svc.example.com", 3, "198.51.100.1", CHICAGO_NAME).destroy()
    assert not seen_at_the_hop & app.geo._seen and app.geo._q.empty()
    app.lookup_var.set(True)
    try:
        gui_hopinfo.HopDetails(app, "svc.example.com", 3, "198.51.100.1", CHICAGO_NAME).destroy()
        assert seen_at_the_hop <= app.geo._seen
    finally:
        app.geo.stop()


def test_the_details_window_says_how_many_targets_share_the_hop(app):
    from pingerplot.monitor import Monitor
    mon = Monitor()
    mon.shared_hops = lambda: {3: 25}
    app._monitors["svc.example.com"] = mon
    try:
        win = gui_hopinfo.HopDetails(app, "svc.example.com", 3, "198.51.100.1", CHICAGO_NAME)
        try:
            texts = [w.cget("text") for w in win.winfo_children()[0].winfo_children()[1].winfo_children()]
            assert "Probed" in texts and any(t.startswith("once for the 25 targets") for t in texts)
        finally:
            win.destroy()
        win = gui_hopinfo.HopDetails(app, "svc.example.com", 2, "198.51.100.1", CHICAGO_NAME)
        try:
            texts = [w.cget("text") for w in win.winfo_children()[0].winfo_children()[1].winfo_children()]
            assert "Probed" not in texts
        finally:
            win.destroy()
    finally:
        del app._monitors["svc.example.com"]
