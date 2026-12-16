"""TCP/UDP traceroute probes (tcptraceroute-style), for paths that block or
deprioritise ICMP, or to test reachability of a specific service port.

Technique
---------
Send a normal TCP SYN (or UDP datagram) to the destination with a chosen IP TTL
through an ordinary socket — Windows lets us set ``IP_TTL`` on a normal socket
without elevation, sidestepping the rule that raw sockets may not *send* TCP.

To see the routers along the way we must capture the ICMP "TTL exceeded" errors
they send back. On Windows those errors are consumed by the network stack and
are *not* delivered to a plain raw ICMP socket, so we open a raw capture socket
with ``SIO_RCVALL`` (receive-all) and correlate each ICMP error to our probe by
the source/destination ports echoed inside it. ``SIO_RCVALL`` requires
Administrator rights. It's opened in the IP-level mode, which sees the packets
addressed to this computer and leaves the network card out of promiscuous
mode (the full mode put it in and out of promiscuous mode every round, which
security software can flag); an error is accepted only if it was addressed to
the address the probes leave from.

Reaching the destination is detected:
  * TCP  -> at the TCP layer: connect completes (SYN-ACK, port open) or is
            refused (RST, port closed). Either proves we reached the host — and
            this needs no capture socket, so TCP "final hop only" works without
            elevation.
  * UDP  -> via ICMP "port unreachable" from the destination (needs capture).
            An *open* UDP port stays silent and reads as a timeout — a known
            UDP-traceroute limitation; prefer TCP for a definitive "service up".
"""
from __future__ import annotations

import ctypes
import errno
import logging
import select
import socket
import sys
import time
from typing import Optional

from . import inet
from .icmp import (
    ERROR_INVALID_NETNAME,
    IP_DEST_HOST_UNREACHABLE,
    IP_REQ_TIMED_OUT,
    IP_SUCCESS,
    IP_TTL_EXPIRED_TRANSIT,
    TCP_REFUSED,
    PingResult,
)

# What a probe reports when an explicitly chosen source address cannot be
# bound -- the same status the Windows ICMP backend returns for it.
_NO_SOURCE = PingResult(ERROR_INVALID_NETNAME, None, None, False)

ICMP_TYPE_DEST_UNREACH = 3
ICMP_TYPE_TTL_EXCEEDED = 11
IPPROTO_ICMP = 1
_PROTO = {"tcp": socket.IPPROTO_TCP, "udp": socket.IPPROTO_UDP}
# SO_ERROR values that still prove the destination host answered at the TCP layer
_CLEAN_REACH_ERRORS = {0, errno.ECONNREFUSED, 10061}  # 10061 = WSAECONNREFUSED

DEFAULT_PORTS = {"tcp": 443, "udp": 33434}


def _set_tos(sock: socket.socket, tos: int) -> None:
    """Mark the probe with an IP ToS byte, best effort.

    Caveat worth knowing before trusting a TCP/UDP QoS test: Windows ignores
    IP_TOS on an ordinary socket unless the DisableUserTOSSetting registry
    value is cleared, and it does so *silently* -- setsockopt succeeds either
    way. ICMP mode does not have this problem, because it marks through
    IP_OPTION_INFORMATION.Tos in the IP Helper API rather than through a
    socket. So: prefer ICMP mode for DSCP work on Windows, and confirm with a
    capture before drawing conclusions from a TCP/UDP run.
    """
    if not tos:
        return
    try:
        if sock.family == socket.AF_INET6:
            # The traffic class, IPv6's ToS byte; Windows numbers it too.
            sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_TCLASS, int(tos) & 0xFF)
        else:
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_TOS, int(tos) & 0xFF)
    except (OSError, AttributeError):   # AttributeError: no IPV6_TCLASS here
        pass


def _set_hops(sock: socket.socket, ttl: int) -> None:
    """The probe's TTL, or for IPv6 its hop limit."""
    if sock.family == socket.AF_INET6:
        sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_UNICAST_HOPS, int(ttl))
    else:
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_TTL, int(ttl))


