"""A TCP probe is one SYN (Windows): a refusal is reported when the RST
arrives, and a refusal is never turned into a slow "connected".

Windows resends a refused or unanswered SYN before it tells the socket:
a closed port took about 2 s to show, and a handshake completed on a
resent SYN was timed from the first, so path loss read as latency. These
run against listeners on loopback; nothing leaves this computer."""
import socket
import sys
import threading
import time

import pytest

from pingerplot import icmp, tcpudp

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows' SYN resending")

LOOPBACK = "127.0.0.1"


def _closed_port() -> int:
    s = socket.socket()
    s.bind((LOOPBACK, 0))
    port = s.getsockname()[1]
    s.close()
    return port


def test_the_option_takes_here():
    assert tcpudp.one_syn_supported()


def test_a_closed_port_is_reported_when_the_rst_arrives():
    started = time.perf_counter()
    r = tcpudp.probe(LOOPBACK, 64, 3000, "tcp", _closed_port(), LOOPBACK)
    took = time.perf_counter() - started
    assert r.status == icmp.TCP_REFUSED and r.reached and r.rtt_ms is None
    assert took < 0.5, f"a refusal on loopback took {took * 1000:.0f} ms to show (Windows' resends)"


def test_a_refusal_is_not_retried_into_a_slow_connection():
    """A listener whose queue is full refuses the SYN; Windows used to try
    again 500 ms later, and once the queue had room the probe "connected"
    in ~515 ms: a latency sample made of Windows' own wait."""
    srv = socket.socket()
    srv.bind((LOOPBACK, 0))
    srv.listen(1)
    port = srv.getsockname()[1]
    fillers = []
    try:
        for _ in range(4):
            c = socket.socket()
            c.setblocking(False)
            c.connect_ex((LOOPBACK, port))
            fillers.append(c)
        time.sleep(0.2)

        done = threading.Event()

        def make_room():
            # From 0.3 s on, take every connection as it comes: the fillers
            # resend too, and a single drain let them refill the queue
            # before the probe's own resend.
            time.sleep(0.3)
            srv.settimeout(0.05)
            while not done.is_set():
                try:
                    conn, _ = srv.accept()
                    conn.close()
                except OSError:
                    pass

        room = threading.Thread(target=make_room, daemon=True)
        room.start()
        started = time.perf_counter()
        r = tcpudp.probe(LOOPBACK, 64, 3000, "tcp", port, LOOPBACK)
        took = time.perf_counter() - started
        done.set()
        room.join(2)     # before the listener closes under its accept()
        assert r.status == icmp.TCP_REFUSED and took < 0.25, (
            f"a refused SYN came back as {icmp.status_text(r.status)} "
            f"after {took * 1000:.0f} ms")
    finally:
        for c in fillers:
            c.close()
        srv.close()


def test_an_open_port_still_connects():
    srv = socket.socket()
    srv.bind((LOOPBACK, 0))
    srv.listen(5)
    try:
        r = tcpudp.probe(LOOPBACK, 64, 3000, "tcp", srv.getsockname()[1], LOOPBACK)
        assert r.status == icmp.IP_SUCCESS and r.reached and r.rtt_ms is not None and r.rtt_ms < 500
    finally:
        srv.close()


def test_a_full_round_reports_a_refusal_at_once():
    """probe_path falls back to one probe at a time without a capture
    socket (not elevated); either way the refusal must not wait ~2 s."""
    started = time.perf_counter()
    got = tcpudp.probe_path(LOOPBACK, [64], 3000, "tcp", _closed_port(), LOOPBACK)
    assert got[64].status == icmp.TCP_REFUSED
    assert time.perf_counter() - started < 0.5
