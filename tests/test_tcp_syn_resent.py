"""Linux: a TCP probe whose SYN had to be resent is a lost probe.

Linux resends an unanswered SYN after 1 s and can't be told not to
(TCP_SYNCNT is at least 1), so a handshake completed on the resend was
timed from the first SYN: path loss read as ~1,000 ms samples. A full
accept queue stands in for the lost SYN: Linux drops a SYN it has no room
for, and takes the resend once there is. Loopback only."""
import contextlib
import select
import socket
import sys
import threading
import time

import pytest

from pingerplot import icmp, tcpudp

LOOPBACK = "127.0.0.1"
linux = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux's TCP_INFO")


def _info(total_retrans: int) -> bytes:
    buf = bytearray(104)
    buf[100:104] = total_retrans.to_bytes(4, sys.byteorder)
    return bytes(buf)


def test_total_retrans_is_read_from_its_place():
    assert tcpudp._total_retrans(_info(0)) == 0
    assert tcpudp._total_retrans(_info(2)) == 2
    assert tcpudp._total_retrans(b"\x01" * 50) == 0, "a short buffer is no evidence"


def test_a_connection_on_a_resent_syn_is_lost(monkeypatch):
    monkeypatch.setattr(tcpudp, "_syn_resent", lambda sock: True)
    r = tcpudp._tcp_reach(0, 1003.0, "192.0.2.7", object())
    assert r.status == icmp.IP_REQ_TIMED_OUT and not r.reached and r.rtt_ms is None


def test_a_first_time_connection_keeps_its_time(monkeypatch):
    monkeypatch.setattr(tcpudp, "_syn_resent", lambda sock: False)
    r = tcpudp._tcp_reach(0, 12.5, "192.0.2.7", object())
    assert r.status == icmp.IP_SUCCESS and r.reached and r.rtt_ms == 12.5


@linux
def test_a_closed_port_is_reported_at_once():
    s = socket.socket()
    s.bind((LOOPBACK, 0))
    port = s.getsockname()[1]
    s.close()
    started = time.perf_counter()
    r = tcpudp.probe(LOOPBACK, 64, 3000, "tcp", port, LOOPBACK)
    assert r.status == icmp.TCP_REFUSED and time.perf_counter() - started < 0.5


@contextlib.contextmanager
def _full_queue():
    """A listener whose accept queue is full, taking connections from 0.3 s
    on: a SYN sent now is dropped, and its resend (1 s later) is answered."""
    srv = socket.socket()
    srv.bind((LOOPBACK, 0))
    srv.listen(0)
    port = srv.getsockname()[1]
    fillers, done, room = [], threading.Event(), None
    try:
        for _ in range(4):
            c = socket.socket()
            c.setblocking(False)
            c.connect_ex((LOOPBACK, port))
            fillers.append(c)
        time.sleep(0.2)

        def make_room():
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
        yield port
    finally:
        done.set()
        if room is not None:
            room.join(2)     # before the listener closes under its accept()
        for c in fillers:
            c.close()
        srv.close()


@linux
def test_the_stand_in_really_drops_the_first_syn():
    """Without this, the test below could pass because nothing was lost."""
    with _full_queue() as port:
        s = socket.socket()
        s.setblocking(False)
        started = time.perf_counter()
        s.connect_ex((LOOPBACK, port))
        _r, w, _x = select.select([], [s], [s], 3.0)
        took = time.perf_counter() - started
        try:
            assert w and s.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR) == 0
            assert took > 0.9, f"connected in {took * 1000:.0f} ms: the SYN wasn't dropped"
            assert tcpudp._syn_resent(s), "connected on a resend, and TCP_INFO doesn't say so"
        finally:
            s.close()


@linux
def test_a_dropped_syn_answered_on_the_resend_is_a_lost_probe():
    with _full_queue() as port:
        r = tcpudp.probe(LOOPBACK, 64, 3000, "tcp", port, LOOPBACK)
    assert r.status == icmp.IP_REQ_TIMED_OUT, (
        f"a SYN dropped and answered on the resend came back as "
        f"{icmp.status_text(r.status)} in {r.rtt_ms} ms")
