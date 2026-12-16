"""An alert says where on the path the trouble is (the Map's verdict), in its
event text and, as data, in the webhook payload. Places come from routers'
names only, so the headless runner says it too."""
import threading

from pingerplot import monitor as monmod
from pingerplot.model import Hop
from pingerplot.monitor import Monitor

DEST = "203.0.113.10"


def _record(hop, rtts, addr):
    for r in rtts:
        hop.record(r, addr if r is not None else None, 0 if r is not None else 11010)


def _lossy_path():
    """Boston fine; loss that reaches the destination starts in Chicago."""
    h1, h2, h3, h4 = Hop(1), Hop(2), Hop(3), Hop(4)
    _record(h1, [4.0] * 20, "198.51.100.1")
    _record(h2, ([30.0] * 3 + [None]) * 5, "198.51.100.2")       # 25% from here on
    _record(h3, ([31.0] * 3 + [None]) * 5, "198.51.100.3")
    _record(h4, ([32.0] * 3 + [None]) * 5, DEST)
    # Named once answering, as the resolver does (a new router clears the name).
    for h, name in ((h1, "ae1.cr1.bos1.example.net"), (h2, "ae2.cr2.chcgil09.example.net"),
                    (h3, "core3.example.net")):
        h.hostname = name
    return [h1, h2, h3, h4]


def _monitor():
    m = Monitor()
    m.alert_enabled, m.reached_target, m.alert_sound = True, True, False
    m.alert_loss_pct, m.alert_latency_ms, m.alert_window = 20.0, 0.0, 20
    m._hops = _lossy_path()
    m.route_len = 4
    return m


def test_the_alert_says_where_the_loss_starts():
    m = _monitor()
    m._evaluate_alerts(4)
    events, _last = m.events_after(-1)
    (alert,) = [e.text for e in events if e.kind == "alert"]
    assert alert.startswith("ALERT: Hop 4 (203.0.113.10): 25% packet loss")
    assert "Loss reaching the destination starts in Chicago, US (hop 2, 25%)" in alert
    m.shutdown()


def test_the_webhook_gets_the_places_as_data(monkeypatch):
    sent, done = [], threading.Event()

    def fake_send(url, payload):
        sent.append(payload)
        done.set()
    monkeypatch.setattr(monmod, "_send_webhook", fake_send)
    m = _monitor()
    m.webhook_url = "https://hooks.example.com/services/x"
    m._evaluate_alerts(4)
    assert done.wait(5)
    (payload,) = sent
    assert payload["event"] == "alert" and "Chicago, US" in payload["text"]
    chicago = next(p for p in payload["where"] if p["place"] == "Chicago, US")
    assert chicago == {"place": "Chicago, US", "hops": [2], "delay_added_ms": 26.0, "loss_starts_pct": 25.0}
    assert all(set(p) == {"place", "hops", "delay_added_ms", "loss_starts_pct"} for p in payload["where"])
    m.shutdown()


def test_a_router_without_a_city_in_its_name_stands_for_itself():
    m = _monitor()
    m._hops[1].hostname = "edge7.example.net"
    verdict, rows = m._where(4)
    assert "starts at edge7.example.net (hop 2, 25%)" in verdict
    m.shutdown()


def test_loss_from_a_first_hop_with_no_name_reads_as_it_does_on_the_map():
    """The alert and the Map's verdict are one sentence: both name a router
    with no place by its name or address."""
    m = _monitor()
    home = m._hops[0] = Hop(1)
    _record(home, ([3.0] * 3 + [None]) * 5, "192.168.1.1")           # the loss starts at home
    home.hostname = ""
    verdict, rows = m._where(4)
    assert verdict.startswith("Loss reaching the destination starts at 192.168.1.1 (hop 1, 25%)")
    assert rows[0].place == "192.168.1.1" and rows[0].ttls == [1]
    m.shutdown()


def test_the_alert_does_not_place_a_router_where_its_round_trip_rules_out():
    """sto1.dc.example.net answers in 1 ms, ahead of routers in Boston (3 ms)
    and New York (9 ms): the alert said the loss "starts in Stockholm, SE"."""
    m = _monitor()
    names = ("sto1.dc.example.net", "ae1.cr1.bos1.example.net", "ae2.cr2.nyc2.example.net")
    hops = [Hop(1), Hop(2), Hop(3), Hop(4)]
    for h, rtt in zip(hops, (1.0, 3.0, 9.0, 12.0)):
        _record(h, ([rtt] * 3 + [None]) * 5, DEST if h.ttl == 4 else f"198.51.100.{h.ttl}")
    for h, name in zip(hops, names):
        h.hostname = name
    m._hops = hops
    verdict, rows = m._where(4)
    assert verdict.startswith("Loss reaching the destination starts at sto1.dc.example.net (hop 1, 25%)")
    assert "Stockholm" not in verdict and "Stockholm, SE" not in [r.place for r in rows]
    assert {"Boston, US", "New York, US"} <= {r.place for r in rows}, "names that fit still place"
    m.shutdown()


def test_no_loss_is_claimed_while_the_destination_has_never_answered():
    m = _monitor()
    m.reached_target = False        # the hops end at the last router that answers
    verdict, rows = m._where(4)
    assert verdict.startswith("The destination doesn't answer, so where loss starts can't be told")
    assert "Loss reaching" not in verdict and all(r.loss_starts == 0 for r in rows)
    m.shutdown()


def test_an_alert_from_a_handful_of_probes_says_nothing_of_where(monkeypatch):
    """A 4-probe alert window fires on 4 probes; where the loss starts can't
    be told from them. The text leaves it out; the webhook still gets the
    places and what was measured."""
    sent, done = [], threading.Event()
    monkeypatch.setattr(monmod, "_send_webhook", lambda url, payload: (sent.append(payload), done.set()))
    m = _monitor()
    m.alert_window = 4
    m.webhook_url = "https://hooks.example.com/services/x"
    hops = [Hop(1), Hop(2)]
    _record(hops[0], [4.0] * 4, "198.51.100.1")
    _record(hops[1], [30.0, None, 31.0, None], DEST)
    hops[0].hostname = "ae1.cr1.bos1.example.net"
    m._hops, m.route_len = hops, 2
    m._evaluate_alerts(2)
    events, _last = m.events_after(-1)
    (alert,) = [e.text for e in events if e.kind == "alert"]
    assert alert == "ALERT: Hop 2 (203.0.113.10): 50% packet loss over last 4 probes"
    assert done.wait(5)
    assert sent[0]["where"] == [
        {"place": "203.0.113.10", "hops": [2], "delay_added_ms": 26.5, "loss_starts_pct": 50.0},
        {"place": "Boston, US", "hops": [1], "delay_added_ms": 4.0, "loss_starts_pct": 0.0}]
    m.shutdown()


def test_a_clear_carries_no_verdict(monkeypatch):
    monkeypatch.setattr("pingerplot.monitor.ALERT_CLEAR_WINDOWS", 0)   # clear at once
    m = _monitor()
    m._evaluate_alerts(4)
    for h in m._hops:
        _record(h, [5.0] * 20, h.address)
    m._evaluate_alerts(4)
    events, _last = m.events_after(-1)
    (clear,) = [e.text for e in events if e.kind == "clear"]
    assert clear.startswith("Cleared: Hop 4 (203.0.113.10): ") and "starts in" not in clear
    m.shutdown()