def _refused_by(responder: str) -> PingResult:
    """A box that isn't the target answered "destination unreachable" (a
    firewall refusing to forward, usually). It answers that for every probe
    that gets as far as it, whatever the TTL, so it is not the router at this
    hop: recorded as one (as it was), a path through it listed that firewall
    at every deeper hop with 0% loss while the target was unreachable. The
    probe is lost; the address says who refused, and the engine names it in
    Events."""
    return PingResult(IP_DEST_HOST_UNREACHABLE, None, responder, False)


# struct tcp_info (linux/tcp.h): eight one-byte fields, then 32-bit ones;
# tcpi_total_retrans is the 24th of those. Stable since Linux 2.6.
_TCPI_TOTAL_RETRANS = 8 + 23 * 4
_TCP_INFO = getattr(socket, "TCP_INFO", 11)


def _total_retrans(info: bytes) -> int:
    """tcpi_total_retrans from a Linux TCP_INFO buffer (0 if it's short)."""
    end = _TCPI_TOTAL_RETRANS + 4
    return int.from_bytes(info[_TCPI_TOTAL_RETRANS:end], sys.byteorder) if len(info) >= end else 0


def _syn_resent(sock: Optional[socket.socket]) -> bool:
    """Linux: whether the kernel had to resend this connection's SYN.

    Linux can't be told to send one SYN only (TCP_SYNCNT is at least 1), and
    it resends an unanswered one after its 1 s initial timeout. A handshake
    completed on the resent SYN would be timed from the first, path loss
    reading as ~1,000 ms samples, so it counts as what it is: the probe's
    SYN went unanswered. (Windows sends one SYN only; see _one_syn.) A SYN
    answered after more than 1 s is counted the same way; on a path that
    slow the probe is as good as lost."""
    if sock is None or not sys.platform.startswith("linux"):
        return False
    try:
        return _total_retrans(sock.getsockopt(socket.IPPROTO_TCP, _TCP_INFO, 104)) > 0
    except OSError:
        return False


def _tcp_reach(err: int, rtt: float, dest_ip: str,
               sock: Optional[socket.socket] = None) -> PingResult:
    """Classify a TCP probe socket's SO_ERROR. A clean result (connected, or
    refused = port closed) proves the destination answered; anything else is no
    usable reply. Always returns a definite result, so a probed TTL is never
    silently dropped from a round (the bug this replaces).

    A refused connection is its own status with no time: the host answered,
    the check failed. Without :func:`_one_syn`, Windows hands the socket the
    RST only after it has finished resending the SYN, about 2 s, and that
    was once reported as a connection: "the service is down, the box is
    fine" read as 0% loss and a 2,030 ms latency.

    ``sock`` is the probe's socket, to ask whether its SYN had to be resent
    (:func:`_syn_resent`)."""
    if err == 0:
        if _syn_resent(sock):
            return PingResult(IP_REQ_TIMED_OUT, None, None, False)
        return PingResult(IP_SUCCESS, rtt, dest_ip, True)
    if err in _CLEAN_REACH_ERRORS:
        return PingResult(TCP_REFUSED, None, dest_ip, True)
    return PingResult(IP_REQ_TIMED_OUT, None, None, False)


# SIO_TCP_INITIAL_RTO and its parameters, from mstcpip.h (Windows 8 and
# later): the first retransmission timeout of a connecting socket, and how
# many times the SYN may be resent. (UCHAR)-2 is "never resend it".
_SIO_TCP_INITIAL_RTO = 0x98000011
_NO_SYN_RETRANSMISSIONS = 0xFE
_RTO_MAX_MS = 0xFFFE              # 0xFFFF is "unspecified"
_wsa_ioctl = None                 # ws2_32.WSAIoctl, looked up on first use
_one_syn_works: Optional[bool] = None


class _InitialRto(ctypes.Structure):
    _fields_ = [("Rtt", ctypes.c_ushort), ("MaxSynRetransmissions", ctypes.c_ubyte)]


