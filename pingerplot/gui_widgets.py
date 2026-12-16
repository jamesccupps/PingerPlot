"""Small reusable pieces of the window: a scrolling frame, underlined
navigation, the target card, and the settings row."""
from __future__ import annotations

import re
import sys
import tkinter as tk
from tkinter import ttk
from typing import Callable, Dict, Optional, Sequence, Tuple


class WheelScroll:
    """Wheel events as whole scroll units, ``scroll(n)``, on every platform.

    Windows sends <MouseWheel> in multiples of 120 for a mouse but small
    deltas (30, say) for a precision touchpad, and int(-30 / 120) is 0: the
    touchpad never scrolled. The deltas now add up until they make a step.
    Tk 8.6 on X11 sends no <MouseWheel> at all, only Button-4 and Button-5,
    so on Linux the wheel did nothing. macOS sends small deltas, one per
    unit."""

    EVENTS = ("<MouseWheel>", "<Button-4>", "<Button-5>")

    def __init__(self, scroll) -> None:
        self._scroll, self._acc = scroll, 0.0

    def wheel(self, e) -> None:
        self._acc += -e.delta if sys.platform == "darwin" else -e.delta / 120
        steps = int(self._acc)
        if steps:
            self._acc -= steps
            self._scroll(steps)

    def up(self, _e=None) -> None:
        self._scroll(-1)

    def down(self, _e=None) -> None:
        self._scroll(1)

    def bind(self, widget) -> None:
        for ev, fn in zip(self.EVENTS, (self.wheel, self.up, self.down)):
            widget.bind(ev, fn)

    def bind_all(self, widget) -> None:
        for ev, fn in zip(self.EVENTS, (self.wheel, self.up, self.down)):
            widget.bind_all(ev, fn)

    @classmethod
    def unbind_all(cls, widget) -> None:
        for ev in cls.EVENTS:
            widget.unbind_all(ev)


# ttk steps a number box or a drop-down when the wheel turns over it. The
# sequences differ by platform and Tk version: <MouseWheel> everywhere,
# Button-4 and Button-5 on X11 with Tk 8.6, <TouchpadScroll> from Tk 9.
_WHEEL_STEPS = ("TSpinbox", "TCombobox")
_WHEEL_SEQUENCE = re.compile(r"MouseWheel|TouchpadScroll|Button(Press)?-[4-7]>")


def guard_wheel(widget) -> None:
    """Inside a ScrollFrame the wheel scrolls the page and nothing else.

    A class binding runs before the page's own, so scrolling down Settings
    with the pointer passing over "Probe every" took it from 2.5 to 2.0, and
    over "Probe type" from ICMP to TCP, each saved a second later. Every
    wheel binding of those two classes now does nothing for a widget inside
    a ScrollFrame; anywhere else it works as Tk made it. Once per
    interpreter does it, and calling again is harmless."""
    root = widget.nametowidget(".")
    inside = getattr(root, "_wheel_guard", None)
    if inside is None:
        def in_scroll_frame(path: str) -> int:
            try:
                w = root.nametowidget(path)
            except KeyError:
                return 0
            while w is not None:
                if isinstance(w, ScrollFrame):
                    return 1
                w = w.master
            return 0
        inside = root._wheel_guard = root.register(in_scroll_frame)
    for cls in _WHEEL_STEPS:
        for seq in root.tk.splitlist(root.tk.call("bind", cls)):
            script = str(root.tk.call("bind", cls, seq))
            if _WHEEL_SEQUENCE.search(seq) and inside not in script:
                root.tk.call("bind", cls, seq, f"if {{![{inside} %W]}} {{\n{script}\n}}")


