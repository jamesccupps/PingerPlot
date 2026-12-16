"""Copy report, in the ⋯ menu (the 2026-12-16 review, F1).

The headless runner builds an mtr-style table for a ticket to an ISP; the
window had no way to get it. Copy report puts the selected target's table on
the clipboard with what a ticket needs around it: when, what the numbers
cover, whether the destination answers and where the trouble is.
"""
import time

import pytest

from pingerplot import __version__, gui, icmp
from pingerplot.monitor import Monitor
from gui_harness import write_session

NAME = "svc.example.net"
T0 = time.mktime((2026, 12, 15, 14, 38, 0, 0, 0, -1))


def _target(app, reached=True, hops=3, rounds=30, loss_from=None):
    """A configured, running target with ``rounds`` probes at each hop, two
    seconds apart; with ``loss_from``, every fourth probe from that hop on
    is lost. Not probing: nothing touches the network."""
    m = Monitor()
    m.target_input, m.target_ip = NAME, "203.0.113.9"
    m.running = True
    m.reached_target = reached
    with m._lock:
        for ttl in range(1, hops + 1):
            last = reached and ttl == hops
            for i in range(rounds):
                lost = loss_from is not None and ttl >= loss_from and i % 4 == 0
                m._ensure_hop(ttl).record(
                    None if lost else 4.0 * ttl,
                    None if lost else ("203.0.113.9" if last else f"198.51.100.{ttl}"),
                    icmp.IP_REQ_TIMED_OUT if lost
                    else icmp.IP_SUCCESS if last else icmp.IP_TTL_EXPIRED_TRANSIT,
                    t=T0 + 2 * i)
            m._hops[ttl - 1].hostname = f"r{ttl}.example.net"
        m.route_len = hops
    app._monitors[NAME] = m
    app._activate(NAME)
    return m


@pytest.fixture
def clip(app, monkeypatch):
    """A stand-in clipboard (never the desktop's) and menus recorded, not posted."""
    app.copied, app.menus = [], []
    monkeypatch.setattr(app.root, "clipboard_clear", app.copied.clear)
    monkeypatch.setattr(app.root, "clipboard_append", app.copied.append)
    monkeypatch.setattr(app, "_popup", lambda menu, x, y: app.menus.append(menu))
    return app


def _menu_entry(app, label):
    app._header_menu(app.root)
    menu = app.menus[-1]
    for i in range(menu.index("end") + 1):
        if menu.type(i) == "command" and menu.entrycget(i, "label") == label:
            return menu, i
    raise AssertionError(f"no {label!r} in the ⋯ menu")


def test_copy_report_is_in_the_menu_and_copies_the_selected_target(clip):
    app = clip
    _target(app)
    menu, i = _menu_entry(app, "Copy report")
    assert menu.entrycget(i, "state") == "normal"
    menu.invoke(i)
    (text,) = app.copied
    assert text.startswith(f"PingerPlot {__version__} report on {NAME}, copied 20")
    assert "Copied the report" in app.note_label.cget("text")


def test_nothing_to_report_greys_it_out(clip):
    app = clip
    menu, i = _menu_entry(app, "Copy report")
    assert menu.entrycget(i, "state") == "disabled"
    app._copy_report()
    assert app.copied == [] and app.note_label.cget("text") == "No hop data to report yet"


def test_the_report_has_the_header_the_headless_table_and_the_verdict(clip):
    app = clip
    m = _target(app, loss_from=2)
    app._copy_report()
    (text,) = app.copied
    lines = text.splitlines()
    assert "Covers up to 30 probes a hop, sent 2026-12-15 14:38:00 to 14:38:58 (58 s)." in lines
    table = [ln for ln in gui.headless.format_report(NAME, m) if ln]
    assert "\n".join(table) in text, "the headless runner's table, as it prints it"
    assert f"{NAME}  [203.0.113.9]" in lines and "ICMP, 2.5s interval, 1000ms timeout" in text
    assert "The destination answers." in lines
    _rows, verdict = app._where_trouble(m.snapshot()[0], app._locator(NAME), True)
    assert verdict.startswith("Loss reaching the destination") and lines[-1] == verdict


def test_a_destination_that_never_answers_says_so_and_gets_no_mos(clip):
    app = clip
    _target(app, reached=False)
    app._copy_report()
    (text,) = app.copied
    assert "The destination doesn't answer: the last row is the last router that does." in text
    assert "MOS" not in text, "the last router's numbers aren't the destination's"


def test_a_paused_or_stopped_target_says_so(clip):
    app = clip
    m = _target(app)
    m.paused = True
    app._copy_report()
    assert "\nPaused.\n" in app.copied[0]
    m.paused, m.running = False, False
    app._copy_report()
    assert "\nStopped.\n" in app.copied[0]


def test_destination_only_says_hop_1_is_the_destination(clip):
    app = clip
    m = _target(app, hops=1)
    m.final_hop_only = True
    app._copy_report()
    assert "Destination only: the route isn't traced, so hop 1 is the destination." in app.copied[0]


def test_dscp_and_source_are_in_but_nothing_the_table_doesnt_show(clip, tmp_path):
    """The mode line says how the probes were sent. The log path, the webhook
    and other targets are nobody's business in a ticket."""
    app = clip
    other = _target(app)
    other.target_input = "other.example.net"
    app._monitors["other.example.net"] = app._monitors.pop(NAME)
    m = _target(app)
    m.dscp, m.source_ip = 46, "192.0.2.10"
    m.webhook_url = "https://hooks.example.net/T000/secret"
    m.log_path = str(tmp_path / "probe_svc.example.net.csv")
    app._copy_report()
    (text,) = app.copied
    assert "DSCP 46" in text and "from 192.0.2.10" in text
    for secret in ("hooks.example.net", "secret", str(tmp_path), "probe_", "other.example.net"):
        assert secret not in text


def test_a_saved_session_reports_under_its_own_name(clip, tmp_path, load_session):
    app = clip
    load_session(write_session(tmp_path / "s.json"))
    app._copy_report()
    (text,) = app.copied
    assert text.startswith(f"PingerPlot {__version__} report on example.net, copied")
    assert "\nFrom a saved session.\n" in text and "(loaded)" not in text