def _one_syn(sock: socket.socket, timeout_ms: int) -> bool:
    """Make a TCP probe one SYN, answered or not, on Windows. True if it took.

    By default Windows resends an unanswered SYN after about 1 s and again
    after 2 more, and answers an RST by trying again twice, 500 ms apart,
    before it tells the socket. A handshake that completed on a resent SYN
    was timed from the first, so path loss read as ~1,000 ms samples rather
    than as loss, and a closed port took ~2 s to show (measured on loopback:
    2,053 ms; with this, 0.1 ms). With no resends and the first timeout set
    to the probe's own, a lost SYN is a lost probe, the connection attempt
    ends when the probe gives up (one SYN to a black hole: WSAETIMEDOUT at
    1,502 ms for a 1,500 ms timeout), and a refusal is reported when the
    RST arrives, still as WSAECONNREFUSED (TCP_MAXRT, the older lever,
    turned it into a timeout). Must be set before connect().

    Not Windows, or a Windows without the option: False, and the socket is
    as it was."""
    global _wsa_ioctl
    if sys.platform != "win32":
        return False
    try:
        if _wsa_ioctl is None:
            from ctypes import wintypes
            f = ctypes.WinDLL("ws2_32", use_last_error=True).WSAIoctl
            f.argtypes = [ctypes.c_size_t, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                          ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
                          ctypes.c_void_p, ctypes.c_void_p]
            f.restype = ctypes.c_int
            _wsa_ioctl = f
        params = _InitialRto(max(1, min(int(timeout_ms), _RTO_MAX_MS)), _NO_SYN_RETRANSMISSIONS)
        returned = ctypes.c_ulong(0)
        rc = _wsa_ioctl(sock.fileno(), _SIO_TCP_INITIAL_RTO, ctypes.byref(params),
                        ctypes.sizeof(params), None, 0, ctypes.byref(returned), None, None)
    except (OSError, AttributeError, ValueError) as exc:
        log.debug("one-SYN option unavailable: %s", exc)
        return False
    return rc == 0


def one_syn_supported() -> bool:
    """Whether TCP probes here are one SYN each (see :func:`_one_syn`), so a
    refusal is reported at once. Asked of a socket that never connects, so
    nothing is sent; the answer is kept."""
    global _one_syn_works
    if _one_syn_works is None:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            _one_syn_works = _one_syn(s, 1000)
        finally:
            s.close()
    return _one_syn_works


def is_admin() -> bool:
    """Best-effort check for the elevation raw capture needs on Windows."""
    if sys.platform != "win32":
        return True
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def local_ip_for(dest_ip: str) -> str:
    """The source IP the OS would use to reach ``dest_ip`` (for binding the
    capture socket to the right interface), of the same IP version.

    Raises OSError when the stack has no route there. It used to answer
    "0.0.0.0", and a capture bound to that is bound to no interface, which
    SIO_RCVALL refuses: the target stopped saying it needed Administrator,
    even in a copy already running as one."""
    s = socket.socket(inet.family(dest_ip), socket.SOCK_DGRAM)
    try:
        s.connect(inet.sockaddr(dest_ip, 9))
        return inet.show(s.getsockname()[0])
    finally:
        s.close()


def source_problem(source_ip: str) -> Optional[str]:
    """Why ``source_ip`` cannot be used as a probe source, or None if it can.

    Binding a throwaway UDP socket asks the stack the real question -- "is
    this an address I hold?" -- without sending anything, and fails the same
    way for a malformed string. An IPv6 address is asked of an IPv6 socket:
    an IPv4 one turned every IPv6 address away as malformed.

    The bind succeeds for 0.0.0.0 and ::, which are every address rather
    than one: they pin no interface, and a TCP/UDP capture bound to 0.0.0.0
    is refused (the same wrong "needs Administrator" as having no route),
    so they are turned away here too.
    """
    s = None
    try:
        s = socket.socket(inet.family(source_ip), socket.SOCK_DGRAM)
        s.bind(inet.sockaddr(source_ip, 0))
        if inet.unspecified(s.getsockname()[0]):
            return "it stands for any address, not one"
    except (OSError, OverflowError, TypeError) as exc:
        return str(exc)
    finally:
        if s is not None:
            s.close()
    return None


