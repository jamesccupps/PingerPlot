"""ICMP echo via the Windows IP Helper API (iphlpapi.dll).

Uses ``IcmpCreateFile`` / ``IcmpSendEcho`` so no administrator privileges,
raw sockets, or Npcap are needed. The TTL field of ``IP_OPTION_INFORMATION``
lets us probe individual hops: a router that drops the packet for TTL expiry
answers with an ICMP "TTL exceeded in transit" message, and IcmpSendEcho
surfaces that as status ``IP_TTL_EXPIRED_TRANSIT`` with the router's address.
That is exactly the primitive a traceroute needs.

IPv6 goes through ``Icmp6CreateFile`` / ``Icmp6SendEcho2`` the same way: the
hop limit is ``IP_OPTION_INFORMATION.Ttl``, and a router's "hop limit
exceeded" is IP_HOP_LIMIT_EXCEEDED, the same number as IP_TTL_EXPIRED_TRANSIT,
with its address. :func:`ping` picks the API from the address it's given.
Status, as of writing: the reply layout, a source address, one the machine
lacks and no route were checked live (to ::1, and to documentation space
with no IPv6 route); a router's answers were not, for want of an IPv6 path,
and are decoded from buffers laid out as the API documents them.

The IPv4 address round-trips below assume a little-endian host (x86/x64),
which is every Windows machine this targets.
"""
from __future__ import annotations

import ctypes
import socket
import struct
import sys
from ctypes import wintypes
from dataclasses import dataclass
from typing import Optional

from . import inet

# --- ICMP status codes (subset of the IP_STATUS_BASE range) ----------------
IP_SUCCESS = 0
IP_BUF_TOO_SMALL = 11001
IP_DEST_NET_UNREACHABLE = 11002
IP_DEST_HOST_UNREACHABLE = 11003
IP_DEST_PROT_UNREACHABLE = 11004
IP_DEST_PORT_UNREACHABLE = 11005
IP_NO_RESOURCES = 11006
IP_BAD_OPTION = 11007
IP_HW_ERROR = 11008
IP_PACKET_TOO_BIG = 11009
IP_REQ_TIMED_OUT = 11010
IP_BAD_ROUTE = 11012
IP_TTL_EXPIRED_TRANSIT = 11013
IP_TTL_EXPIRED_REASSEM = 11014
IP_GENERAL_FAILURE = 11050
# Not an IP_STATUS: a Win32 error IcmpSendEcho2Ex returns when SourceAddress is
# not an address this machine holds. Worth naming, because "status 1214" tells
# an operator nothing and the cause is a one-line fix.
ERROR_INVALID_NETNAME = 1214
# A TCP probe the destination refused: the host answered, its port is closed.
# Winsock's own number for it (WSAECONNREFUSED), which no IP_STATUS code uses.
TCP_REFUSED = 10061
# Win32 errors IcmpSendEcho can leave in GetLastError when the stack has no
# route for the probe (ping.exe prints "transmit failed. Error code 1231").
ERROR_NETWORK_UNREACHABLE = 1231
ERROR_HOST_UNREACHABLE = 1232
# Not an IP_STATUS: ICMPv6's "communication administratively prohibited" (a
# filter refused the packet). The IPv6 API reports it as 11004 (ipexport.h's
# IP_DEST_PROHIBITED), the number IPv4 uses for "protocol unreachable", so it
# gets a number of its own here and says what happened. 11100 because nothing
# else has it: ipexport.h (SDK 10.0.26100) defines 11000-11034, 11040-11045,
# 11050 (MAX_IP_STATUS) and 11255 (IP_PENDING), and winerror.h's Winsock codes
# in this range stop at 11033. 11019, used before, is IP_ADDR_DELETED.
ADMIN_PROHIBITED = 11100
# IPv6-only statuses from ipexport.h, mapped by _status6 onto the shared ones.
IP_PARAMETER_PROBLEM = 11015
IP_DEST_UNREACHABLE = 11040
IP_BAD_HEADER = 11042
IP_UNRECOGNIZED_NEXT_HEADER = 11043
IP_DEST_SCOPE_MISMATCH = 11045

