"""The headless config reads an IPv6 target as the Add box does.

"[2001:db8::1]" in a config went to the resolver as a name, brackets and
all, and never resolved: the target was restarted every few minutes for
good. It is now that address, through the same helper as the Add box
(inet.typed_ipv6), so the two can't drift apart.
"""
import pytest

from pingerplot import headless, inet


@pytest.mark.parametrize("typed,target", [
    ("[2001:db8::1]", "2001:db8::1"),
    ("[2001:DB8:0:0::1]:443", "2001:db8::1"),
    ("  2001:DB8::1  ", "2001:db8::1"),
    ("[fe80::1%12]", "fe80::1%12"),
    ("::ffff:192.0.2.1", "192.0.2.1"),
    ("example.net", "example.net"),
    ("192.0.2.1", "192.0.2.1"),
    ("[2001:db8::1", "[2001:db8::1"),          # not an address: left for the resolver to refuse
])
def test_an_ipv6_target_is_read_as_the_add_box_reads_it(typed, target):
    assert headless._target_options({}, {"target": typed})[0] == target


def test_the_add_box_and_the_config_share_one_helper(monkeypatch):
    pytest.importorskip("tkinter")
    from pingerplot import gui
    monkeypatch.setattr(inet, "typed_ipv6", lambda text: "2001:db8::77")
    assert headless._target_options({}, {"target": "[2001:db8::1]"})[0] == "2001:db8::77"
    assert gui.target_from("[2001:db8::1]") == ("2001:db8::77", "")