def _bind_source(sock: socket.socket, local_ip: str, strict: bool) -> bool:
    """Bind ``sock`` to ``local_ip``. False only when that fails for an address
    the user chose (``strict``): falling back to the default route would then
    measure a different path than the one asked about. An auto-detected
    address that has gone away is allowed to fall back, as it always has."""
    try:
        sock.bind(inet.sockaddr(local_ip, 0))
    except OSError:
        return not strict
    return True


log = logging.getLogger("pingerplot.tcpudp")

# Microsoft's RCVALL_VALUE: 1 (RCVALL_ON) is every frame on the segment, the
# card in promiscuous mode; 3 is IP-level, only what the stack would accept.
# Python's socket module names the first and not the second.
RCVALL_IPLEVEL = getattr(socket, "RCVALL_IPLEVEL", 3)


def _open_capture(local_ip: str) -> socket.socket:
    """Raw socket in receive-all mode so we see ICMP errors the stack would
    otherwise swallow. Raises OSError without Administrator rights, and
    likewise on any platform that has no SIO_RCVALL."""
    if not hasattr(socket, "SIO_RCVALL"):
        # SIO_RCVALL is a Windows ioctl. Every caller guards this with
        # `except OSError`, which does not catch the AttributeError that
        # referencing it elsewhere raises -- so it would sail past
        # capture_supported() and reach _run's broad handler as an obscure
        # "Monitor error: AttributeError(...)" instead of the clear "needs
        # Administrator" message. Unreachable on Linux, where the raw socket
        # itself fails with EPROTONOSUPPORT first, but not verified on macOS,
        # which has had an ICMP backend since 1.3.0.
        raise OSError("raw ICMP capture (SIO_RCVALL) is available only on Windows")
    s = socket.socket(socket.AF_INET, socket.SOCK_RAW, socket.IPPROTO_IP)
    try:
        s.bind((local_ip, 0))
        try:
            s.ioctl(socket.SIO_RCVALL, RCVALL_IPLEVEL)  # type: ignore[attr-defined]
        except OSError as exc:
            # A stack without the IP-level mode: the full one still works,
            # and the address check in _for_us keeps others' errors out.
            log.warning("IP-level capture refused (%s); using the full receive-all mode", exc)
            s.ioctl(socket.SIO_RCVALL, socket.RCVALL_ON)  # type: ignore[attr-defined]
    except BaseException:
        s.close()
        raise
    s.setblocking(False)
    return s


def _close_capture(s: socket.socket) -> None:
    try:
        s.ioctl(socket.SIO_RCVALL, socket.RCVALL_OFF)  # type: ignore[attr-defined]
    except (OSError, AttributeError):   # AttributeError: not Windows
        pass
    try:
        s.close()
    except OSError:
        pass


def capture_supported(local_ip: str) -> bool:
    """Whether full TCP/UDP traceroute (raw ICMP capture) is available here."""
    try:
        s = _open_capture(local_ip)
    except OSError:
        return False
    _close_capture(s)
    return True