_STATUS_TEXT = {
    IP_SUCCESS: "ok",
    IP_DEST_NET_UNREACHABLE: "net unreachable",
    IP_DEST_HOST_UNREACHABLE: "host unreachable",
    IP_DEST_PROT_UNREACHABLE: "protocol unreachable",
    IP_DEST_PORT_UNREACHABLE: "port unreachable",
    IP_NO_RESOURCES: "no resources",
    IP_BAD_OPTION: "bad option",
    IP_HW_ERROR: "hardware error",
    IP_PACKET_TOO_BIG: "packet too big",
    IP_REQ_TIMED_OUT: "timed out",
    IP_BAD_ROUTE: "bad route",
    IP_TTL_EXPIRED_TRANSIT: "ttl expired (hop)",
    IP_TTL_EXPIRED_REASSEM: "ttl expired (reassembly)",
    IP_GENERAL_FAILURE: "general failure",
    ERROR_INVALID_NETNAME: "source address is not on this machine",
    TCP_REFUSED: "port closed (connection refused)",
    ERROR_NETWORK_UNREACHABLE: "no route to the network",
    ERROR_HOST_UNREACHABLE: "no route to the host",
    ADMIN_PROHIBITED: "administratively prohibited",
    IP_PARAMETER_PROBLEM: "parameter problem",
}


# A router saying the destination can't be reached. It comes with that
# router's address, which is not the address of the hop the probe was for.
UNREACHABLE = frozenset((IP_DEST_NET_UNREACHABLE, IP_DEST_HOST_UNREACHABLE,
                         IP_DEST_PROT_UNREACHABLE, IP_DEST_PORT_UNREACHABLE,
                         ADMIN_PROHIBITED))

# The IPv6 API's statuses where they differ from IPv4's meaning of the same
# number, or have no IPv4 counterpart. The rest (no route 11002, address
# unreachable 11003, port unreachable 11005, hop limit exceeded 11013) are
# numbered as IPv4's and pass through.
_STATUS6 = {
    IP_DEST_PROT_UNREACHABLE: ADMIN_PROHIBITED,
    IP_DEST_UNREACHABLE: IP_DEST_HOST_UNREACHABLE,
    IP_DEST_SCOPE_MISMATCH: IP_DEST_HOST_UNREACHABLE,
    IP_BAD_HEADER: IP_PARAMETER_PROBLEM,
    IP_UNRECOGNIZED_NEXT_HEADER: IP_PARAMETER_PROBLEM,
}


def _status6(status: int) -> int:
    return _STATUS6.get(status, status)

# Statuses only this computer's own stack gives, for a probe it never sent:
# no route, the adapter down or gone, the chosen source address gone.
# IcmpSendEcho returns them with no reply at all (IP_GENERAL_FAILURE is
# ping.exe's "transmit failed. General failure."). A timeout is not one: a
# probe that times out may have left and had its answer lost anywhere.
NOT_SENT = frozenset((IP_NO_RESOURCES, IP_HW_ERROR, IP_BAD_ROUTE, IP_GENERAL_FAILURE,
                      ERROR_INVALID_NETNAME, ERROR_NETWORK_UNREACHABLE, ERROR_HOST_UNREACHABLE))


def failed_here(r: "PingResult") -> bool:
    """Whether ``r`` is a probe this computer couldn't send. An unreachable
    with no router's address counts: that is how a failed send() comes back
    from the POSIX backend (ENETUNREACH, EHOSTUNREACH), and IcmpSendEcho
    returns no address without a reply."""
    return r.address is None and (r.status in NOT_SENT or r.status in UNREACHABLE)


def status_text(status: int) -> str:
    return _STATUS_TEXT.get(status, f"status {status}")


@dataclass(frozen=True)
class PingResult:
    """Outcome of a single ICMP echo probe."""

    status: int
    rtt_ms: Optional[float]  # round-trip time; None on timeout / error
    address: Optional[str]   # IPv4 of whoever answered (router or destination)
    reached: bool            # True only when the final destination replied

    @property
    def responded(self) -> bool:
        """True if *anything* answered (a hop or the destination)."""
        return self.address is not None and self.status in (
            IP_SUCCESS,
            IP_TTL_EXPIRED_TRANSIT,
        )


