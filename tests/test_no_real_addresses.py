"""No real network addresses in the repository.

This is a public repo for a tool whose whole job is capturing the topology of
whatever network it is pointed at. Pasting a real trace into the README or a
test is a one-keystroke mistake, and it publishes an ISP's edge routers and an
internal gateway together — enough to identify a site.

It happened while writing 1.3.0: a live comparison against a real path went
into the README with the ISP's first two hops and the LAN gateway intact. It
was caught before it reached a commit, but only because a scan was run; the
scan is now this test, so the next one fails CI instead of relying on someone
remembering.

Allowed: RFC 5737 documentation ranges, RFC 1918 private space, loopback,
link-local, multicast, the unspecified and broadcast addresses, and the handful
of well-known public resolvers used as example targets. Anything else is
presumed real until someone widens this list on purpose.

IPv6 likewise: documentation space (2001:db8::/32, RFC 3849; 3fff::/20, RFC
9637), ::1, ::, link-local fe80::/10, unique local fc00::/7 (IPv6's RFC 1918),
multicast ff00::/8, the same public resolvers' IPv6 addresses, and IPv4
addresses written as IPv6 (::ffff:, 6to4, Teredo) when the IPv4 address inside
is allowed. Everything outside 2000::/3 is allowed too: that is the only block
IANA has handed out for anyone's network, and the rest (::/8, where Python's
slices like row[0::4] land, among it) names nobody's.
"""
import ipaddress
import re
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent

IPV4 = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")

# Well-known public resolvers, fine as example targets in docs and tests.
EXAMPLE_TARGETS = {"8.8.8.8", "8.8.4.4", "1.1.1.1", "1.0.0.1", "9.9.9.9"}

# Values that are addresses only incidentally: byte-order fixtures and the like.
ENCODING_FIXTURES = {"1.0.0.0", "0.0.0.2", "1.2.3.4", "255.254.253.252"}

SCANNED_SUFFIXES = {".py", ".md", ".toml", ".yml", ".yaml", ".json",
                    ".cfg", ".ini", ".txt", ".ps1", ".cmd", ".bat", ".vbs"}

# RFC 5737, spelled out. CPython happens to fold these into is_private, but that
# is an implementation detail of the stdlib's private-network table, not part of
# the documented API — and a guard that silently stops guarding is worse than no
# guard, so it is not relied on.
DOC_NETS = tuple(ipaddress.IPv4Network(n) for n in
                 ("192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24"))


# A run of hex groups and colons, two colons at least, optionally with a
# dotted IPv4 tail and a zone, not inside a word, a longer run or a dotted
# number. Candidates are checked with ipaddress, so a time (12:30:45), a MAC
# (00:1a:2b:3c:4d:5e) or C++'s std::string never count.
IPV6 = re.compile(r"(?<![\w:.])(?:[0-9A-Fa-f]{0,4}:){2,7}"
                  r"(?:(?:\d{1,3}\.){3}\d{1,3}|[0-9A-Fa-f]{1,4})?(?:%[\w.-]+)?(?![\w:]|\.\d)")

EXAMPLE_TARGETS6 = {ipaddress.IPv6Address(a) for a in (
    "2606:4700:4700::1111", "2606:4700:4700::1001",     # Cloudflare
    "2001:4860:4860::8888", "2001:4860:4860::8844",     # Google
    "2620:fe::fe",                                       # Quad9
)}
DOC_NETS6 = tuple(ipaddress.IPv6Network(n) for n in ("2001:db8::/32", "3fff::/20"))
SPECIAL6 = tuple(ipaddress.IPv6Network(n) for n in
                 ("::1/128", "::/128", "fe80::/10", "fc00::/7", "ff00::/8"))
GLOBAL_UNICAST6 = ipaddress.IPv6Network("2000::/3")


def _tracked_files():
    out = subprocess.run(["git", "ls-files"], cwd=REPO, capture_output=True,
                         text=True, check=False)
    if out.returncode != 0:
        pytest.skip("not a git checkout")
    for name in out.stdout.splitlines():
        path = REPO / name
        if path.suffix.lower() in SCANNED_SUFFIXES and path.is_file():
            yield name, path


def _is_allowed(text: str) -> bool:
    if text in EXAMPLE_TARGETS or text in ENCODING_FIXTURES:
        return True
    try:
        addr = ipaddress.IPv4Address(text)
    except ipaddress.AddressValueError:
        return True          # not actually an address (a version, a timestamp)
    if any(addr in net for net in DOC_NETS):
        return True
    # not is_global too: carrier-grade NAT (100.64.0.0/10) is neither private
    # nor routable, and names nobody's network.
    return (not addr.is_global or addr.is_private or addr.is_loopback or addr.is_link_local
            or addr.is_multicast or addr.is_reserved or addr.is_unspecified)