def probe(
    dest_ip: str,
    ip_ttl: int,
    timeout_ms: int,
    mode: str,
    port: int,
    local_ip: str,
    payload: bytes = b"",
    tos: int = 0,
    strict_source: bool = False,
) -> PingResult:
    """One TCP or UDP probe at the given IP TTL. ``mode`` is "tcp" or "udp".

    Without a capture socket (not elevated) TCP still detects reaching the
    destination, so TCP final-hop-only works; intermediate hops and UDP need it.

    ``strict_source`` means ``local_ip`` was chosen by the user: if it cannot
    be bound the probe reports ERROR_INVALID_NETNAME instead of quietly going
    out of whichever interface the route table picks.
    """
    timeout = max(0.05, timeout_ms / 1000.0)
    cap: Optional[socket.socket] = None
    # No capture for IPv6 (the receive-all socket here is IPv4's): a TCP
    # probe to the destination needs none, and the monitor refuses the
    # modes that do.
    if not inet.is_v6(dest_ip):
        try:
            cap = _open_capture(local_ip)
        except OSError:
            cap = None

    probe_sock = None
    try:
        fam = socket.SOCK_STREAM if mode == "tcp" else socket.SOCK_DGRAM
        probe_sock = socket.socket(inet.family(dest_ip), fam)
        _set_hops(probe_sock, ip_ttl)
        _set_tos(probe_sock, tos)
        if mode == "tcp":
            _one_syn(probe_sock, timeout_ms)
        probe_sock.setblocking(False)
        if not _bind_source(probe_sock, local_ip, strict_source):
            return _NO_SOURCE
        try:
            dest = inet.sockaddr(dest_ip, port)     # before the clock: a getaddrinfo for IPv6
        except OSError:
            return PingResult(IP_REQ_TIMED_OUT, None, None, False)

        start = time.perf_counter()
        if mode == "tcp":
            try:
                probe_sock.connect_ex(dest)
            except OSError:
                pass
        else:
            try:
                probe_sock.sendto(payload or b"\x00", dest)
            except OSError:
                pass
        src_port = probe_sock.getsockname()[1]

        deadline = start + timeout
        result = PingResult(IP_REQ_TIMED_OUT, None, None, False)
        while True:
            remaining = deadline - time.perf_counter()
            if remaining <= 0:
                break
            rlist = [cap] if cap is not None else []
            wlist = [probe_sock] if mode == "tcp" else []
            if not rlist and not wlist:
                time.sleep(min(0.05, remaining))
                continue
            try:
                r, w, x = select.select(rlist, wlist, wlist, min(0.2, remaining))
            except OSError:
                break
            # Drain the capture socket BEFORE consulting the probe socket's
            # error. When an ICMP error aborts the connect, both become ready
            # in the same wakeup — and only the captured packet carries the
            # responder's address. Taking the socket error first threw that
            # away and recorded a bare timeout, losing exactly the answer the
            # probe exists to get: *which* box is refusing to forward.
            if r:
                try:
                    data, _addr = cap.recvfrom(2048)  # type: ignore[union-attr]
                except OSError:
                    data = None
                kind = _match(data, src_port, port, dest_ip, mode, local_ip) if data else None
                if kind is not None:
                    responder = socket.inet_ntoa(data[12:16])  # source of the ICMP error
                    rtt = (time.perf_counter() - start) * 1000.0
                    if kind == "dest" and responder == dest_ip:
                        result = PingResult(IP_SUCCESS, rtt, responder, True)   # reached the target
                    elif kind == "dest":
                        result = _refused_by(responder)
                    else:
                        result = PingResult(IP_TTL_EXPIRED_TRANSIT, rtt, responder, False)
                    break
            if mode == "tcp" and (w or x):
                err = probe_sock.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
                result = _tcp_reach(err, (time.perf_counter() - start) * 1000.0, dest_ip, probe_sock)
                break
        return result
    finally:
        if probe_sock is not None:
            probe_sock.close()
        if cap is not None:
            _close_capture(cap)


