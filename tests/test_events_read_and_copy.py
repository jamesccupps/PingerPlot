"""The live Events list: an event can be read in full, and copied (the
2026-12-16 review, D4).

The Detail column shows one line. Since 1.7.0 an alert ends with where the
trouble is, so that sentence was the part cut off, and nothing in the list
showed the rest or copied it.
"""
import time

import pytest

from pingerplot import gui_widgets
from pingerplot.model import Event
from test_background import FakeMonitor, _add

T0 = time.mktime((2026, 12, 15, 14, 3, 22, 0, 0, -1))
LONG = ("ALERT: Hop 9 (192.0.2.1): 40% packet loss over the last 20 probes. Loss starts at "
        "hop 6 (198.51.100.6, Chicago) and reaches the destination; the delay is added at "
        "hop 4 (198.51.100.4, Denver), about 38 ms of the 61 ms.")


@pytest.fixture
def events(app, monkeypatch):
    """Three events in the list, a stand-in for the clipboard (never the
    real one: it's the desktop's), and menus recorded instead of posted (a
    posted menu waits for a click)."""
    mon = _add(app, "192.0.2.1", FakeMonitor())
    app._activate("192.0.2.1")
    mon._events = [Event(0, T0, "route", "Hop 3: 198.51.100.3 -> 198.51.100.33"),
                   Event(1, T0 + 60, "alert", LONG),
                   Event(2, T0 + 120, "clear", "Cleared: Hop 9 (192.0.2.1): 40% packet loss")]
    app._update_events()
    app.copied, app.menus = [], []
    monkeypatch.setattr(app.root, "clipboard_clear", app.copied.clear)
    monkeypatch.setattr(app.root, "clipboard_append", app.copied.append)
    monkeypatch.setattr(app, "_popup", lambda menu, x, y: app.menus.append(menu))
    return app, app.events_tree.get_children()


def _select(app, *rows):
    app.events_tree.selection_set(rows)
    app.events_tree.focus(rows[-1])
    app.root.update()                       # <<TreeviewSelect>> arrives from the event queue


def test_selecting_an_event_shows_all_of_it_under_the_list(events):
    app, rows = events
    assert "Select an event" in app.event_when.cget("text") and app.event_text.cget("text") == ""
    _select(app, rows[1])
    assert app.event_text.cget("text") == LONG
    assert app.event_when.cget("text") == "2026-12-15 14:04:22  ·  Alert"
    assert int(str(app.event_text.cget("wraplength"))) > 0, "it wraps instead of running off the pane"


def test_the_full_text_goes_when_the_target_changes(events):
    app, rows = events
    _select(app, rows[1])
    _add(app, "192.0.2.2", FakeMonitor())
    app._activate("192.0.2.2")
    assert app.event_text.cget("text") == ""


def test_ctrl_c_copies_the_selected_events_with_their_dates(events):
    app, rows = events
    assert any(seq.endswith("Key-c>") for seq in app.root.event_info("<<Copy>>")), \
        "<<Copy>> is this platform's copy key: Ctrl+C, or Command-C on a Mac"
    _select(app, rows[2], rows[1])          # chosen bottom first: copied top to bottom
    app.events_tree.event_generate("<<Copy>>")
    app.root.update()
    assert app.copied == [f"2026-12-15 14:04:22\tAlert\t{LONG}\n"
                          "2026-12-15 14:05:22\tClear\tCleared: Hop 9 (192.0.2.1): 40% packet loss"]


def test_ctrl_c_with_nothing_selected_leaves_the_clipboard_alone(events):
    app, _rows = events
    app.copied.append("what was there before")
    app.events_tree.event_generate("<<Copy>>")
    app.root.update()
    assert app.copied == ["what was there before"]


def _labels(menu):
    return [menu.entrycget(i, "label") for i in range(menu.index("end") + 1)]


def test_the_keyboard_menu_offers_copy(events):
    app, rows = events
    _select(app, rows[1])
    app._on_event_menu_key()
    assert _labels(app.menus[-1]) == ["Copy"]
    app.menus[-1].invoke(0)
    assert app.copied[-1].endswith(LONG)
    _select(app, rows[0], rows[1], rows[2])
    app._on_event_menu_key()
    assert _labels(app.menus[-1]) == ["Copy 3 events"]


def test_the_menu_key_and_right_click_are_bound(events):
    app, _rows = events
    tree = app.events_tree
    assert tree.bind("<Button-3>") and tree.bind("<Shift-F10>")
    menu_key = {"win32": "<App>", "x11": "<Menu>"}.get(gui_widgets.windowing_system(tree))
    if menu_key:
        assert tree.bind(menu_key)


def test_a_right_click_outside_the_selection_moves_it_there(events, monkeypatch):
    app, rows = events
    _select(app, rows[0])
    tree = app.events_tree
    monkeypatch.setattr(tree, "identify_row", lambda y: rows[1])
    app._on_event_menu(type("Click", (), {"y": 0, "x_root": 0, "y_root": 0})())
    assert tree.selection() == (rows[1],)
    assert app.event_text.cget("text") == LONG and _labels(app.menus[-1]) == ["Copy"]
    # Inside a selection of several, the selection stays.
    _select(app, rows[0], rows[1])
    app._on_event_menu(type("Click", (), {"y": 0, "x_root": 0, "y_root": 0})())
    assert set(tree.selection()) == {rows[0], rows[1]}
    assert _labels(app.menus[-1]) == ["Copy 2 events"]


def test_on_a_mac_the_right_button_is_button_2_as_well(tk_root, monkeypatch):
    from tkinter import ttk
    monkeypatch.setattr(gui_widgets, "windowing_system", lambda _w: "aqua")
    tree = ttk.Treeview(tk_root)
    gui_widgets.bind_context_menu(tree, lambda e: None, lambda e: None)
    assert tree.bind("<Button-2>") and tree.bind("<Button-3>") and tree.bind("<Control-Button-1>")