class ScrollFrame(ttk.Frame):
    """A vertically scrolling frame. Put children in ``.inner``.

    The mouse wheel scrolls it while the pointer is over it, and only when
    there is something to scroll: Tk binds the wheel per widget, so the
    binding is added on enter and removed on leave. Number boxes and
    drop-downs inside it leave the wheel to it (guard_wheel).
    """

    def __init__(self, parent, look, style: str = "TFrame") -> None:
        super().__init__(parent, style=style)
        self.look = look
        self.canvas = tk.Canvas(self, highlightthickness=0, bd=0, bg=look.c["bg"])
        self.inner = ttk.Frame(self.canvas, style=style)
        self._win = self.canvas.create_window(0, 0, window=self.inner, anchor="nw")
        self.vsb = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.vsb.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        self.vsb.pack(side="right", fill="y")
        self.inner.bind("<Configure>", self._on_inner)
        self.canvas.bind("<Configure>", self._on_canvas)
        self.wheel = WheelScroll(self._scroll)
        self.bind("<Enter>", lambda _e: self.wheel.bind_all(self))
        self.bind("<Leave>", lambda _e: WheelScroll.unbind_all(self))
        guard_wheel(self)

    def _on_inner(self, _e=None) -> None:
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))

    def _on_canvas(self, e) -> None:
        self.canvas.itemconfigure(self._win, width=e.width)

    def _scroll(self, units: int) -> None:
        if self.inner.winfo_reqheight() > self.canvas.winfo_height():
            self.canvas.yview_scroll(units, "units")

    def recolor(self) -> None:
        self.canvas.configure(bg=self.look.c["bg"])


class Nav(ttk.Frame):
    """Text tabs with an accent underline under the current one: the house
    navigation (UniFi Stock Watcher, Slate). Each tab takes the keyboard's
    focus (Tab), Return or Space chooses it, and Left and Right move to the
    next tab and choose it."""

    def __init__(self, parent, look, items: Sequence[Tuple[str, str]],
                 on_select: Callable[[str], None]) -> None:
        super().__init__(parent)
        self.look = look
        self.on_select = on_select
        self.current: Optional[str] = None
        self._labels: Dict[str, ttk.Label] = {}
        self._bars: Dict[str, ttk.Frame] = {}
        S = look.S
        for i, (key, text) in enumerate(items):
            cell = ttk.Frame(self)
            cell.grid(row=0, column=i, padx=(0 if i == 0 else S(20), 0), sticky="s")
            lab = ttk.Label(cell, text=text, style="Nav.TLabel", cursor="hand2", takefocus=True)
            lab.pack(side="top")
            bar = ttk.Frame(cell, height=S(3), style="TFrame")
            bar.pack(side="top", fill="x")
            lab.bind("<Button-1>", lambda _e, k=key: self.select(k, notify=True))
            for ev in ("<Return>", "<KP_Enter>", "<space>"):
                lab.bind(ev, lambda _e, k=key: self.select(k, notify=True))
            lab.bind("<Left>", lambda _e, k=key: self._step(k, -1))
            lab.bind("<Right>", lambda _e, k=key: self._step(k, 1))
            self._labels[key], self._bars[key] = lab, bar

    def _step(self, key: str, delta: int) -> None:
        keys = list(self._labels)
        nxt = keys[(keys.index(key) + delta) % len(keys)]
        self._labels[nxt].focus_set()
        self.select(nxt, notify=True)

    def select(self, key: str, notify: bool = False) -> None:
        self.current = key
        for k, lab in self._labels.items():
            on = k == key
            lab.configure(style="NavActive.TLabel" if on else "Nav.TLabel")
            self._bars[k].configure(style="NavBar.TFrame" if on else "TFrame")
        if notify:
            self.on_select(key)