def probe_path(
    dest_ip: str,
    ttls,
    timeout_ms: int,
    mode: str,
    port: int,
    local_ip: str,
    payload: bytes = b"",
    tos: int = 0,
    strict_source: bool = False,
) -> dict:
    """Probe all ``ttls`` in one round in parallel, sharing a single capture
    socket — so a round costs ~one timeout instead of the sum (much faster on
    paths with silent hops). Returns ``{ttl: PingResult}``. Falls back to serial
    single probes if the capture socket can't be opened (e.g. not elevated).
    ``strict_source`` as for :func:`probe`."""
    ttls = list(ttls)
    try:
        cap = _open_capture(local_ip)
    except OSError:
        return {ttl: probe(dest_ip, ttl, timeout_ms, mode, port, local_ip, payload, tos,
                           strict_source)
                for ttl in ttls}

    timeout = max(0.05, timeout_ms / 1000.0)
    senders: dict = {}   # ttl -> [sock_or_None, start_time]
    key_ttl: dict = {}   # each hop's own socket's source port -> ttl
    results: dict = {}

    def settle(ttl: int, result: PingResult) -> None:
        # Close the hop's socket the moment its answer is in. Where _one_syn
        # doesn't take, Windows keeps resending the SYN of a connecting
        # socket (+1 s, +3 s) whatever the router said, and one silent hop
        # holds the round open to the timeout: with every socket left to the
        # end, most hops went out two or three times and the routers
        # answered each copy.
        results[ttl] = result
        pending.discard(ttl)
        sock = senders[ttl][0]
        if sock is not None:
            senders[ttl][0] = None
            try:
                sock.close()
            except OSError:
                pass

    try:
        for ttl in ttls:
            if mode == "tcp":
                s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                s.setsockopt(socket.IPPROTO_IP, socket.IP_TTL, int(ttl))
                _set_tos(s, tos)
                _one_syn(s, timeout_ms)
                s.setblocking(False)
                if not _bind_source(s, local_ip, strict_source):
                    s.close()
                    results[ttl] = _NO_SOURCE
                    continue
                key = s.getsockname()[1]
                start = time.perf_counter()
                try:
                    s.connect_ex((dest_ip, port))
                except OSError:
                    pass
                senders[ttl] = [s, start]
            else:
                # udp: like TCP, every hop goes to the port that was set, from
                # its own socket, and the reply is matched on that socket's
                # source port. Hop N used to go to port+N-1 (classic
                # traceroute's walk): the first trace (probe()) used the port
                # set and every round after it a different one, so a firewall
                # passing only that port let the trace through and dropped the
                # rounds, and a forged reply needed only a predictable
                # destination port (2026-11 review).
                s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                s.setsockopt(socket.IPPROTO_IP, socket.IP_TTL, int(ttl))
                _set_tos(s, tos)
                # Bound like the TCP sockets: an unbound datagram leaves from
                # whatever interface the route table picks, which is not the
                # path a pinned source asked about.
                if not _bind_source(s, local_ip, strict_source):
                    s.close()
                    results[ttl] = _NO_SOURCE
                    continue
                start = time.perf_counter()
                try:
                    s.sendto(payload or b"\x00", (dest_ip, port))
                    key = s.getsockname()[1]
                except OSError:
                    key = 0          # it never left: the hop times out
                # Kept open until its answer is in (settle) or the round ends:
                # closed, its source port could be handed to the next hop's
                # socket, and two hops would share a key.
                senders[ttl] = [s, start]
                if not key:
                    continue
            key_ttl[key] = ttl

        pending = set(ttls) - set(results)   # minus any refused at bind
        deadline = time.perf_counter() + timeout
        while pending and time.perf_counter() < deadline:
            # A UDP socket is always writable: in the list it would wake
            # select() at once, every time, for the whole round.
            wlist = [senders[t][0] for t in pending
                     if senders[t][0] is not None] if mode == "tcp" else []
            remaining = min(0.2, max(0.0, deadline - time.perf_counter()))
            try:
                r, w, x = select.select([cap], wlist, wlist, remaining)
            except OSError:
                break
            now = time.perf_counter()
            # Drain the capture socket first. An ICMP error that aborts a
            # connect makes both ready in the same wakeup, and only the
            # captured packet names the responder — reading the socket error
            # first would resolve that TTL as a bare timeout and the `not in
            # pending` guard below would then discard the router's identity.
            if cap in r:
                # Bounded by the round's deadline too: the capture socket sees
                # every IP packet on the interface, and on a busy one it may
                # never run dry (2026-11 review).
                while time.perf_counter() < deadline:
                    try:
                        data, _ = cap.recvfrom(2048)
                    except (BlockingIOError, OSError):
                        break
                    parsed = _parse(data) if _for_us(data, local_ip) else None
                    if parsed is None:
                        continue
                    kind, proto, sp, dp, odst = parsed
                    # Require the error to echo OUR target — a receive-all socket
                    # sees every host's ICMP, and other monitors may share a port.
                    if proto != _PROTO[mode] or odst != dest_ip:
                        continue
                    ttl = key_ttl.get(sp) if dp == port else None
                    if ttl is None or ttl not in pending:
                        continue
                    responder = socket.inet_ntoa(data[12:16])
                    rtt = (now - senders[ttl][1]) * 1000.0
                    if kind == "dest" and responder == dest_ip:
                        settle(ttl, PingResult(IP_SUCCESS, rtt, responder, True))
                    elif kind == "dest":
                        settle(ttl, _refused_by(responder))
                    else:
                        settle(ttl, PingResult(IP_TTL_EXPIRED_TRANSIT, rtt, responder, False))
            if mode == "tcp" and (w or x):
                for ttl in list(pending):
                    s = senders[ttl][0]
                    if s in w or s in x:
                        err = s.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
                        settle(ttl, _tcp_reach(err, (now - senders[ttl][1]) * 1000.0, dest_ip, s))
        for ttl in pending:
            results[ttl] = PingResult(IP_REQ_TIMED_OUT, None, None, False)
        return results
    finally:
        for ttl in ttls:
            sock = senders.get(ttl, [None])[0]
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
        _close_capture(cap)


