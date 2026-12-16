"""Addresses of either IP version: which one an address is, the socket
address that reaches it, and the one way it's written.

Addresses are kept as text everywhere (the hop table, the history, the
probe CSV, the route tracker), so one address must always be the same text
or one router at one hop reads as two. IPv6 has many spellings of each
address (2001:DB8:0:0::1 and 2001:db8::1 are one), and Windows writes some
with a dotted tail that ipaddress doesn't: :func:`show` is the one form.
"""
from __future__ import annotations

import ipaddress
import socket
import sys
from typing import Optional


def family(ip) -> int:
    """AF_INET6 for an IPv6 address, AF_INET for anything else. Told by the
    colon: a host name never has one, and the answer must never cost a DNS
    query."""
    return socket.AF_INET6 if isinstance(ip, str) and ":" in ip else socket.AF_INET


def is_v6(ip) -> bool:
    return family(ip) == socket.AF_INET6


def unspecified(ip) -> bool:
    """0.0.0.0 or ::, which stand for every address rather than one."""
    if not isinstance(ip, str):
        return False
    try:
        return ipaddress.ip_address(ip.partition("%")[0]).is_unspecified
    except ValueError:
        return False


def show(ip):
    """``ip`` written the one way: an IPv6 address compressed and in lower
    case (RFC 5952), its zone kept as given; an IPv4 address or anything that
    isn't an address unchanged."""
    if not is_v6(ip):
        return ip
    base, _pct, zone = ip.partition("%")
    try:
        text = ipaddress.IPv6Address(base).compressed
    except ValueError:
        return ip
    return f"{text}%{zone}" if zone else text


def same(a, b) -> bool:
    """Whether ``a`` and ``b`` are one address however each is written. A
    zone is left out of it: Linux writes one by name, a typed one may be a
    number."""
    if a == b:
        return True
    if not (is_v6(a) and is_v6(b)):
        return False
    try:
        return (ipaddress.IPv6Address(a.partition("%")[0])
                == ipaddress.IPv6Address(b.partition("%")[0]))
    except ValueError:
        return False


def zone_name(scope: int) -> str:
    """A zone (an interface) as this system writes it, as Python's own
    socket addresses do: Windows by number, Linux and macOS by name."""
    if sys.platform != "win32":
        try:
            return socket.if_indextoname(scope)
        except OSError:
            pass
    return str(scope)


def from_packed(packed: bytes, scope: int = 0) -> str:
    """The text of a 16-byte IPv6 address out of a kernel or API structure,
    with its zone when it's link-local (fe80::/10) and the structure gave
    one: a router answering from a link-local address is only that address
    on that interface."""
    addr = ipaddress.IPv6Address(bytes(packed))
    if scope and addr.is_link_local:
        return f"{addr.compressed}%{zone_name(scope)}"
    return addr.compressed


def sockaddr(ip: str, port: int = 0) -> tuple:
    """The socket address to bind, connect or send to for ``ip``.

    An IPv6 address with a zone needs its scope id in the tuple: Python sets
    sin6_scope_id from the tuple's fourth item, not from the text, so
    ("fe80::1%12", port) would go out on no interface at all. IPv4 is passed
    through as it always was. Raises OSError (socket.gaierror) for IPv6 text
    that isn't an address."""
    if not is_v6(ip):
        return (ip, port)
    return socket.getaddrinfo(ip, port, socket.AF_INET6, socket.SOCK_DGRAM, 0,
                              socket.AI_NUMERICHOST)[0][4]


def typed_ipv6(text: str) -> Optional[str]:
    """An IPv6 address as a person types or pastes one: bare, or in brackets
    with or without a port ("[2001:db8::1]:443"), written the one way
    (compressed, lower case) with its zone as typed. One that only carries
    an IPv4 address (::ffff:192.0.2.1) is that IPv4 address. None when the
    text isn't one. The Add box and the headless config both read targets
    with it."""
    host = text.strip()
    if host.startswith("["):
        inside, bracket, rest = host[1:].partition("]")
        if not bracket or (rest and not (rest[:1] == ":" and rest[1:].isdigit())):
            return None
        host = inside
    base, pct, zone = host.partition("%")
    try:
        addr = ipaddress.IPv6Address(base)
    except ValueError:
        return None
    if pct and not zone:
        return None
    if addr.ipv4_mapped is not None:
        return str(addr.ipv4_mapped)
    return addr.compressed + (f"%{zone}" if zone else "")
