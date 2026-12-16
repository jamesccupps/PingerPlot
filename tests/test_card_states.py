"""What a target's card and header line say when it has no reading of its own.

A destination that never answers is trimmed from the hop list, so the last
row is the deepest router that does. The card showed that router's numbers
under a green dot ("6 hops · 0% loss · 24 ms") and the detail line called them
"Destination": a host that was down looked the same as a healthy one. In the
owner's history, 9 of 34 targets were like that.
"""
from pingerplot import icmp
from pingerplot.monitor import Monitor

NAME = "host.example.net"


def _target(app, reached, hops=3):
    m = Monitor()
    m.target_input, m.target_ip = NAME, "203.0.113.9"
    m.running = True
    m.reached_target = reached
    with m._lock:
        for ttl in range(1, hops + 1):
            last = reached and ttl == hops
            for _ in range(5):
                m._ensure_hop(ttl).record(
                    4.0 * ttl, "203.0.113.9" if last else f"198.51.100.{ttl}",
                    icmp.IP_SUCCESS if last else icmp.IP_TTL_EXPIRED_TRANSIT)
        m.route_len = hops
    app._monitors[NAME] = m
    app._activate(NAME)
    return m


def _show(app):
    app._update_cards()
    views, status, ip, _name = app.monitor.snapshot()
    app._update_detail(views, status, ip)
    app._update_table(views)
    card = app._cards[NAME]
    return card, app.detail_stats.cget("text")


def test_a_destination_that_answers_is_green_and_called_the_destination(app):
    _target(app, reached=True)
    card, line = _show(app)
    assert app._state_of(NAME, app._monitors[NAME]) == "ok"
    assert card.dot.cget("text") == "●" and "MOS" in card.stats.cget("text")
    assert line.startswith("Destination: 0% loss")
    assert app.tree.item("3", "tags") == ("dest",)


def test_a_destination_that_never_answers_is_not_shown_as_healthy(app):
    m = _target(app, reached=False)
    card, line = _show(app)
    assert app._state_of(NAME, m) == "silent"
    assert card.dot.cget("text") == "○", "a ring: no reading of its own"
    assert card.stats.cget("text") == "No reply from the destination  ·  3 hops answer"
    assert line == ("The destination isn't answering. Last hop that does: hop 3, "
                    "0% loss  ·  12 ms average")
    assert "Destination:" not in line
    assert app.tree.item("3", "tags") != ("dest",), "the last router isn't tinted as the destination"


def test_destination_only_mode_says_so_without_counting_hops(app):
    m = _target(app, reached=False, hops=1)
    m.final_hop_only = True
    card, _line = _show(app)
    assert card.stats.cget("text") == "No reply from the destination"


def test_a_target_waiting_to_try_again_says_why(app):
    m = _target(app, reached=False, hops=0)
    m.retrying = "Cannot resolve 'host.example.net': getaddrinfo failed"
    card, _line = _show(app)
    assert app._state_of(NAME, m) == "waiting"
    assert card.stats.cget("text") == "Name not found  ·  trying again"
    m.retrying = "No route to 203.0.113.9 from this computer (x). Check the network connection."
    card, _line = _show(app)
    assert card.stats.cget("text") == "No network route  ·  trying again"


def test_targets_added_in_the_window_try_again_by_themselves(app, monkeypatch):
    started = []
    monkeypatch.setattr(Monitor, "start", lambda self, target, **kw: started.append(self))
    app._start("192.0.2.80")
    assert started and started[0].auto_retry is True
