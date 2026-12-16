"""One name for each thing in every table (the 2026-12-16 review, section D,
"Smaller").

A hop's router was the Address in the live Hops table and the Router in
History's and in Details; its name was the Hostname and the Name; where it
is was the Location, the Where and, under the Map, the Place. Every table now
uses the live Hops table's words. And Edit settings said "its history starts
again", which read as the recorded History being lost when it meant the
live hops, graph and events.
"""
from pingerplot import gui_hopinfo
from pingerplot.geoip import GeoInfo, GeoResolver
from pingerplot.gui_history import HistoryPage
from pingerplot.gui_settings import EditTargetDialog
from pingerplot.locating import Locator
from pingerplot.monitor import Monitor
from test_stopped_paused_text import _wait_for, pretend_network  # noqa: F401

OLD = {"Router", "Name", "Where", "Place"}


def _headings(tree):
    return [tree.heading(c, "text") for c in tree["columns"]]


def test_the_live_hops_table_sets_the_words(app):
    assert _headings(app.tree)[1:4] == ["Address", "Hostname", "Location"]


def test_historys_hops_table_uses_them(app):
    page = HistoryPage(app.pages, app)
    heads = _headings(page.hops_tree)
    assert heads[:3] == ["Address", "Hostname", "Location"]
    assert not OLD & set(heads)


def test_the_maps_table_uses_them(app):
    assert _headings(app.trouble_tree)[0] == "Location"


def test_details_use_them(app):
    win = gui_hopinfo.HopDetails(app, "svc.example.net", 3, "198.51.100.1", "r3.example.net")
    try:
        (tree,) = [w for w in win.winfo_children()[0].winfo_children() if w.winfo_class() == "Treeview"]
        assert _headings(tree)[:2] == ["Address", "Location"]
    finally:
        win.destroy()
    geo = GeoResolver()
    geo.cache["8.8.8.8"] = GeoInfo(39.7, -105.0, "Denver", "Colorado", "United States", "Example ISP")
    name = "ae-5.r21.chcgil09.us.bb.example.net"
    labels = [k for k, _v in gui_hopinfo.facts("8.8.8.8", name, Locator(geo).where("8.8.8.8", name))]
    assert labels[:4] == ["Address", "Hostname", "Location, from its hostname",
                          "Location, from the IP database"]
    assert not any(label.split(",")[0] in OLD for label in labels)


def test_edit_settings_says_the_recorded_history_stays(app):
    win = EditTargetDialog(app, "192.0.2.1")
    try:
        def texts(w):
            for child in w.winfo_children():
                if child.winfo_class() == "TLabel":
                    yield str(child.cget("text"))
                yield from texts(child)
        (said,) = [t for t in texts(win) if t.startswith("Applying")]
    finally:
        win.destroy()
    assert "history starts again" not in said
    assert "start over" in said and "stays in History" in said


def test_a_paused_targets_status_doesnt_call_its_numbers_history(pretend_network):  # noqa: F811
    mon = Monitor()
    try:
        mon.start("192.0.2.1", interval=0.25, timeout_ms=500, max_hops=8, resolve_names=False,
                  alert_enabled=False, alert_sound=False)
        _wait_for(lambda: mon.status.startswith("Monitoring"))
        mon.pause()
        _wait_for(lambda: mon.status.startswith("Paused"))
        assert "history" not in mon.status.lower()
    finally:
        mon.shutdown()
