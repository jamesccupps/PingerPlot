"""A probe's sample, CSV row and history row carry the time it was sent.

A round's results are applied together, after the slowest hop's reply or its
timeout, and each was stamped then: up to a full reply timeout late (1 s in
ICMP whenever any hop is silent, which is most real paths; 3 s in TCP), written
to the millisecond. Lining a spike up against a packet capture or another log
was off by that much.
"""
import csv
import time

from pingerplot import icmp
from pingerplot.monitor import Monitor

TARGET = "203.0.113.9"
SLOW = 0.3          # the reply timeout a silent hop makes the round wait out


def _monitor(tmp_path=None):
    m = Monitor()
    m.target_input = m.target_ip = TARGET
    m.running, m._generation, m.resolve_names = True, 1, False
    if tmp_path is not None:
        m.log_path = str(tmp_path / "probe.csv")
        m._open_log()

    def gather(lo, hi, gen=None):
        time.sleep(SLOW)
        return {t: icmp.PingResult(icmp.IP_SUCCESS, 5.0, TARGET, True) if t == hi else
                icmp.PingResult(icmp.IP_TTL_EXPIRED_TRANSIT, 2.0, f"198.51.100.{t}", False)
                for t in range(lo, hi + 1)}
    m._gather_range = gather
    for ttl in (1, 2, 3):
        m._ensure_hop(ttl)
    return m


def test_samples_are_stamped_when_the_round_was_sent(tmp_path):
    m = _monitor(tmp_path)
    before = time.time()
    m._probe_round(3, 1)
    m._close_log()
    stamps = {hop.samples[-1].t for hop in m._hops}
    assert len(stamps) == 1, "one round, one send time"
    (t,) = stamps
    assert before <= t < before + SLOW / 2, f"stamped {t - before:.3f} s after the round began"
    rows = list(csv.DictReader(open(tmp_path / "probe.csv", encoding="utf-8")))
    assert {float(r["epoch"]) for r in rows} == {round(t, 3)}


def test_the_history_gets_the_same_time():
    m = _monitor()
    seen = []

    class Recorder:
        problem = ""

        def probe(self, handle, t, *rest):
            seen.append(t)

        def name(self, *a):
            pass
    m.recorder = Recorder()
    before = time.time()
    m._probe_round(3, 1)
    assert len(seen) == 3 and all(before <= t < before + SLOW / 2 for t in seen)
