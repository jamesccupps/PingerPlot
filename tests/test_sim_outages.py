"""The engine on a simulated path: what it reports when a destination gets
lossy, goes down, comes back, or really does move. See sim_network.py."""
from pingerplot import icmp
from sim_network import TARGET, Sim, SimPath, router, timeout


def test_a_steady_path_reports_nothing():
    sim = Sim(SimPath(6)).rounds(200)
    assert sim.route_len == 6 and set(sim.lengths) == {6}
    assert sim.events() == []
    assert sim.m.reached_target and not sim.alerting()


def test_a_destination_that_moves_closer_is_followed():
    path = SimPath(6)
    sim = Sim(path).rounds(10)
    path.distance = 4
    sim.rounds(3)
    assert sim.route_len == 4
    assert sim.events("route", "Route shortened 6 -> 4")


def test_a_destination_that_moves_farther_is_followed():
    # The new hop is a router that answers, so TTL 6 now gets "TTL exceeded"
    # from it: the destination is certainly farther away than it was.
    path = SimPath(6)
    sim = Sim(path).rounds(10)
    path.distance = 7
    sim.rounds(5)
    assert sim.route_len == 7
    assert sim.events("route", "Route lengthened 6 -> 7")
    hops, *_ = sim.m.snapshot()
    assert hops[5].address == router(6) and hops[6].address == TARGET


def test_a_sustained_loss_alert_is_raised_and_cleared():
    path = SimPath(5)
    sim = Sim(path, alert_loss_pct=20.0, alert_window=20).rounds(30)
    path.down = True
    sim.rounds(6)
    assert sim.alerting() and len(sim.events("alert")) == 1
    path.down = False
    sim.rounds(80)
    assert not sim.alerting() and len(sim.events("clear")) == 1


def test_the_loss_alert_outlasts_the_sample_window():
    # A hop keeps 600 samples. Once every one of them was a lost probe, the
    # alert cleared itself and sent "recovered" with the target still down.
    path = SimPath(5)
    sim = Sim(path, alert_loss_pct=20.0, alert_window=20).rounds(30)
    path.down = True
    sim.rounds(700)
    assert sim.alerting(), sim.events()[-3:]
    assert sim.events("clear") == []


def test_a_destination_that_never_answered_still_gets_no_alert():
    # The rule the flag exists for: a target that ignores pings must not
    # alarm, however long it is watched.
    path = SimPath(5)
    path.down = True
    sim = Sim(path, alert_loss_pct=20.0, alert_window=20).rounds(700)
    assert not sim.m.reached_target and sim.events("alert") == []


def test_an_alert_holds_until_the_path_has_stayed_healthy():
    # Raised and cleared on one threshold, a path at about that loss rate
    # was an alert every few probes. It now clears after two windows of
    # rounds on the good side, and says "recovering" until then.
    path = SimPath(5)
    sim = Sim(path, alert_loss_pct=20.0, alert_window=20).rounds(30)
    path.down = True
    sim.rounds(6)
    path.down = False
    sim.rounds(30)                      # the window is clean again...
    assert sim.alerting(), "...but one clean window is not a recovery yet"
    assert sim.m.active_alerts()[0].endswith("0% packet loss over last 20 probes (recovering)")
    sim.rounds(40)
    assert not sim.alerting()
    (cleared,) = sim.events("clear")
    assert cleared.endswith("0% packet loss over last 20 probes") and "recovering" not in cleared


def test_a_relapse_while_recovering_is_the_same_alert():
    path = SimPath(5)
    sim = Sim(path, alert_loss_pct=20.0, alert_window=20).rounds(30)
    path.down = True
    sim.rounds(6)
    path.down = False
    sim.rounds(30)
    path.down = True
    sim.rounds(6)
    path.down = False
    sim.rounds(80)
    assert len(sim.events("alert")) == 1 and len(sim.events("clear")) == 1


def test_loss_hovering_at_the_threshold_is_not_an_alert_a_minute():
    # An hour (1440 rounds at 2.5 s) at a true 20% loss against a 20%
    # threshold: 48 alerts before. A handful is what 20 probes can honestly
    # tell apart.
    # Destination only, so this is the alert rule alone and not the route search.
    for seed in (1, 2, 3):
        sim = Sim(SimPath(5, loss=0.20, seed=seed), final_hop_only=True,
                  alert_loss_pct=20.0, alert_window=20).rounds(1440)
        assert len(sim.events("alert")) <= 8, (seed, len(sim.events("alert")))


