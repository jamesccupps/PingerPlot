"""The HTML report with IPv6 routers: an address may wrap between its
groups, and only there.

A whole IPv6 address (up to 39 characters) was the widest thing in a Hops
row that the browser couldn't shorten. Printed, with names and networks
beside it, the table ran past the page's right edge (seen with Edge's
print to PDF). <wbr> after each colon lets it wrap there; copied, it is
still the address.
"""
import re

from pingerplot import gui_history, investigate, locating, report_html

LONG = "2001:db8:5555:6666:7777:8888:9999:aaaa"


class _NoGeo:
    def get(self, _addr):
        return None


def _cells(*addresses):
    hops = [investigate.HopRow(ttl, 10, 10, [investigate.Router(a, 10, 5.0, 4.0, 6.0, 0.1,
                                                                "r.example.net")])
            for ttl, a in enumerate(addresses, 1)]
    html = report_html._hops(gui_history.hop_rows(hops, locating.Locator(None), _NoGeo()))
    rows = re.findall(r"<tr>(.*?)</tr>", html)[1:]
    return [re.findall(r"<td[^>]*>(.*?)</td>", row) for row in rows]


def test_an_ipv6_address_may_wrap_between_its_groups():
    (cells,) = _cells(LONG)
    assert cells[1] == "2001:<wbr>db8:<wbr>5555:<wbr>6666:<wbr>7777:<wbr>8888:<wbr>9999:<wbr>aaaa"
    assert cells[1].replace("<wbr>", "") == LONG, "copied, it is the address"
    assert "<wbr>" not in cells[2], "names wrap as they always did"


def test_a_double_colon_stays_together():
    (cells,) = _cells("2001:db8:aaaa::1")
    assert cells[1] == "2001:<wbr>db8:<wbr>aaaa::<wbr>1"


def test_an_ipv4_address_is_as_it_was():
    (cells,) = _cells("192.0.2.1")
    assert cells[1] == "192.0.2.1"


def test_the_address_is_still_escaped():
    assert report_html._address('<img src=x onerror="a:b">') == (
        "&lt;img src=x onerror=&quot;a:<wbr>b&quot;&gt;")