class TargetCard(ttk.Frame):
    """One monitored target in the list: a status dot, its name (or its
    label, with the name under it) and state, and the destination's numbers. Click selects; right-click or the ⋯
    button opens its menu. From the keyboard the list works like a list box:
    Tab reaches the selected card, Up and Down select the one above or below
    (``on_step``), and the Menu key or Shift+F10 opens its menu."""

    DOTS = {"ok": "green", "alert": "red", "warn": "amber", "idle": "text3", "paused": "text3",
            "waiting": "amber", "silent": "text2"}
    # A ring, not a dot, for a target with no reading of its own: one whose
    # destination isn't answering, or that hasn't been able to start.
    RINGS = ("silent", "waiting")

    def __init__(self, parent, look, name: str, on_select: Callable[[str], None],
                 on_menu: Callable[[str, int, int], None],
                 on_step: Optional[Callable[[str, int], None]] = None) -> None:
        super().__init__(parent, style="Tile.TFrame", padding=(look.S(12), look.S(8)), takefocus=False)
        self.look, self.name = look, name
        S = look.S
        self.columnconfigure(1, weight=1)
        self.dot = ttk.Label(self, text="●", style="Card.Dot.TLabel")
        self.dot.grid(row=0, column=0, rowspan=3, sticky="n", padx=(0, S(10)), pady=(S(1), 0))
        self.title = ttk.Label(self, text=name, style="Card.Strong.TLabel")
        self.title.grid(row=0, column=1, sticky="w")
        # The target under its label; there only while it has one.
        self.under = ttk.Label(self, text="", style="Card.Muted.TLabel")
        self.under.grid(row=1, column=1, sticky="w")
        self.under.grid_remove()
        self.stats = ttk.Label(self, text="", style="Card.Muted.TLabel")
        self.stats.grid(row=2, column=1, sticky="w")
        self.more = ttk.Button(self, text=look.icon("more"), style="Card.Icon.Subtle.TButton",
                               width=0, command=self._menu_from_button)
        self.more.grid(row=0, column=2, rowspan=3, sticky="e", padx=(S(6), 0))
        self.on_menu = on_menu
        for w in (self, self.dot, self.title, self.under, self.stats):
            w.bind("<Button-1>", lambda _e: on_select(self.name))
            w.bind("<Button-3>", lambda e: on_menu(self.name, e.x_root, e.y_root))
        if on_step is not None:
            self.bind("<Up>", lambda _e: on_step(self.name, -1))
            self.bind("<Down>", lambda _e: on_step(self.name, 1))
        # The Menu key is <App> on Windows and <Menu> on X11; Tk rejects a
        # keysym its platform doesn't have.
        for ev in ("<Shift-F10>", "<App>", "<Menu>"):
            try:
                self.bind(ev, lambda _e: self._menu_from_button())
            except tk.TclError:
                pass
        self._state = None

    def _menu_from_button(self) -> None:
        self.on_menu(self.name, self.more.winfo_rootx(),
                     self.more.winfo_rooty() + self.more.winfo_height())

    def update_card(self, state: str, title: str, stats: str, selected: bool,
                    under: str = "") -> None:
        """``title`` is the target or its label; ``under``, the target when
        the title is its label."""
        key = (state, title, under, stats, selected, self.look.c["bg"])
        if key == self._state:
            return                      # nothing changed: don't make Tk relayout
        self._state = key
        style = "Alert.Tile.TFrame" if state == "alert" else (
            "Selected.Tile.TFrame" if selected else "Tile.TFrame")
        # Only the selected card is in the Tab order (Up and Down move on).
        self.configure(style=style, takefocus=bool(selected))
        self.dot.configure(foreground=self.look.c[self.DOTS.get(state, "text3")],
                           text="○" if state in self.RINGS else "●")
        self.title.configure(text=title)
        self.under.configure(text=under)
        self.under.grid() if under else self.under.grid_remove()
        self.stats.configure(text=stats)


def setting_row(parent, look, title: str, description: str = "",
                control: Optional[Callable[[ttk.Frame], tk.Widget]] = None,
                first: bool = False) -> ttk.Frame:
    """A row in a settings card: a title and an optional description on the
    left, the control on the right, a divider above all but the first."""
    S = look.S
    if not first:
        ttk.Frame(parent, style="Divider.TFrame", height=1).pack(side="top", fill="x", padx=S(14))
    row = ttk.Frame(parent, style="Card.TFrame", padding=(S(16), S(10)))
    row.pack(side="top", fill="x", padx=S(1))
    row.columnconfigure(0, weight=1)
    ttk.Label(row, text=title, style="Card.TLabel").grid(row=0, column=0, sticky="w")
    if description:
        ttk.Label(row, text=description, style="Card.Muted.TLabel",
                  wraplength=S(460), justify="left").grid(row=1, column=0, sticky="w", pady=(S(2), 0))
    if control is not None:
        w = control(row)
        w.grid(row=0, column=1, rowspan=2, sticky="e", padx=(S(16), 0))
    return row


def section(parent, look, heading: str) -> ttk.Frame:
    """A heading over a rounded card; rows go in the returned card."""
    S = look.S
    ttk.Label(parent, text=heading, style="Heading.TLabel").pack(
        side="top", anchor="w", pady=(S(18), S(8)))
    card = ttk.Frame(parent, style="Tile.TFrame", padding=(S(1), S(4)))
    card.pack(side="top", fill="x")
    return card