# --- Win32 structures ------------------------------------------------------
class IP_OPTION_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("Ttl", ctypes.c_ubyte),
        ("Tos", ctypes.c_ubyte),
        ("Flags", ctypes.c_ubyte),
        ("OptionsSize", ctypes.c_ubyte),
        ("OptionsData", ctypes.c_void_p),  # PUCHAR
    ]


class ICMP_ECHO_REPLY(ctypes.Structure):
    _fields_ = [
        ("Address", ctypes.c_uint32),        # IPAddr, network byte order
        ("Status", ctypes.c_ulong),
        ("RoundTripTime", ctypes.c_ulong),   # milliseconds
        ("DataSize", ctypes.c_ushort),
        ("Reserved", ctypes.c_ushort),
        ("Data", ctypes.c_void_p),
        ("Options", IP_OPTION_INFORMATION),
    ]


# Fixed-width types rather than c_ulong (ULONG is 32 bits on Windows, 64 on
# Linux), so the layout tests mean the same thing on every platform.
class SOCKADDR_IN6(ctypes.Structure):
    _fields_ = [
        ("sin6_family", ctypes.c_uint16),
        ("sin6_port", ctypes.c_uint16),
        ("sin6_flowinfo", ctypes.c_uint32),
        ("sin6_addr", ctypes.c_ubyte * 16),
        ("sin6_scope_id", ctypes.c_uint32),
    ]


class IPV6_ADDRESS_EX(ctypes.Structure):
    # ipexport.h declares this one inside pshpack1.h: 26 bytes, the address at
    # offset 6. Laid out naturally it would sit at 8 and every responder would
    # read two bytes off. Checked against Windows 11's own reply from ::1.
    _layout_ = "ms"
    _pack_ = 1
    _fields_ = [
        ("sin6_port", ctypes.c_uint16),
        ("sin6_flowinfo", ctypes.c_uint32),
        ("sin6_addr", ctypes.c_ubyte * 16),
        ("sin6_scope_id", ctypes.c_uint32),
    ]


class ICMPV6_ECHO_REPLY(ctypes.Structure):
    # Not packed itself: Status is aligned to offset 28, the reply is 36 bytes
    # and the echoed data follows it.
    _fields_ = [
        ("Address", IPV6_ADDRESS_EX),
        ("Status", ctypes.c_uint32),
        ("RoundTripTime", ctypes.c_uint32),
    ]


_AVAILABLE = sys.platform == "win32"
_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

