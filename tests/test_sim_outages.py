"""The engine on a simulated path: what it reports when a destination gets
lossy, goes down, comes back, or really does move. See sim_network.py."""
from sim_network import TARGET, Sim, SimPath, router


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
