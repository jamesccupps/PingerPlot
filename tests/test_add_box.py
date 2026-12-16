"""The Add box (the 2026-12-16 review, D7).

It took anything. ``https://example.net/`` or ``example.net:443`` became a
card that said "Cannot resolve", ``Example.net`` beside ``example.net`` probed
the same host twice, and each typo stayed in History's target list for up to
a year.
"""
import pytest

from pingerplot import gui
from pingerplot.gui import ADD_HINT, target_from
from pingerplot.monitor import Monitor


# --- what the text names -------------------------------------------------------

@pytest.mark.parametrize("typed,host", [
    ("example.net", "example.net"),
    ("  example.net  ", "example.net"),
    ("Example.NET", "example.net"),
    ("example.net/", "example.net"),
    ("example.net:443", "example.net"),
    ("example.net:8443/status?x=1#top", "example.net"),
    ("https://example.net", "example.net"),
    ("https://Example.net:8443/status?x=1", "example.net"),
    ("http://user:secret@example.net/x", "example.net"),
    ("192.0.2.1", "192.0.2.1"),
    ("192.0.2.1:443", "192.0.2.1"),
    ("http://192.0.2.1:8080/", "192.0.2.1"),
    ("james-desktop", "james-desktop"),            # one label: a machine on the LAN
    ("James-Desktop", "james-desktop"),
    ("my_host", "my_host"),                        # Windows machine names
    ("_sip._tcp.example.net", "_sip._tcp.example.net"),
    ("example.net.", "example.net."),              # the root dot means something to the resolver
    ("bücher.example", "bücher.example"),
])
def test_the_host_is_taken_out_of_what_was_typed(typed, host):
    assert target_from(typed) == (host, "")


@pytest.mark.parametrize("typed", [
    "", "   ", "my server", "example.net,", "a..b", ".example.net", "https:///status",
    "user@example.net", "example.net:http", "\\\\server\\share", "-", "...",
    "x" * 64 + ".example.net", "a:b:c",
])
def test_what_cant_be_a_host_is_refused_with_a_reason(typed):
    host, why = target_from(typed)
    assert host == "" and why


@pytest.mark.parametrize("typed,host", [
    ("2001:db8::1", "2001:db8::1"),
    ("2001:DB8:0:0:0:0:0:1", "2001:db8::1"),          # written the one way
    ("  2001:db8::1  ", "2001:db8::1"),
    ("[2001:db8::1]", "2001:db8::1"),
    ("[2001:db8::1]:443", "2001:db8::1"),
    ("[2001:db8::1]:443/status", "2001:db8::1"),
    ("http://[2001:db8::1]/x", "2001:db8::1"),
    ("https://[2001:DB8::1]:8443/x?y=1", "2001:db8::1"),
    ("2001:db8::1:443", "2001:db8::1:443"),            # an address of its own, not a port
    ("::1", "::1"),
    ("fe80::1%12", "fe80::1%12"),                       # a zone, kept as typed
    ("FE80::1%Eth0", "fe80::1%Eth0"),
    ("::ffff:192.0.2.1", "192.0.2.1"),                  # IPv4, written as IPv6
])
def test_an_ipv6_address_is_a_host(typed, host):
    assert target_from(typed) == (host, "")


@pytest.mark.parametrize("typed", [
    "2001:db8::zz", "[2001:db8::1", "[2001:db8::1]x", "[2001:db8::1]:http", "fe80::1%",
    "2001:db8:::1",
])
def test_what_isnt_an_ipv6_address_is_refused(typed):
    host, why = target_from(typed)
    assert host == "" and why == gui.NOT_A_HOST


def test_the_reason_never_repeats_what_was_pasted():
    """A pasted URL can hold a password or a token."""
    _host, why = target_from("https://user:s3cret-token@/hooks/T000/XYZ")
    assert why and "s3cret" not in why and "XYZ" not in why and "hooks" not in why


# --- the box ----------------------------------------------------------------------

@pytest.fixture
def box(app, monkeypatch):
    """The Add box with no probing behind it, and no message boxes: a
    refusal is said under the box."""
    monkeypatch.setattr(Monitor, "_run", lambda self, gen: None)

    def no_dialog(*a, **k):
        raise AssertionError(f"a message box opened: {a}")
    for name in ("showwarning", "showerror", "showinfo"):
        monkeypatch.setattr(gui.messagebox, name, no_dialog)

    def add(text):
        app.target_var.set(text)
        app._start()
    return app, add


def test_a_pasted_url_adds_its_host(box):
    app, add = box
    add("https://Example.net:8443/status")
    assert list(app._monitors) == ["example.net"] and app._active == "example.net"
    assert app._monitors["example.net"].target_input == "example.net"
    assert app.target_var.get() == "" and app.add_hint.cget("text") == ADD_HINT


def test_the_same_host_typed_another_way_selects_its_card(box):
    app, add = box
    add("example.net")
    add("192.0.2.1")
    assert app._active == "192.0.2.1"
    for again in ("Example.NET", "example.net:443", "https://example.net/", " example.net "):
        add(again)
        assert list(app._monitors) == ["example.net", "192.0.2.1"], f"{again!r} added a second card"
        assert app._active == "example.net" and app.target_var.get() == ""
        app._activate("192.0.2.1")
    assert "already in the list" in app.note_label.cget("text")


def test_a_name_an_older_version_saved_in_capitals_is_still_that_card(box):
    app, add = box
    app._start("Example.net", app._default_options())      # as a saved list restores it
    add("example.net")
    assert list(app._monitors) == ["Example.net"] and app._active == "Example.net"


def test_a_stopped_target_typed_again_starts_again(box):
    app, add = box
    add("example.net")
    app._monitors["example.net"].stop()
    add("Example.net")
    assert list(app._monitors) == ["example.net"] and app._monitors["example.net"].running


def test_an_ipv6_address_becomes_a_card(box):
    app, add = box
    add("[2001:DB8::1]:443")
    assert list(app._monitors) == ["2001:db8::1"] and app._active == "2001:db8::1"


@pytest.mark.parametrize("typed", ["", "my server", "https:///status", "2001:db8::zz"])
def test_a_refusal_is_said_under_the_box_and_adds_nothing(box, typed):
    app, add = box
    add(typed)
    assert app._monitors == {}
    said = app.add_hint.cget("text")
    assert said != ADD_HINT and str(app.add_hint.cget("style")) == "Red.TLabel"
    assert app.target_var.get() == typed, "what was typed stays, to be corrected"
    app.target_var.set(typed + "x")                # typing again brings the hint back
    assert app.add_hint.cget("text") == ADD_HINT and str(app.add_hint.cget("style")) == "Faint.TLabel"


def test_a_saved_session_of_the_same_name_is_not_the_target(box, load_session, tmp_path):
    """A loaded session's card is "<name> (loaded)": adding the name starts a
    live target beside it."""
    from gui_harness import write_session
    app, add = box
    load_session(write_session(tmp_path / "s.json", target="example.net"))
    add("example.net")
    assert set(app._monitors) == {"example.net (loaded)", "example.net"}
