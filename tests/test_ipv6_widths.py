"""IPv6 addresses fit where addresses are shown.

An IPv6 address is up to 39 characters; every table was sized for IPv4's
15. The text reports (Copy report, the headless report, the comparison, the
self-test) had a fixed 16-character column, so the rest of each row slid
out of line; the hop table's Address column cut the address off. And an
address's colons aren't allowed in a Windows file name, which is what the
Export and Save session dialogs suggested.
"""
import io
from contextlib import redirect_stdout

from pingerplot import compare, gui, headless, icmp, selftest
from pingerplot.model import HopView
from pingerplot.monitor import Monitor

LONG = "2001:db8:ffff:ffff:ffff:ffff:ffff:fffe"       # 38 characters


def _monitor():
    m = Monitor()
    m.target_input = m.target_ip = "2001:db8::9"
    m.reached_target = True
    with m._lock:
        m._ensure_hop(1).record(1.0, "192.0.2.1", icmp.IP_TTL_EXPIRED_TRANSIT)
        m._ensure_hop(2).record(9.0, LONG, icmp.IP_TTL_EXPIRED_TRANSIT)
        m._ensure_hop(3).record(12.0, "2001:db8::9", icmp.IP_SUCCESS)
    return m


def _aligned(lines, header_word, row_marker):
    """The column after Address starts at the same place on every line."""
    header = next(line for line in lines if header_word in line)
    rows = [line for line in lines if row_marker in line]
    col = header.index(header_word) + len(header_word)
    return rows and all(line.index(row_marker) + len(row_marker) == col for line in rows)


def test_the_report_keeps_its_columns_with_ipv6():
    lines = headless.format_report("v6", _monitor())
    assert any(LONG + " " in line for line in lines), "the address is whole"
    assert _aligned(lines, "Loss", "%"), "\n".join(lines)
    rule = next(line for line in lines if set(line.strip()) == {"-"})
    assert len(rule) >= len(next(line for line in lines if "Hostname" in line)) - 8


def test_an_ipv4_report_is_as_it_was():
    m = Monitor()
    m.target_input = m.target_ip = "192.0.2.9"
    with m._lock:
        m._ensure_hop(1).record(9.0, "192.0.2.9", icmp.IP_SUCCESS)
    lines = headless.format_report("v4", m)
    assert any(line.startswith(f"  {'Hop':>3}  {'Address':<16} ") for line in lines)
    assert "  " + "-" * 106 in lines


def test_the_comparison_keeps_its_columns_with_ipv6():
    base = [compare.HopStats(1, "192.0.2.1", "", 10, 0.0, 1.0, 0.1),
            compare.HopStats(2, LONG, "", 10, 0.0, 6.0, 0.1)]
    now = [compare.HopStats(1, "192.0.2.1", "", 10, 0.0, 1.0, 0.1),
           compare.HopStats(2, LONG, "", 10, 5.0, 6.0, 0.1)]
    lines = compare.format_comparison(compare.compare(base, now, target="v6"))
    assert any(LONG + " " in line for line in lines), "the address is whole"
    header = next(line for line in lines if "Address" in line)
    rows = [line for line in lines if "192.0.2.1" in line or LONG in line]
    col = header.index("Loss%") + len("Loss%")
    assert all(line[col - 1].isdigit() for line in rows), "\n".join(lines)


def test_the_self_test_table_keeps_its_columns():
    views = [HopView(ttl=1, address=LONG, hostname="", last_status=0, sent=1, received=1,
                     loss_pct=0.0, current=5.0, avg=5.0, best=5.0, worst=5.0, jitter=0.0),
             HopView(ttl=2, address="192.0.2.1", hostname="", last_status=0, sent=1, received=1,
                     loss_pct=0.0, current=5.0, avg=5.0, best=5.0, worst=5.0, jitter=0.0)]
    out = io.StringIO()
    with redirect_stdout(out):
        selftest._print_table(views)
    lines = out.getvalue().splitlines()
    assert _aligned(lines, "Loss", "%")


# --- the window ---------------------------------------------------------------------------

def _view(ttl, address):
    return HopView(ttl=ttl, address=address, hostname="", last_status=0, sent=5, received=5,
                   loss_pct=0.0, current=4.0, avg=4.0, best=4.0, worst=4.0, jitter=0.1)


def test_the_address_column_widens_for_ipv6_and_back(app, monkeypatch):
    table = [2000]
    monkeypatch.setattr(app.tree, "winfo_width", lambda: table[0])
    app._monitors["2001:db8::9"] = Monitor()
    app._active = "2001:db8::9"
    try:
        base = int(app.tree.column("address", "width"))
        app._update_table([_view(1, "192.0.2.1"), _view(2, LONG)])
        wide = int(app.tree.column("address", "width"))
        assert wide > base and wide >= app._text_px(LONG)
        # Narrow: never so wide that the numbers go out of sight.
        others = sum(app.s(gui.TEXT_MIN.get(k, w)) for k, _t, w, _a in gui.COLUMNS if k != "address")
        table[0] = others + base + 40
        app._update_table([_view(1, "192.0.2.1"), _view(2, LONG)])
        assert base <= int(app.tree.column("address", "width")) <= base + 40
        table[0] = 2000
        app._update_table([_view(1, "192.0.2.1")])
        assert int(app.tree.column("address", "width")) == base
    finally:
        app._monitors.pop("2001:db8::9").shutdown()