def test_a_lossy_destination_is_not_reported_as_moving():
    # The route never changes here. A destination answers any TTL at or past
    # its distance, so the search past the end "found" it farther away
    # whenever its own probe had been lost: 28 false "Route lengthened" an
    # hour at 30% loss, each followed by "shortened".
    for loss in (0.10, 0.20, 0.30):
        for seed in (1, 2, 3):
            sim = Sim(SimPath(5, loss=loss, seed=seed), alert_loss_pct=20.0).rounds(1440)
            assert set(sim.lengths) == {5}, (loss, seed)
            assert sim.events("route") == [], (loss, seed, sim.events("route")[:2])
            assert sim.events("clear", "route changed") == []


def test_an_outage_that_ends_is_not_a_route_change():
    # It comes back between the round's own probe and the search: the search
    # asks its old distance too, and finds it there.
    path = SimPath(6)
    sim = Sim(path).rounds(10)
    path.down = True
    sim.rounds(5)
    real = path.probe

    def back_after_the_round(ttl):          # down for TTL 1..6, back for the search
        path.down = path.sent[6] % 2 == 0   # the search's probe at 6 is the second one
        return real(ttl)
    path.probe = back_after_the_round
    path.attach(sim.m)
    sim.rounds(1)
    path.probe, path.down = real, False
    path.attach(sim.m)
    sim.rounds(5)
    assert set(sim.lengths) == {6} and sim.events("route") == []


def test_a_silent_hop_added_before_the_destination_is_found():
    # The new hop never answers, so there is no router to prove the move:
    # it takes three searches in a row that agree.
    path = SimPath(6)
    sim = Sim(path).rounds(10)
    path.distance, path.silent = 7, {6}
    sim.rounds(4)
    assert sim.route_len == 6, "one or two searches are not enough to say it moved"
    sim.rounds(1)
    assert sim.route_len == 7 and sim.events("route", "Route lengthened 6 -> 7")
    sim.rounds(20)
    assert set(sim.lengths[-20:]) == {7}


def test_a_destination_many_hops_farther_is_found_in_one_search():
    path = SimPath(6)
    sim = Sim(path).rounds(10)
    path.distance = 20                      # used to take a second wave
    sim.rounds(3)
    assert sim.route_len == 20


def test_a_down_destination_is_searched_for_less_and_less():
    # Every round of an outage used to probe every TTL past the destination
    # as well: 2.5 times the probes, for as long as it lasted.
    path = SimPath(5)
    sim = Sim(path).rounds(10)
    path.down = True
    path.sent.clear()
    sim.rounds(600)                         # 25 minutes at the default interval
    in_rounds = 600 * 5
    searching = sum(path.sent.values()) - in_rounds
    # Searches after 3, 6, 12, 24 and 48 missed rounds, then every 48: 16 of
    # them, each TTL 5 to 30.
    assert searching == 16 * 26, searching
    assert searching < 0.15 * in_rounds


def test_a_destination_that_comes_back_farther_away_is_found_within_the_gap():
    path = SimPath(5)
    sim = Sim(path).rounds(10)
    path.down = True
    sim.rounds(200)
    path.down, path.distance = False, 8     # back, behind three more routers
    sim.rounds(3)                           # a router answers at TTL 5: search now
    assert sim.route_len == 8, sim.events()[-3:]


def test_a_target_that_was_down_at_the_start_is_seen_to_come_back():
    # The first trace ends at the last router that answers, and the rounds
    # went no farther: 500 rounds after it recovered at hop 12, hops 1 to 8
    # were still all that was probed.
    path = SimPath(12, silent={9, 10, 11})
    path.down = True
    sim = Sim(path, alert_loss_pct=20.0, alert_window=20)
    assert sim.route_len == 8 and not sim.m.reached_target
    sim.rounds(20)
    path.down = False
    sim.rounds(30)                          # the next search is at 24 missed rounds
    assert sim.m.reached_target and sim.route_len == 12
    assert sim.events("info", f"{TARGET} is answering now, at hop 12")
    assert sim.events("route") == []
    path.down = True                        # and from here its alerts work
    sim.rounds(10)
    assert sim.alerting()