if _AVAILABLE:
    _iphlpapi = ctypes.WinDLL("iphlpapi.dll", use_last_error=True)

    _IcmpCreateFile = _iphlpapi.IcmpCreateFile
    _IcmpCreateFile.restype = wintypes.HANDLE
    _IcmpCreateFile.argtypes = []

    _IcmpCloseHandle = _iphlpapi.IcmpCloseHandle
    _IcmpCloseHandle.restype = wintypes.BOOL
    _IcmpCloseHandle.argtypes = [wintypes.HANDLE]

    _IcmpSendEcho = _iphlpapi.IcmpSendEcho
    _IcmpSendEcho.restype = wintypes.DWORD
    _IcmpSendEcho.argtypes = [
        wintypes.HANDLE,                          # IcmpHandle
        ctypes.c_uint32,                          # DestinationAddress (IPAddr)
        ctypes.c_char_p,                          # RequestData
        wintypes.WORD,                            # RequestSize
        ctypes.POINTER(IP_OPTION_INFORMATION),    # RequestOptions
        ctypes.c_void_p,                          # ReplyBuffer
        wintypes.DWORD,                           # ReplySize
        wintypes.DWORD,                           # Timeout (ms)
    ]

    # IcmpSendEcho has no source-address parameter, so on a multi-homed box the
    # stack picks the interface by route and you cannot ask "what does the path
    # look like *from the BAS VLAN*". IcmpSendEcho2Ex (Vista+) takes one.
    # Passing NULL for both Event and ApcRoutine makes it synchronous, exactly
    # like IcmpSendEcho.
    _IcmpSendEcho2Ex = _iphlpapi.IcmpSendEcho2Ex
    _IcmpSendEcho2Ex.restype = wintypes.DWORD
    _IcmpSendEcho2Ex.argtypes = [
        wintypes.HANDLE,                          # IcmpHandle
        wintypes.HANDLE,                          # Event (NULL = synchronous)
        ctypes.c_void_p,                          # ApcRoutine (NULL)
        ctypes.c_void_p,                          # ApcContext (NULL)
        ctypes.c_uint32,                          # SourceAddress (IPAddr)
        ctypes.c_uint32,                          # DestinationAddress (IPAddr)
        ctypes.c_char_p,                          # RequestData
        wintypes.WORD,                            # RequestSize
        ctypes.POINTER(IP_OPTION_INFORMATION),    # RequestOptions
        ctypes.c_void_p,                          # ReplyBuffer
        wintypes.DWORD,                           # ReplySize
        wintypes.DWORD,                           # Timeout (ms)
    ]

    _Icmp6CreateFile = _iphlpapi.Icmp6CreateFile
    _Icmp6CreateFile.restype = wintypes.HANDLE
    _Icmp6CreateFile.argtypes = []

    # Always called with a source (in6addr_any unless one was chosen) and,
    # as with IcmpSendEcho2Ex, no Event or ApcRoutine: synchronous.
    _Icmp6SendEcho2 = _iphlpapi.Icmp6SendEcho2
    _Icmp6SendEcho2.restype = wintypes.DWORD
    _Icmp6SendEcho2.argtypes = [
        wintypes.HANDLE,                          # IcmpHandle
        wintypes.HANDLE,                          # Event (NULL = synchronous)
        ctypes.c_void_p,                          # ApcRoutine (NULL)
        ctypes.c_void_p,                          # ApcContext (NULL)
        ctypes.POINTER(SOCKADDR_IN6),             # SourceAddress
        ctypes.POINTER(SOCKADDR_IN6),             # DestinationAddress
        ctypes.c_char_p,                          # RequestData
        wintypes.WORD,                            # RequestSize
        ctypes.POINTER(IP_OPTION_INFORMATION),    # RequestOptions (Ttl = hop limit)
        ctypes.c_void_p,                          # ReplyBuffer
        wintypes.DWORD,                           # ReplySize
        wintypes.DWORD,                           # Timeout (ms)
    ]

    _Icmp6ParseReplies = _iphlpapi.Icmp6ParseReplies
    _Icmp6ParseReplies.restype = wintypes.DWORD
    _Icmp6ParseReplies.argtypes = [ctypes.c_void_p, wintypes.DWORD]


DEFAULT_PAYLOAD = b"PingerPlot-probe.."  # 18 bytes (fallback; the monitor builds its own)

# DSCP code points worth having a name for. The wire field is the 8-bit ToS
# byte, of which DSCP is the top 6 bits — hence the shift in dscp_to_tos.
DSCP_PRESETS = {
    "CS0 / default": 0,
    "AF31 (signalling)": 26,
    "AF41 (video)": 34,
    "EF (voice)": 46,
    "CS6 (network control)": 48,
}


def dscp_to_tos(dscp: int) -> int:
    """DSCP code point (0-63) -> the ToS byte that carries it (DSCP << 2).

    Network people speak DSCP; the IP header field is ToS. Doing the shift in
    one place stops a 46 meant as EF from going on the wire as DSCP 11.
    """
    return (max(0, min(int(dscp), 63)) << 2) & 0xFC


def _ip_to_uint32(ip: str) -> int:
    """Dotted IPv4 -> 32-bit int laid out as the API's network-order IPAddr."""
    return struct.unpack("<I", socket.inet_aton(ip))[0]


def _uint32_to_ip(addr: int) -> str:
    """Inverse of :func:`_ip_to_uint32`."""
    return socket.inet_ntoa(struct.pack("<I", addr & 0xFFFFFFFF))


def _posix():
    """The POSIX backend, imported lazily.

    Deferred rather than imported at module scope because icmp_posix imports
    names from this module; doing it at the top would be a cycle.
    """
    from . import icmp_posix
    return icmp_posix


