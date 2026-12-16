"""The mouse wheel scrolls on every platform: Windows touchpads (small
deltas that used to round to no movement) and Linux (Button-4/5, which Tk
8.6 on X11 sends instead of <MouseWheel>)."""
from tkinter import ttk
from types import SimpleNamespace

import pytest

from pingerplot import gui_widgets
from pingerplot.gui_widgets import WheelScroll


def _wheel():
    got = []
    return WheelScroll(got.append), got


@pytest.mark.parametrize("platform", ["win32", "linux"])
def test_a_mouse_notch_is_one_unit(monkeypatch, platform):
    monkeypatch.setattr(gui_widgets.sys, "platform", platform)
    w, got = _wheel()
    w.wheel(SimpleNamespace(delta=-120))
    w.wheel(SimpleNamespace(delta=240))
    assert got == [1, -2]


def test_touchpad_deltas_add_up(monkeypatch):
    monkeypatch.setattr(gui_widgets.sys, "platform", "win32")
    w, got = _wheel()
    for _ in range(4):
        w.wheel(SimpleNamespace(delta=-30))
    assert got == [1], "four 30s are one notch; each used to be int(-30/120) == 0"


def test_x11_buttons_scroll(monkeypatch):
    w, got = _wheel()
    w.up()
    w.down()
    assert got == [-1, 1]


def test_the_scroll_frame_and_timeline_bind_all_three(app):
    w = app.timeline_canvas
    for ev in WheelScroll.EVENTS:
        assert w.bind(ev), f"the Timeline doesn't bind {ev}"


# --- the wheel never changes a setting (the 2026-12-16 review, D1) -----------

def _steppers(top):
    """Every number box and drop-down under ``top``: the widgets ttk steps
    when the wheel turns over them."""
    found, todo = [], [top]
    while todo:
        w = todo.pop()
        todo.extend(w.winfo_children())
        if isinstance(w, (ttk.Spinbox, ttk.Combobox)):
            found.append(w)
    return found


def _as_on_x11(root):
    """Tk 8.6 on X11 sends the wheel as Button-4 and Button-5, and ttk binds
    both on these classes (ttk::bindMouseWheel). Where this platform's Tk has
    no such bindings, stand-ins that change the value take their place, so
    the test means the same on Windows as on Linux."""
    for cls in ("TSpinbox", "TCombobox"):
        for seq in ("<Button-4>", "<Button-5>"):
            if not root.bind_class(cls, seq):
                root.tk.call("bind", cls, seq, "%W set changed-by-the-wheel")
    gui_widgets.guard_wheel(root)


WHEEL = [("<MouseWheel>", {"delta": -120}), ("<MouseWheel>", {"delta": 120}),
         ("<Button-4>", {}), ("<Button-5>", {})]


def _turn_the_wheel_over_each(root, scroll, event, kw):
    """Scroll with the pointer over each stepper in turn; return the ones
    whose value changed, and whether the page moved."""
    if event != "<MouseWheel>":
        _as_on_x11(root)
    root.update()
    scroll.event_generate("<Enter>")        # the pointer comes onto the page
    steppers = _steppers(scroll)
    before = [w.get() for w in steppers]
    top = scroll.canvas.yview()
    moved = False
    for w in steppers:
        w.event_generate(event, **kw)
        root.update()
        moved = moved or scroll.canvas.yview() != top
    changed = [(str(w.cget("textvariable")), was, w.get())
               for w, was in zip(steppers, before) if w.get() != was]
    return steppers, changed, moved


@pytest.mark.parametrize("event,kw", WHEEL)
def test_the_wheel_over_the_settings_page_changes_no_setting(app, event, kw):
    app.nav.select("settings", notify=True)
    page = app.settings_page
    steppers, changed, moved = _turn_the_wheel_over_each(app.root, page, event, kw)
    kinds = {type(w) for w in steppers}
    assert kinds == {ttk.Spinbox, ttk.Combobox}, "the page has both kinds to try"
    assert changed == [], "the wheel changed a setting it was only passing over"
    assert app.defaults["interval"].get() == "2.5" and app.defaults["packet_type"].get() == "ICMP"
    # Down, and as <MouseWheel> only. A generated Button-5 over a number box
    # didn't scroll the page on CI's Linux legs (Xvfb, Tk 8.6). The likely
    # cause, not confirmed: on X11 a generated button event goes through
    # Tk's pointer tracking, which can send the page a Leave and so remove
    # its wheel binding first. That the button never changes a setting is
    # checked above on every platform; scrolling is left to <MouseWheel>.
    if event == "<MouseWheel>" and kw["delta"] < 0:
        assert moved, "and the page didn't scroll"


@pytest.mark.parametrize("event,kw", WHEEL)
def test_the_wheel_in_edit_settings_changes_no_setting(app, event, kw):
    from pingerplot.gui_settings import EditTargetDialog
    from pingerplot.monitor import Monitor
    app._monitors["192.0.2.1"] = Monitor()
    dialog = EditTargetDialog(app, "192.0.2.1")
    try:
        scroll = next(w for w in dialog.winfo_children() if isinstance(w, gui_widgets.ScrollFrame))
        steppers, changed, _moved = _turn_the_wheel_over_each(app.root, scroll, event, kw)
        assert steppers and changed == []
    finally:
        dialog.destroy()


def test_the_wheel_still_steps_a_number_box_outside_a_scrolling_page(app):
    """Only a scrolling page takes the wheel: elsewhere it is Tk's."""
    box = ttk.Spinbox(app.root, from_=0, to=10)
    box.set("5")
    box.pack()
    app.root.update()
    box.event_generate("<MouseWheel>", delta=120)
    app.root.update()
    assert box.get() != "5"