def test_a_target_that_ignores_pings_costs_little_to_keep_looking_for():
    path = SimPath(12)
    path.down = True
    sim = Sim(path)
    path.sent.clear()
    sim.rounds(600)
    in_rounds = 600 * 11
    assert sum(path.sent.values()) - in_rounds == 16 * 19      # 16 searches of TTL 12 to 30
    assert not sim.m.reached_target and sim.events() == []


def test_first_contact_does_not_overshoot_when_a_nearer_reply_is_lost():
    path = SimPath(12, silent={9, 10, 11})
    path.down = True
    sim = Sim(path).rounds(2)
    path.down = False
    real, lost = path.probe, [12]           # the first probe at TTL 12 after it is back is lost

    def lose_one(ttl):
        if ttl in lost:
            lost.remove(ttl)
            path.sent[ttl] += 1
            return timeout()
        return real(ttl)
    path.probe = lose_one
    path.attach(sim.m)
    sim.rounds(1)                           # the third missed round: the search runs
    assert sim.route_len == 12, sim.events()


def test_a_router_reporting_unreachable_is_not_the_destination_moving():
    # The destination dies and the router before it answers "host
    # unreachable" for it. That used to relabel the destination's row with
    # the router, log "Route changed at hop 5", and make the loss alert wait
    # for a whole new window: it fired at round 20, not round 4.
    path = SimPath(5)
    sim = Sim(path, alert_loss_pct=20.0, alert_window=20).rounds(30)
    path.down, path.unreachable_from = True, 4
    sim.rounds(4)
    assert sim.alerting(), "the alert waited"
    sim.rounds(30)
    hops, *_ = sim.m.snapshot()
    assert hops[4].address == TARGET
    assert sim.events("route") == []
    assert sim.events("warn") == [f"{router(4)} reports that {TARGET} can't be reached (host unreachable)"]
    path.down = False                       # back: the next time is told again
    sim.rounds(5)
    path.down = True
    sim.rounds(5)
    assert len(sim.events("warn")) == 2


def test_a_trace_ends_at_a_router_that_reports_unreachable():
    # It answers that for every deeper TTL, so the trace listed it at each
    # of them: 30 hops, 28 of them the same router.
    path = SimPath(12)
    path.down, path.unreachable_from = True, 3
    sim = Sim(path)
    assert sim.route_len == 3
    hops, *_ = sim.m.snapshot()
    assert [h.address for h in hops] == [router(1), router(2), router(3)]
    assert sim.events("warn") == [f"{router(3)} reports that {TARGET} can't be reached (host unreachable)"]
    assert max(path.sent) == 8, "the trace stopped at the first wave with an unreachable"


def _refusing(path):
    """The destination answers, and refuses the TCP connection: port closed."""
    real = path.probe

    def probe(ttl):
        r = real(ttl)
        return icmp.PingResult(icmp.TCP_REFUSED, None, path.target, True) if r.reached else r
    path.probe = probe
    return real


def test_a_closed_port_is_a_failed_check_from_a_host_that_answers():
    # "The service is down, the box is fine" read as 0% loss and 2,030 ms:
    # the time Windows takes to report the refusal, recorded as a round trip.
    path = SimPath(4)
    sim = Sim(path, packet_type="tcp", port=443, alert_loss_pct=20.0, alert_window=20).rounds(30)
    real = _refusing(path)
    path.attach(sim.m)
    sim.rounds(6)
    hops, *_ = sim.m.snapshot()
    assert hops[3].address == TARGET, "the host still answers: its row keeps its address"
    assert hops[3].current is None and hops[3].worst == 20.0, "no 2-second 'latency' in the numbers"
    assert sim.route_len == 4 and sim.events("route") == []
    assert sim.events("warn") == [f"Port 443 on {TARGET} is closed: the host answers and refuses the connection"]
    (alert,) = sim.events("alert")
    assert "packet loss over last 20 probes (port 443 is closed: the host refuses the connection)" in alert
    path.probe = real
    path.attach(sim.m)
    sim.rounds(3)
    assert sim.events("info") == [f"Port 443 on {TARGET} accepts connections again"]


def test_a_port_closed_from_the_start_still_alerts():
    # It has never completed a connection, but the host answers every probe:
    # that is not a target that ignores us.
    path = SimPath(1)
    _refusing(path)
    sim = Sim(path, packet_type="tcp", port=443, final_hop_only=True,
              alert_loss_pct=20.0, alert_window=20).rounds(25)
    assert sim.m.reached_target and sim.alerting()
    assert len(sim.events("warn")) == 1
