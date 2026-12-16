"""Alerts that come together are one notification (the 2026-12-16 review).

Each target's alert was a notification of its own, so an ISP fault with 25
targets was 25 toasts. The tray remembers one click action, the last
notification's, so a click on any of them opened the 25th target.
"""
import pytest

from pingerplot.gui import App, gathered_note
from pingerplot.model import Event
from test_background import FakeMonitor, FakeTray, _add


@pytest.fixture
def tray(app):
    app.tray = FakeTray()
    return app, app.tray.notes


def _alert(app, name, seq=0, kind="alert"):
    mon = app._monitors.get(name) or _add(app, name, FakeMonitor())
    text = f"ALERT: Hop 9 ({name}): 40% packet loss" if kind == "alert" else f"Cleared: Hop 9 ({name})"
    mon._events.append(Event(seq, 0.0, kind, text))


def _click(app, note):
    note[2]()                               # on the tray's thread: it only posts
    while not app._ui_jobs.empty():
        app._ui_jobs.get_nowait()()


def test_three_targets_alerting_together_are_one_notification(tray):
    app, notes = tray
    for name in ("a.example.net", "b.example.net", "c.example.net"):
        _alert(app, name)
    app._update_tray(now=100.0)
    assert notes == [], "held for a moment, for the others to arrive"
    app._update_tray(now=100.0 + App.NOTIFY_GATHER_S)
    assert [(n[0], n[1]) for n in notes] == [
        ("3 targets alerting", "a.example.net, b.example.net, c.example.net")]
    app._update_tray(now=200.0)
    assert len(notes) == 1, "and only once"


class OneClickTray(FakeTray):
    """Like the real icon (tray.TrayIcon._notify): Windows reports a click on
    a notification without saying which, so only the newest one's action is
    kept."""

    def notify(self, title, text, on_click=None, sound=False):
        super().notify(title, text, on_click, sound)
        self.click = on_click


def test_a_click_opens_the_first_alerting_target_not_the_last(app):
    app.tray = OneClickTray()
    for name in ("a.example.net", "b.example.net", "c.example.net"):
        _alert(app, name)
    app._active = "c.example.net"
    app._update_tray(now=100.0)
    app._update_tray(now=110.0)
    app.tray.click()
    while not app._ui_jobs.empty():
        app._ui_jobs.get_nowait()()
    assert app._active == "a.example.net"


def test_alerts_a_tick_or_two_apart_still_gather(tray):
    """An ISP fault trips each target on its own round, a second or two apart."""
    app, notes = tray
    _alert(app, "a.example.net")
    app._update_tray(now=100.0)
    _alert(app, "b.example.net")
    app._update_tray(now=100.7)
    _alert(app, "c.example.net")
    app._update_tray(now=101.4)
    assert notes == []
    app._update_tray(now=100.0 + App.NOTIFY_GATHER_S)
    assert [n[0] for n in notes] == ["3 targets alerting"]
    _alert(app, "d.example.net")            # a minute later: a new notification, of its own
    app._update_tray(now=160.0)
    app._update_tray(now=160.0 + App.NOTIFY_GATHER_S)
    assert [n[0] for n in notes] == ["3 targets alerting", "d.example.net: alert"]
    _click(app, notes[1])
    assert app._active == "d.example.net"


def test_one_target_alone_reads_as_before(tray):
    app, notes = tray
    _alert(app, "a.example.net")
    app._update_tray(now=100.0)
    app._update_tray(now=103.0)
    assert [(n[0], n[1]) for n in notes] == [
        ("a.example.net: alert", "Hop 9 (a.example.net): 40% packet loss")]


def test_alerts_and_all_clears_together_are_counted_apart(tray):
    app, notes = tray
    _alert(app, "a.example.net")
    _alert(app, "b.example.net", kind="clear")
    _alert(app, "c.example.net", kind="clear")
    app._update_tray(now=100.0)
    app._update_tray(now=103.0)
    assert [(n[0], n[1]) for n in notes] == [(
        "1 alerting, 2 back to normal",
        "Alerting: a.example.net. Back to normal: b.example.net, c.example.net.")]
    _click(app, notes[0])
    assert app._active == "a.example.net", "the one that needs looking at"


def test_a_target_that_alerts_and_clears_in_the_same_moment_reports_how_it_ended(tray):
    app, notes = tray
    _alert(app, "a.example.net", seq=0)
    app._update_tray(now=100.0)
    _alert(app, "a.example.net", seq=1, kind="clear")
    app._update_tray(now=101.0)
    app._update_tray(now=103.0)
    assert [n[0] for n in notes] == ["a.example.net: back to normal"]


def test_turning_notifications_off_drops_what_was_waiting(tray):
    app, notes = tray
    _alert(app, "a.example.net")
    app._update_tray(now=100.0)
    app.notify_var.set(False)
    app._update_tray(now=103.0)
    app.notify_var.set(True)
    app._update_tray(now=110.0)
    assert notes == []


def test_twenty_five_targets_fit_a_notification():
    """Windows shows 63 characters of title and 255 of text."""
    names = [f"site-{i:02d}.example.net" for i in range(25)]
    title, text, opens = gathered_note({n: ("alert", "40% loss") for n in names})
    assert title == "25 targets alerting" and opens == names[0]
    assert text.startswith("site-00.example.net, site-01.example.net") and text.endswith(" more")
    assert len(title) <= 63 and len(text) <= 255
    shown = text.count("example.net")
    assert text.endswith(f"and {25 - shown} more")


def test_several_all_clears():
    title, text, opens = gathered_note({"a.example.net": ("clear", "x"), "b.example.net": ("clear", "y")})
    assert (title, text, opens) == ("2 targets back to normal", "a.example.net, b.example.net",
                                    "a.example.net")
