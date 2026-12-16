"""When this computer's own network is down (sleep, wake, a Wi-Fi drop), every
probe of every target fails here, and it read as loss on all of them: a loss
alert each, with its sound, notification and webhook. A round whose probes
couldn't leave this computer is now held: one event, no alerts, no samples,
until something on the path answers again."""
from pingerplot import icmp
from sim_network import TARGET, Sim, SimPath, router

HERE = "192.0.2.5"          # this computer's address, in the tests that need one


def _healthy(**options):
    path = SimPath(5)
    opts = dict(alert_loss_pct=20.0, alert_window=20)
    opts.update(options)
    return path, Sim(path, **opts).rounds(30)


def _wifi_drops(path):
    """What the Windows ICMP backend returns with no network: no reply, and
    a status only the local stack gives."""
    path.cut_off, path.routed = icmp.IP_GENERAL_FAILURE, False


def _wifi_back(path):
    path.cut_off, path.routed = None, True


def _sent(sim):
    hops, *_ = sim.m.snapshot()
    return [h.sent for h in hops]


def test_a_wifi_drop_is_one_event_not_an_alert():
    path, sim = _healthy()
    before = _sent(sim)
    _wifi_drops(path)
    sim.rounds(60)
    assert not sim.alerting() and sim.events("alert") == []
    (down,) = sim.events("warn")
    assert down == (f"This computer's network is down (general failure). "
                    f"Alerts for {TARGET} are held until it's back.")
    assert _sent(sim) == before, "the held rounds are not samples"
    assert "this computer's network is down" in sim.m._monitor_status(sim.route_len)
    _wifi_back(path)
    sim.rounds(60)
    assert sim.events("info", "This computer's network is back (it was down for")
    assert sim.events("alert") == [] and sim.events("route") == []
    hops, *_ = sim.m.snapshot()
    assert hops[-1].loss_pct == 0.0 and sim.route_len == 5


def test_the_destination_is_not_searched_for_while_this_computer_is_cut_off():
    path, sim = _healthy()
    _wifi_drops(path)
    path.sent.clear()
    sim.rounds(50)
    assert set(path.sent) == {1, 2, 3, 4, 5}, "only the rounds' own probes"
    assert sim.m._unreached == 0


def test_an_alert_raised_before_is_held_as_it_was():
    path, sim = _healthy()
    path.down = True
    sim.rounds(6)
    (raised,) = sim.m.active_alerts()
    _wifi_drops(path)
    sim.rounds(200)                 # long enough to clear it, were these clean rounds
    assert sim.m.active_alerts() == [raised] and sim.events("clear") == []
    _wifi_back(path)
    sim.rounds(5)                   # still down: the alert is still right
    assert sim.alerting() and len(sim.events("alert")) == 1


def test_tcp_says_nothing_but_the_route_table_does():
    """A failed TCP connect is a timeout: no status tells it from loss. The
    route table having no route to the target does, and sends nothing."""
    path, sim = _healthy(packet_type="tcp", port=443)
    path.cut_off, path.routed = icmp.IP_REQ_TIMED_OUT, False
    sim.rounds(40)
    assert not sim.alerting()
    (down,) = sim.events("warn")
    assert down.startswith(f"This computer's network is down (no route to {TARGET}: simulated)")
    _wifi_back(path)
    sim.rounds(3)
    assert sim.events("info", "This computer's network is back")


def test_a_failed_arp_for_the_gateway_is_this_computer_saying_so():
    """The link is up and the gateway doesn't answer ARP: the stack answers
    "host unreachable" itself, from this computer's own address. That is
    not a router to name in Events."""
    path, sim = _healthy(_local_ip=HERE)
    path.cut_off, path.cut_off_by = icmp.IP_DEST_HOST_UNREACHABLE, HERE
    sim.rounds(40)
    assert not sim.alerting()
    assert sim.events("warn") == [f"This computer's network is down (this computer reports host "
                                  f"unreachable). Alerts for {TARGET} are held until it's back."]