def test_a_suggested_file_name_has_no_colons(app, monkeypatch):
    m = _monitor()
    app._monitors["2001:db8::9"] = m
    app._active = "2001:db8::9"
    asked = []
    monkeypatch.setattr(gui.filedialog, "asksaveasfilename", lambda **kw: asked.append(kw) or "")
    try:
        app._export()
        app._save_session()
        assert [kw["initialfile"] for kw in asked] == ["pingerplot_2001_db8__9.csv",
                                                       "pingerplot_2001_db8__9.json"]
    finally:
        app._monitors.pop("2001:db8::9").shutdown()


def test_the_source_address_box_holds_an_ipv6_address(app):
    """The box was 18 characters wide, for IPv4's 15."""
    from tkinter import ttk
    app._show_page("settings")

    def entries(w):
        for child in w.winfo_children():
            yield child
            yield from entries(child)
    box = next(e for e in entries(app.settings_page) if isinstance(e, ttk.Entry)
               and str(e.cget("textvariable")) == str(app.defaults["source_ip"]))
    assert int(box.cget("width")) * app._text_px("0") >= app._text_px("2001:db8:5555:6666:7777:8888:9999:aaaa")


def _details_router_column(app, target, addresses, keep=False):
    import time
    from pingerplot import gui_hopinfo
    now = time.time()
    rec = app.recorder
    run = rec.begin_run(target, "icmp", None, {})
    for i, addr in enumerate(addresses * 30):
        rec.probe(run, now - 3600 + i, i, 3, addr, 5.0, 0)
    rec.end_run(run)
    rec.flush()
    win = gui_hopinfo.HopDetails(app, target, 3, addresses[0], None)
    try:
        tree, = [w for w in win.winfo_children()[0].winfo_children() if w.winfo_class() == "Treeview"]
        assert sorted(tree.item(i, "values")[0] for i in tree.get_children()) == sorted(addresses)
        if keep:
            return win, tree
        return int(tree.column("router", "width"))
    finally:
        if not keep:
            win.destroy()


def test_the_details_router_column_holds_an_ipv6_address(app):
    """It was 140 px, for IPv4."""
    assert _details_router_column(app, "v4.example.net", ["192.0.2.1", "192.0.2.2"]) == app.s(140)
    width = _details_router_column(app, "v6.example.net", ["2001:db8:5555:6666:7777:8888:9999:aaaa", LONG])
    assert width >= app._text_px("2001:db8:5555:6666:7777:8888:9999:aaaa")


def test_the_details_location_gives_way_for_a_wider_font(app, monkeypatch):
    """Linux's default font is wider than Segoe UI: a whole IPv6 address
    needed 314 px there, and beside a 130 px Location the column was held to
    304 (CI, 2026-12). Location shortens, down to 70 px, as text columns do
    in the other tables, and every column still fits the table."""
    from pingerplot import gui_widgets
    real = gui_widgets.text_px
    monkeypatch.setattr(gui_widgets, "text_px",
                        lambda w, f, text: app.s(314) if len(text) > 15 else real(w, f, text))
    win, tree = _details_router_column(app, "wide.example.net", ["2001:db8:5555:6666:7777:8888:9999:aaaa"],
                                       keep=True)
    try:
        assert int(tree.column("router", "width")) >= app.s(314)
        win._fit_routers(type("E", (), {"width": app.s(600)})())
        widths = {c: int(tree.column(c, "width")) for c in tree["columns"]}
        assert widths["where"] >= app.s(70)
        assert sum(widths.values()) <= app.s(600) - 4, widths
    finally:
        win.destroy()


def _history_page(app, target, addresses):
    import time
    now = time.time()
    rec = app.recorder
    run = rec.begin_run(target, "icmp", None, {})
    for i in range(30):
        for ttl, addr in enumerate(addresses, 1):
            rec.probe(run, now - 1800 + i, i, ttl, addr, 3.0, 0)
    rec.end_run(run)
    rec.flush()
    app._show_page("history", target)
    page = app.history_page
    deadline = time.monotonic() + 10
    while page.data is None or page.data.get("target") != target:
        assert time.monotonic() < deadline, "the history never loaded"
        while not app._ui_jobs.empty():
            app._ui_jobs.get()()
        time.sleep(0.02)
    app.root.update()
    return page


def test_the_history_hops_table_holds_an_ipv6_router(app, monkeypatch):
    """The Hops table's Address column was 130 px, for IPv4."""
    page = _history_page(app, "v6.example.net", [LONG, "2001:db8::9"])
    monkeypatch.setattr(page.hops_tree, "winfo_width", lambda: 2000)
    page._fit_router_column()
    tree = page.hops_tree
    assert tree.item(tree.get_children()[0], "values")[0] == LONG
    assert int(tree.column("router", "width")) >= app._text_px(LONG)
    # A narrow page: never so wide that the numbers go out of view.
    monkeypatch.setattr(page.hops_tree, "winfo_width", lambda: 700)
    page._fit_router_column()
    assert int(tree.column("router", "width")) == app.s(130)


def test_an_ipv4_history_keeps_its_address_width(app, monkeypatch):
    page = _history_page(app, "v4.example.net", ["192.0.2.1", "192.0.2.9"])
    monkeypatch.setattr(page.hops_tree, "winfo_width", lambda: 2000)
    page._fit_router_column()
    assert int(page.hops_tree.column("router", "width")) == app.s(130)


def test_the_history_target_picker_holds_an_ipv6_target(app):
    """30 characters cut an IPv6 target (up to 39) off; only a list with
    one in it widens the box, as at the narrowest window the bar has no
    room to spare."""
    page = _history_page(app, "v4.example.net", ["192.0.2.1", "192.0.2.9"])
    assert int(page.target_box.cget("width")) == 30
    target = "2001:db8:5555:6666:7777:8888:9999:aaaa"
    page = _history_page(app, target, [target])
    assert int(page.target_box.cget("width")) * app._text_px("0") >= app._text_px(target)
