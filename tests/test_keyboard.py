"""The window from the keyboard (the 2026-11-05 review, M13): the tabs and the
target list take focus, keys choose, focus is visible, and the views have
shortcuts."""
from tkinter import ttk

import pytest

from pingerplot.monitor import Monitor


@pytest.fixture
def shown(app):
    """Keys go to the widget with the keyboard focus, and a window that was
    never shown has none: show it for these tests."""
    app.root.deiconify()
    app.root.update()
    yield app
    app.root.withdraw()


def press(widget, key):
    widget.focus_force()
    widget.update()
    widget.event_generate(key)
    widget.update()


def _flat(layout):
    for name, opts in layout:
        yield name
        yield from _flat(opts.get("children", []))


def test_every_control_the_keyboard_reaches_shows_focus(app):
    st = ttk.Style(app.root)
    for style, element in (("TButton", "Button.focus"), ("Accent.TButton", "Button.focus"),
                           ("Subtle.TButton", "Button.focus"), ("TCheckbutton", "Checkbutton.focus"),
                           ("Switch.TCheckbutton", "Checkbutton.focus"), ("Nav.TLabel", "Label.focus"),
                           ("NavActive.TLabel", "Label.focus")):
        assert element in list(_flat(st.layout(style))), f"{style} has no focus ring"


def test_tabs_take_focus_and_keys_choose_them(shown):
    app = shown
    labels = app.nav._labels
    assert all(str(lab.cget("takefocus")) in ("1", "True") for lab in labels.values())
    press(labels["settings"], "<Return>")
    assert app.nav.current == "settings"
    press(labels["settings"], "<Left>")
    assert app.nav.current == "history"
    assert "focus" in labels["history"].state(), "the keyboard moved with it"
    press(labels["history"], "<Right>")
    press(labels["settings"], "<Right>")
    assert app.nav.current == "targets", "Right wraps round"


def test_shortcuts_reach_each_view_and_settings(shown):
    app = shown
    app.nav.select("history", notify=True)
    press(app.nav._labels["history"], "<Control-Key-3>")
    assert (app.nav.current, app.detail_nav.current) == ("targets", "map")
    press(app.nav._labels["targets"], "<Control-Key-4>")
    assert app.detail_nav.current == "events"
    press(app.nav._labels["targets"], "<Control-comma>")
    assert app.nav.current == "settings"


def test_the_target_list_works_like_a_list_box(shown):
    app = shown
    for name in ("a.example.com", "b.example.com", "c.example.com"):
        m = Monitor()
        m.target_input = name
        app._monitors[name] = m
    try:
        app._update_cards()
        app._select_card("a.example.com")
        app._update_cards()
        cards = app._cards
        assert [str(cards[n].cget("takefocus")) in ("1", "True") for n in cards] == [True, False, False], \
            "only the selected card is in the Tab order"
        press(cards["a.example.com"], "<Down>")
        assert app._active == "b.example.com"
        press(cards["b.example.com"], "<Down>")
        press(cards["c.example.com"], "<Down>")
        assert app._active == "c.example.com", "Down stops at the last"
        press(cards["c.example.com"], "<Up>")
        assert app._active == "b.example.com"
        assert str(cards["b.example.com"].cget("takefocus")) in ("1", "True")
    finally:
        for name in ("a.example.com", "b.example.com", "c.example.com"):
            app._monitors.pop(name).shutdown()
        app._update_cards()


# --- the hop table's menu (the 2026-12-16 review): Details and Copy had no keyboard path ---

@pytest.fixture
def hops(shown, monkeypatch):
    """Three hops in the table, the middle one selected, and menus recorded
    instead of posted (a posted menu waits for a click)."""
    from pingerplot.model import HopView
    app = shown
    app._monitors["192.0.2.9"] = Monitor()
    app._active = "192.0.2.9"
    app._update_table([
        HopView(ttl=t, address=f"198.51.100.{t}", hostname=f"r{t}.example.net", last_status=0, sent=5,
                received=5, loss_pct=0.0, current=4.0, avg=4.0, best=4.0, worst=4.0, jitter=0.1)
        for t in (1, 2, 3)])
    app.tree.selection_set("2")
    app.tree.focus("2")
    app.menus = []
    monkeypatch.setattr(app, "_popup", lambda menu, x, y: app.menus.append((menu, x, y)))
    yield app
    app._monitors.pop("192.0.2.9").shutdown()


def _labels(menu):
    return [menu.entrycget(i, "label") for i in range(menu.index("end") + 1) if menu.type(i) == "command"]


@pytest.mark.parametrize("key", ["<Return>", "<Shift-F10>", "the Menu key"])
def test_a_key_opens_the_selected_hops_menu(hops, key):
    app = hops
    if key == "the Menu key":           # <App> on Windows, <Menu> on X11, none on a Mac
        from pingerplot import gui_widgets
        key = {"win32": "<App>", "x11": "<Menu>"}.get(gui_widgets.windowing_system(app.tree))
        if key is None:
            pytest.skip("no Menu key here")
    press(app.tree, key)
    assert len(app.menus) == 1, f"{key} opened no menu"
    menu, x, y = app.menus[0]
    assert _labels(menu) == ["Details…", "Copy address   198.51.100.2",
                             "Copy hostname   r2.example.net", "Copy row"]
    assert x >= app.tree.winfo_rootx() and y > app.tree.winfo_rooty(), "under its row, not at 0, 0"
    assert app._pinned and app._selected_ttl == 2, "the hop it was opened for stays selected"


def test_the_right_button_still_opens_the_row_under_it(hops, monkeypatch):
    app = hops
    monkeypatch.setattr(app.tree, "identify_row", lambda y: "3")
    app._on_hop_menu(type("Click", (), {"y": 0, "x_root": 11, "y_root": 22})())
    menu, x, y = app.menus[0]
    assert (x, y) == (11, 22) and "Copy address   198.51.100.3" in _labels(menu)
    assert app.tree.selection() == ("3",)


def test_no_selection_no_menu(hops):
    app = hops
    app.tree.selection_set(())
    app._on_hop_menu_key()
    assert app.menus == []