def test_timeouts_with_a_route_are_loss_as_before():
    """A plain timeout may have left this computer and been lost anywhere:
    nothing answering from hop 1 on, with a route, is an outage to alert on."""
    path = SimPath(5, silent={1, 2, 3, 4})
    sim = Sim(path, alert_loss_pct=20.0, alert_window=20).rounds(30)
    path.down = True
    sim.rounds(6)
    assert sim.alerting()
    assert not [e for e in sim.events("warn") if "This computer" in e]


def test_a_gateway_without_a_route_onward_is_not_this_computer():
    path, sim = _healthy()
    path.cut_off, path.cut_off_by = icmp.IP_DEST_NET_UNREACHABLE, router(1)
    sim.rounds(6)
    assert sim.alerting()
    assert not [e for e in sim.events("warn") if "This computer" in e]


def test_the_hold_ends_when_hop_one_answers_not_when_the_errors_stop():
    """Back from sleep, the adapter is up before DHCP or ARP is done: a round
    or two of plain timeouts still isn't the path's loss."""
    path, sim = _healthy()
    before = _sent(sim)
    _wifi_drops(path)
    sim.rounds(5)
    path.cut_off, path.routed = icmp.IP_REQ_TIMED_OUT, True
    sim.rounds(3)
    assert _sent(sim) == before and sim.events("info") == []
    _wifi_back(path)
    sim.rounds(1)
    assert len(sim.events("info", "This computer's network is back")) == 1
    assert _sent(sim) == [n + 1 for n in before]


def test_a_destination_only_target_is_not_held_for_ever():
    """With one probe a round, only the destination can answer. If it's down
    when the network comes back, the hold lets go after an alert window of
    rounds that left this computer, and its outage alerts."""
    path = SimPath(1)
    sim = Sim(path, final_hop_only=True, alert_loss_pct=20.0, alert_window=20).rounds(30)
    _wifi_drops(path)
    sim.rounds(10)
    assert sim.events("warn", "This computer's network is down")
    path.cut_off, path.routed, path.down = icmp.IP_REQ_TIMED_OUT, True, True
    sim.rounds(19)
    assert not sim.alerting() and sim.events("info") == []
    sim.rounds(6)
    assert sim.events("info") == [f"This computer's network is back (it was down for 0 s); "
                                  f"nothing on the path to {TARGET} has answered since"]
    assert sim.alerting()


class _Recorder:
    def __init__(self):
        self.probes, self.events = [], []

    def probe(self, handle, t, rnd, ttl, address, rtt, status):
        self.probes.append(status)

    def event(self, handle, t, kind, text):
        self.events.append(kind)

    def route(self, handle, t, route):
        pass


def test_held_rounds_are_in_the_probe_log_and_not_the_history(tmp_path):
    path, sim = _healthy()
    rec = sim.m.recorder = _Recorder()
    sim.m.log_path = str(tmp_path / "probe.csv")
    sim.m._open_log()
    _wifi_drops(path)
    sim.rounds(3)
    _wifi_back(path)
    sim.rounds(1)
    sim.m._close_log()
    rows = (tmp_path / "probe.csv").read_text(encoding="utf-8").splitlines()[1:]
    statuses = [int(r.rsplit(",", 1)[1]) for r in rows]
    assert statuses.count(icmp.IP_GENERAL_FAILURE) == 15 and len(statuses) == 20
    assert icmp.IP_GENERAL_FAILURE not in rec.probes and len(rec.probes) == 5
    assert rec.events == ["warn", "info"]


def test_what_counts_as_failing_here():
    def r(status, address=None):
        return icmp.PingResult(status, None, address, False)
    for status in (icmp.IP_GENERAL_FAILURE, icmp.ERROR_NETWORK_UNREACHABLE,
                   icmp.ERROR_HOST_UNREACHABLE, icmp.ERROR_INVALID_NETNAME,
                   icmp.IP_DEST_NET_UNREACHABLE, icmp.IP_HW_ERROR):
        assert icmp.failed_here(r(status)), status
    assert not icmp.failed_here(r(icmp.IP_REQ_TIMED_OUT)), "a timeout may have left"
    assert not icmp.failed_here(r(icmp.IP_DEST_HOST_UNREACHABLE, router(3))), "a router said so"
    assert icmp.status_text(icmp.ERROR_NETWORK_UNREACHABLE) == "no route to the network"