def is_available() -> bool:
    """True when an ICMP backend can be used on this machine.

    On Windows that is the IP Helper API and always true. On POSIX it means an
    unprivileged SOCK_DGRAM ICMP socket can actually be opened, which Linux
    gates on net.ipv4.ping_group_range -- so the platform being supported is
    not on its own enough.
    """
    if _AVAILABLE:
        return True
    return _posix().is_available()


def unavailable_reason() -> str:
    """Why is_available() said no, phrased so it can be acted on. The Linux
    case has a one-line fix and deserves better than "not available"."""
    if is_available():
        return ""
    return _posix().unavailable_reason()


def ping(
    dest_ip: str,
    ttl: int = 128,
    timeout_ms: int = 1000,
    payload: bytes = DEFAULT_PAYLOAD,
    tos: int = 0,
    source_ip: Optional[str] = None,
) -> PingResult:
    """Send one ICMP echo to ``dest_ip`` with the given ``ttl``.

    ``dest_ip`` must already be an IPv4 or IPv6 literal (resolve hostnames
    first); the API, and the POSIX socket family, follow from it. A short
    ``ttl`` (IPv6's hop limit) is how we coax intermediate routers into
    identifying themselves for traceroute.

    ``tos`` is the IP ToS byte (see :func:`dscp_to_tos`), for probing a path as
    the traffic class you actually care about rather than as best-effort.

    ``source_ip`` picks the outgoing interface on a multi-homed host, which
    needs IcmpSendEcho2Ex rather than IcmpSendEcho. An address the machine does
    not hold fails with ERROR_INVALID_NETNAME (1214) rather than quietly
    falling back to the default route.
    """
    if not _AVAILABLE:
        # Same signature, same PingResult: the engine above never learns which
        # backend answered it.
        return _posix().ping(dest_ip, ttl, timeout_ms, payload, tos, source_ip)
    if inet.is_v6(dest_ip):
        return _ping6(dest_ip, ttl, timeout_ms, payload, tos, source_ip)

    handle = _IcmpCreateFile()
    if not handle or handle == _INVALID_HANDLE_VALUE:
        raise OSError(ctypes.get_last_error(), "IcmpCreateFile failed")
    try:
        dest = _ip_to_uint32(dest_ip)
        opts = IP_OPTION_INFORMATION(
            Ttl=max(1, min(int(ttl), 255)), Tos=int(tos) & 0xFF,
            Flags=0, OptionsSize=0, OptionsData=None
        )
        # Reply buffer must hold an ICMP_ECHO_REPLY, the echoed payload, and
        # room for an embedded ICMP error message. Allocate generously.
        reply_size = ctypes.sizeof(ICMP_ECHO_REPLY) + len(payload) + 8 + 128
        reply_buf = ctypes.create_string_buffer(reply_size)

        if source_ip:
            n = _IcmpSendEcho2Ex(
                handle,
                None,                 # Event: NULL keeps it synchronous
                None,                 # ApcRoutine
                None,                 # ApcContext
                _ip_to_uint32(source_ip),
                dest,
                payload,
                len(payload),
                ctypes.byref(opts),
                reply_buf,
                reply_size,
                int(timeout_ms),
            )
        else:
            n = _IcmpSendEcho(
                handle,
                dest,
                payload,
                len(payload),
                ctypes.byref(opts),
                reply_buf,
                reply_size,
                int(timeout_ms),
            )
        if n == 0:
            # No reply at all: timeout or a send-side error. GetLastError holds
            # an IP_STATUS code in the same range as reply.Status.
            err = ctypes.get_last_error()
            return PingResult(err or IP_REQ_TIMED_OUT, None, None, False)

        reply = ctypes.cast(reply_buf, ctypes.POINTER(ICMP_ECHO_REPLY)).contents
        status = int(reply.Status)
        address = _uint32_to_ip(reply.Address) if reply.Address else None
        rtt = float(reply.RoundTripTime)

        if status == IP_SUCCESS:
            return PingResult(status, rtt, address, True)
        if status == IP_TTL_EXPIRED_TRANSIT:
            return PingResult(status, rtt, address, False)
        # Unreachable / other: an address may still be present (the router that
        # reported the problem), but there is no meaningful RTT to record.
        return PingResult(status, None, address, False)
    finally:
        _IcmpCloseHandle(handle)


