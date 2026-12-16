"""Alerting targets first in the target list (the 2026-12-16 review, F4).

With 25 targets the one alerting was often below the fold, where nothing
showed it but the header's count. It now goes to the top until it clears;
the rest keep their order. A setting turns it off for anyone who wants the
list to stay put.
"""
import pytest

from test_background import FakeMonitor, _add

NAMES = ("a.example.net", "b.example.net", "c.example.net", "d.example.net")


@pytest.fixture
def four(app):
    for name in NAMES:
        _add(app, name, FakeMonitor())
    app._activate(NAMES[0])
    return app


def _shown(app):
    """The cards top to bottom, as packed."""
    app._update_cards()
    by_widget = {str(card): name for name, card in app._cards.items()}
    return [by_widget[str(w)] for w in app.cards_scroll.inner.pack_slaves() if str(w) in by_widget]


def _alert(app, name, on=True):
    app._monitors[name]._alerts = ["Hop 3 (x): 40% packet loss over last 20 probes"] if on else []


def test_an_alerting_target_goes_to_the_top_and_back_when_it_clears(four):
    app = four
    assert _shown(app) == list(NAMES)
    _alert(app, "c.example.net")
    assert _shown(app) == ["c.example.net", "a.example.net", "b.example.net", "d.example.net"]
    _alert(app, "d.example.net")
    assert _shown(app) == ["c.example.net", "d.example.net", "a.example.net", "b.example.net"], \
        "alerting ones in the list's own order, then the rest in theirs"
    _alert(app, "c.example.net", on=False)
    assert _shown(app) == ["d.example.net", "a.example.net", "b.example.net", "c.example.net"]
    _alert(app, "d.example.net", on=False)
    assert _shown(app) == list(NAMES), "back where it was"


def test_paused_or_stopped_ones_dont_move(four):
    app = four
    _alert(app, "c.example.net")
    app._monitors["c.example.net"].paused = True
    assert _shown(app) == list(NAMES)


def test_the_setting_keeps_the_list_in_order(four):
    app = four
    assert app.alerting_first_var.get() is True, "on by default"
    app.alerting_first_var.set(False)
    _alert(app, "c.example.net")
    assert _shown(app) == list(NAMES)
    app.alerting_first_var.set(True)
    assert _shown(app)[0] == "c.example.net"


def test_up_and_down_follow_the_list_as_shown(four):
    app = four
    _alert(app, "c.example.net")
    _shown(app)
    app._select_card("c.example.net")
    app._step_card("c.example.net", 1)
    assert app._active == "a.example.net", "the card under c on screen"
    app._step_card("a.example.net", -1)
    assert app._active == "c.example.net"


def test_the_setting_is_saved_and_restored(app, isolated_settings):
    app.alerting_first_var.set(False)
    app._save_settings()
    assert isolated_settings.load()["alerting_first"] is False
    app.alerting_first_var.set(True)
    app._settings = isolated_settings.load()
    app._apply_saved_settings()
    assert app.alerting_first_var.get() is False


def test_the_settings_page_has_it(app):
    app._show_page("settings")

    def texts(w):
        for child in w.winfo_children():
            if child.winfo_class() == "TLabel":
                yield str(child.cget("text"))
            yield from texts(child)
    assert "Alerting targets first" in list(texts(app.settings_page))