def _parse(packet: bytes):
    """Parse an ICMP error datagram from the capture socket. Returns
    ``(kind, orig_proto, orig_src_port, orig_dst_port, orig_dst_ip)`` or None,
    where kind is "ttl" (TTL exceeded) or "dest" (destination unreachable). The
    echoed original *destination IP* lets a caller confirm the error pertains to
    its own probe — essential when a receive-all socket sees every host's ICMP
    (and several monitors run at once)."""
    if len(packet) < 28:
        return None
    if packet[9] != IPPROTO_ICMP:  # outer IP protocol must be ICMP
        return None
    ihl = (packet[0] & 0x0F) * 4
    icmp = packet[ihl:]
    if len(icmp) < 8:
        return None
    itype = icmp[0]
    if itype not in (ICMP_TYPE_TTL_EXCEEDED, ICMP_TYPE_DEST_UNREACH):
        return None
    orig = icmp[8:]  # the original IP packet that triggered the error
    if len(orig) < 20:
        return None
    orig_ihl = (orig[0] & 0x0F) * 4
    trans = orig[orig_ihl:]
    if len(trans) < 4:
        return None
    kind = "ttl" if itype == ICMP_TYPE_TTL_EXCEEDED else "dest"
    return (kind, orig[9], int.from_bytes(trans[0:2], "big"),
            int.from_bytes(trans[2:4], "big"), socket.inet_ntoa(orig[16:20]))


def _for_us(packet: bytes, local_ip: Optional[str]) -> bool:
    """Whether ``packet`` was addressed to ``local_ip``, the address the probes
    leave from (not known: any)."""
    if not local_ip or local_ip == "0.0.0.0":
        return True
    try:
        return len(packet) >= 20 and packet[16:20] == socket.inet_aton(local_ip)
    except OSError:
        return True


def _match(packet: bytes, src_port: int, dst_port: int, dest_ip: str, mode: str,
           local_ip: Optional[str] = None) -> Optional[str]:
    """If ``packet`` is the ICMP error for *our* single probe (addressed to
    ``local_ip``, matching ports, protocol, and the original destination IP),
    return "ttl"/"dest"; else None."""
    if not _for_us(packet, local_ip):
        return None
    parsed = _parse(packet)
    if parsed is None:
        return None
    kind, proto, sp, dp, odst = parsed
    if proto != _PROTO[mode] or sp != src_port or dp != dst_port or odst != dest_ip:
        return None
    return kind