def _is_allowed6(text: str) -> bool:
    try:
        addr = ipaddress.IPv6Address(text.partition("%")[0])
    except ipaddress.AddressValueError:
        return True          # not actually an address (a time, a MAC)
    if addr.ipv4_mapped is not None:
        return _is_allowed(str(addr.ipv4_mapped))
    if addr in EXAMPLE_TARGETS6 or any(addr in net for net in DOC_NETS6 + SPECIAL6):
        return True
    if addr.sixtofour is not None:
        return _is_allowed(str(addr.sixtofour))
    if addr.teredo is not None:
        return all(_is_allowed(str(a)) for a in addr.teredo)
    return addr not in GLOBAL_UNICAST6


def _ipv6_in(line: str):
    """The IPv6 addresses written in ``line``: candidates with at least two
    groups of hex digits besides the colons, so "::1" or a bare "::" in
    prose isn't one."""
    for found in IPV6.findall(line):
        if len([g for g in found.partition("%")[0].split(":") if g]) >= 2:
            yield found


def _offenders6(name: str, text: str):
    return [f"{name}:{lineno}: {found}"
            for lineno, line in enumerate(text.splitlines(), start=1)
            for found in _ipv6_in(line) if not _is_allowed6(found)]


def test_no_real_public_addresses_are_committed():
    offenders = []
    for name, path in _tracked_files():
        if name == "tests/test_no_real_addresses.py":
            continue          # this file names the allowed set
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        for lineno, line in enumerate(text.splitlines(), start=1):
            for found in IPV4.findall(line):
                if not _is_allowed(found):
                    offenders.append(f"{name}:{lineno}: {found}")
    assert not offenders, (
        "real-looking public IP addresses are committed:\n  "
        + "\n  ".join(offenders)
        + "\n\nUse RFC 5737 documentation space (192.0.2.0/24, 198.51.100.0/24, "
          "203.0.113.0/24) for examples instead."
    )


def test_the_documentation_ranges_are_recognised():
    """Guards the guard: if is_documentation ever stopped covering these, the
    test above would pass by being blind rather than by the repo being clean."""
    for ip in ("192.0.2.1", "198.51.100.7", "203.0.113.9"):
        assert _is_allowed(ip), ip


def test_a_real_address_would_be_caught():
    for ip in ("144.121.8.209", "160.72.252.38", "104.16.132.229"):
        assert not _is_allowed(ip), f"{ip} slipped through the filter"


def test_no_real_public_ipv6_addresses_are_committed():
    offenders = []
    for name, path in _tracked_files():
        if name == "tests/test_no_real_addresses.py":
            continue          # this file names the allowed set and the planted one
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        offenders += _offenders6(name, text)
    assert not offenders, (
        "real-looking public IPv6 addresses are committed:\n  "
        + "\n  ".join(offenders)
        + "\n\nUse the documentation prefix (2001:db8::/32) for examples instead."
    )


@pytest.mark.parametrize("ip", ["2001:db8::1", "2001:DB8:ffff::9", "3fff:1::1", "::1", "::",
                                "fe80::1%12", "fd00::1", "ff02::1", "::ffff:192.0.2.1",
                                "2606:4700:4700::1111", "2620:fe::fe", "2002:c000:0204::1"])
def test_the_ipv6_allowances_are_recognised(ip):
    assert _is_allowed6(ip), ip


@pytest.mark.parametrize("ip", ["2001:4860:1234::1", "2606:4700::1111", "2a00:1450:4001::1",
                                "::ffff:144.121.8.209", "2002:9079:8d1::1"])
def test_a_real_ipv6_address_would_be_caught(ip):
    assert not _is_allowed6(ip), f"{ip} slipped through the filter"


def test_a_planted_ipv6_address_is_caught_and_lookalikes_are_not(tmp_path):
    """A copy of a tracked file with a real address planted in it, among
    things that only look like IPv6: the scan finds the address and only
    it."""
    copy = tmp_path / "README.md"
    copy.write_text((REPO / "README.md").read_text(encoding="utf-8") + "\n".join([
        "",
        "The ISP's router was 2001:4860:1234::1.",
        "Started at 12:30:45, MAC 00:1a:2b:3c:4d:5e, EUI-64 00:11:22:ff:fe:33:44:55.",
        "row[0::4], row[2::4] = row[2::4], row[0::4]; std::string s; a:b; x[::2]",
        "Local only: [fe80::1%12]:443, fd00::1, ff02::1, 2001:db8::7, ::ffff:192.0.2.1",
    ]), encoding="utf-8")
    found = _offenders6("README.md", copy.read_text(encoding="utf-8"))
    assert len(found) == 1 and found[0].endswith(": 2001:4860:1234::1"), found


@pytest.mark.parametrize("text", ["12:30:45", "00:1a:2b:3c:4d:5e", "std::vector<int>", "a:b",
                                  "row[0::4]", "x[::2]", "http://example.net:8080/"])
def test_lookalikes_are_not_real_addresses(text):
    assert all(_is_allowed6(found) for found in _ipv6_in(text)), list(_ipv6_in(text))
