"""A label per target (the 2026-12-16 review, F4).

At 2 a.m. an address on a card means nothing. A target can now have a label
("Front office router"), set in its Edit settings, shown on its card above
the target and in the detail's title, and saved with the target's own
settings. The target is still what's probed and what History lists.
"""
import pytest

from pingerplot.gui_settings import LABEL_MAX, EditTargetDialog, clean_label
from pingerplot.monitor import Monitor

NAME = "192.0.2.1"
LABEL = "Front office router"


@pytest.fixture
def started(app, monkeypatch):
    """Monitor.start as it is, counted; the worker does nothing."""
    monkeypatch.setattr(Monitor, "_run", lambda self, gen: None)
    starts = []
    real = Monitor.start

    def start(self, target, **kw):
        starts.append(target)
        return real(self, target, **kw)
    monkeypatch.setattr(Monitor, "start", start)
    app._start(NAME, app._default_options())
    starts.clear()
    return app, starts


def _edit(app, label, **changes):
    win = EditTargetDialog(app, NAME)
    win.label_var.set(label)
    for key, value in changes.items():
        win.ov[key].set(value)
    win.apply()


def _card(app):
    app._update_cards()
    return app._cards[NAME]


def test_a_label_shows_above_the_target_on_its_card_and_in_the_title(started):
    app, _starts = started
    card = _card(app)
    assert card.title.cget("text") == NAME and card.under.winfo_manager() == ""
    _edit(app, LABEL)
    card = _card(app)
    assert card.title.cget("text") == LABEL
    assert card.under.cget("text") == NAME and card.under.winfo_manager() == "grid"
    app._update_detail([], "Monitoring", NAME)
    assert app.detail_title.cget("text") == f"{LABEL}  ·  {NAME}"


def test_a_new_label_alone_doesnt_restart_the_target(started):
    app, starts = started
    _edit(app, LABEL)
    assert starts == [], "the live view isn't thrown away for a name"
    _edit(app, "Back office router", interval="7")
    assert starts == [NAME], "a changed setting restarts it, as before"
    assert app.target_label(NAME) == "Back office router"
    assert app._monitors[NAME].interval == 7.0


def test_the_label_is_saved_with_the_targets_own_settings_and_comes_back(started, isolated_settings,
                                                                          monkeypatch):
    app, _starts = started
    _edit(app, LABEL)
    app._save_settings()
    saved = isolated_settings.load()
    assert saved["targets"] == [NAME], "the target is what's listed, not its label"
    assert saved["target_options"][NAME]["label"] == LABEL
    app._monitors.pop(NAME).shutdown()
    app._target_labels.clear()
    restored = {}
    monkeypatch.setattr(Monitor, "start", lambda self, target, **kw: restored.__setitem__(target, kw))
    app._settings = isolated_settings.load()
    app.resume_var.set(True)
    app._restore_targets()
    assert list(restored) == [NAME] and "label" not in restored[NAME], "the engine never sees it"
    assert app.target_label(NAME) == LABEL


def test_clearing_it_or_removing_the_target_forgets_it(started):
    app, _starts = started
    _edit(app, LABEL)
    _edit(app, "   ")
    assert app.target_label(NAME) == "" and _card(app).title.cget("text") == NAME
    _edit(app, LABEL)
    app._remove_named(NAME)
    assert app.target_label(NAME) == ""


def test_what_a_label_can_be():
    assert clean_label("  Front\noffice\trouter  ") == LABEL, "one line, trimmed"
    assert len(clean_label("x" * 200)) == LABEL_MAX
    assert clean_label(None) == "" and clean_label({"a": 1}) == "" and clean_label(5) == ""


def test_a_label_that_only_repeats_the_target_is_none(app):
    app.set_target_label("example.net", "Example.NET")
    assert app.target_label("example.net") == ""


def test_a_bad_label_in_settings_json_is_no_label(app, isolated_settings, monkeypatch):
    isolated_settings.save({"targets": [NAME], "target_options": {NAME: {"label": ["x"]}}})
    monkeypatch.setattr(Monitor, "start", lambda self, target, **kw: None)
    app._settings = isolated_settings.load()
    app._restore_targets(force=True)
    assert NAME in app._monitors and app.target_label(NAME) == ""