def windowing_system(widget) -> str:
    return str(widget.tk.call("tk", "windowingsystem"))


def bind_context_menu(widget, at_pointer: Callable, at_keyboard: Callable) -> None:
    """Every way a context menu is asked for. ``at_pointer(event)`` for the
    right button: Button-3, and on a Mac also Button-2 (the right button
    there before Tk 8.7) and Control-click. ``at_keyboard(event)`` for the
    Menu key and Shift+F10."""
    pointer = ["<Button-3>"]
    if windowing_system(widget) == "aqua":
        pointer += ["<Button-2>", "<Control-Button-1>"]
    for ev in pointer:
        widget.bind(ev, at_pointer)
    # The Menu key is <App> on Windows and <Menu> on X11; Tk rejects a
    # keysym its platform doesn't have.
    for ev in ("<Shift-F10>", "<App>", "<Menu>"):
        try:
            widget.bind(ev, at_keyboard)
        except tk.TclError:
            pass


def fit_columns(tree: ttk.Treeview, flex: Dict[str, Tuple[int, int]]) -> Callable[..., None]:
    """Keep every column of ``tree`` on screen: the columns not in ``flex``
    keep their width, and the ``flex`` ones (key -> (preferred, minimum),
    screen pixels) share what's left, each shortening toward its minimum
    before anything is pushed out of view.

    ttk's own ``stretch`` only hands out spare width; it doesn't take it
    back when the table is narrower than its columns, so a long table simply
    lost its right-hand columns (the hop table's numbers, once Location and
    Network joined it). Returns the fitting, for a caller that widens a
    fixed column itself."""
    for key in flex:
        tree.column(key, stretch=False)

    def fit(event=None) -> None:
        width = event.width if event is not None else tree.winfo_width()
        if width <= 1:
            return
        fixed = sum(int(tree.column(c, "width")) for c in tree["columns"] if c not in flex)
        if "tree" in str(tree.cget("show")):
            fixed += int(tree.column("#0", "width"))
        room = width - fixed - 4
        preferred = sum(p for p, _m in flex.values())
        floor = sum(m for _p, m in flex.values())
        for key, (pref, minimum) in flex.items():
            if room >= preferred:
                share = pref + (room - preferred) * pref // preferred
            elif room > floor:
                share = minimum + (room - floor) * (pref - minimum) // max(1, preferred - floor)
            else:
                share = minimum
            tree.column(key, width=max(minimum, int(share)))
    tree.bind("<Configure>", fit, add="+")
    return fit


def text_px(widget, font, text: str) -> int:
    """How wide ``text`` is in ``font``, in screen pixels."""
    return int(widget.tk.call("font", "measure", font, text))


def address_width(widget, font, addresses, base: int, room: int, pad: int) -> int:
    """The width for a column of addresses: ``base``, which holds an IPv4
    address (15 characters), unless an IPv6 one (up to 39) needs more. Each
    is measured, as the font is proportional and the longest isn't the
    widest (ffff is narrower than 8888), plus ``pad``. Never past ``room``,
    what the table has once its other columns are at their narrowest, so
    the numbers stay in view: in a window too narrow for a whole address it
    is cut off, as names are."""
    wide = {a for a in addresses if a and len(a) > 15}
    if not wide:
        return base
    need = max(text_px(widget, font, a) for a in wide) + pad
    return max(base, min(need, room))


def side_scroll(tree: ttk.Treeview, parent) -> ttk.Scrollbar:
    """A horizontal scrollbar for ``tree`` that's there only when its columns
    don't fit: in a narrow window nothing is cut off out of reach, and in a
    wide one there's no empty bar."""
    bar = ttk.Scrollbar(parent, orient="horizontal", command=tree.xview,
                        style="Card.Horizontal.TScrollbar")

    def update(first, last) -> None:
        if float(first) <= 0.0 and float(last) >= 1.0:
            bar.pack_forget()
        elif not bar.winfo_ismapped():
            bar.pack(side="bottom", fill="x", before=tree)
        bar.set(first, last)
    tree.configure(xscrollcommand=update)
    return bar