# Room in an IPv6 reply buffer past the reply and the echoed data: the API
# wants the 8 bytes of an ICMP error message and an IO_STATUS_BLOCK there.
_REPLY6_ROOM = 8 + 16 + 128


def _sockaddr_in6(ip: Optional[str]) -> SOCKADDR_IN6:
    """A SOCKADDR_IN6 for ``ip``, with its zone's scope id; in6addr_any for
    None. Raises OSError or ValueError for anything but an IPv6 address."""
    sa = SOCKADDR_IN6(sin6_family=socket.AF_INET6)
    if ip:
        host, _port, _flow, scope = inet.sockaddr(ip)
        sa.sin6_addr = (ctypes.c_ubyte * 16)(*socket.inet_pton(socket.AF_INET6, host.partition("%")[0]))
        sa.sin6_scope_id = scope
    return sa


def _reply6(raw: bytes, count: int, err: int) -> PingResult:
    """What one Icmp6SendEcho2 call came to. ``raw`` is the reply buffer,
    zeroed before the call; ``count`` the replies it holds; ``err``
    GetLastError when there are none.

    With no reply the buffer is read anyway: should a router's error come
    back that way, its address and status are there (the buffer starts out
    zeroed, so nothing else can be). Otherwise ``err`` is the status, with no
    address: a send that failed here (no route: 1231) is then what
    failed_here() expects."""
    reply = ICMPV6_ECHO_REPLY.from_buffer_copy(raw[:ctypes.sizeof(ICMPV6_ECHO_REPLY)])
    packed = bytes(reply.Address.sin6_addr)
    address = inet.from_packed(packed, reply.Address.sin6_scope_id) if any(packed) else None
    if count:
        status = int(reply.Status)
    elif address is not None and reply.Status:
        status = int(reply.Status)
    else:
        return PingResult(_status6(err) if err else IP_REQ_TIMED_OUT, None, None, False)
    status = _status6(status)
    rtt = float(reply.RoundTripTime)
    if status == IP_SUCCESS:
        return PingResult(status, rtt, address, True)
    if status == IP_TTL_EXPIRED_TRANSIT:
        return PingResult(status, rtt, address, False)
    # As for IPv4: whoever reported the problem, and no round trip.
    return PingResult(status, None, address, False)


def _ping6(dest_ip: str, ttl: int, timeout_ms: int, payload: bytes, tos: int,
           source_ip: Optional[str]) -> PingResult:
    """:func:`ping` over IPv6 (Icmp6SendEcho2). ``tos`` goes in the same
    options structure as for IPv4; whether Windows puts it in the traffic
    class is not verified."""
    dest = _sockaddr_in6(dest_ip)
    try:
        src = _sockaddr_in6(source_ip or None)
    except (OSError, ValueError):
        # An IPv4 address, or no address at all: not a source this probe can
        # leave from, said as the API says an address the machine lacks.
        return PingResult(ERROR_INVALID_NETNAME, None, None, False)
    handle = _Icmp6CreateFile()
    if not handle or handle == _INVALID_HANDLE_VALUE:
        raise OSError(ctypes.get_last_error(), "Icmp6CreateFile failed")
    try:
        opts = IP_OPTION_INFORMATION(
            Ttl=max(1, min(int(ttl), 255)), Tos=int(tos) & 0xFF,
            Flags=0, OptionsSize=0, OptionsData=None
        )
        reply_size = ctypes.sizeof(ICMPV6_ECHO_REPLY) + len(payload) + _REPLY6_ROOM
        reply_buf = ctypes.create_string_buffer(reply_size)
        count = _Icmp6SendEcho2(
            handle,
            None,                 # Event: NULL keeps it synchronous
            None,                 # ApcRoutine
            None,                 # ApcContext
            ctypes.byref(src),
            ctypes.byref(dest),
            payload,
            len(payload),
            ctypes.byref(opts),
            reply_buf,
            reply_size,
            int(timeout_ms),
        )
        err = 0
        if count:
            count = _Icmp6ParseReplies(reply_buf, reply_size)
        if not count:
            err = ctypes.get_last_error()
        return _reply6(reply_buf.raw, count, err)
    finally:
        _IcmpCloseHandle(handle)
