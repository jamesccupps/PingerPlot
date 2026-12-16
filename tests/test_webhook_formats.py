"""Webhook formats, the test message and the "still alerting" reminder.

A raw JSON body is what ntfy showed as the message, and Slack, Teams and
Discord want their own shapes. Nothing here leaves the machine: every POST
goes to a fake urlopen.
"""
import json
import threading

import pytest

from pingerplot import headless, monitor as monmod
from pingerplot.monitor import Monitor
from sim_network import TARGET, Sim, SimPath

HOOK = "https://hooks.example.com/services/T000/B000/XXSECRETXX"
ALERT = {"app": "PingerPlot", "event": "alert", "target": "example.net", "target_ip": TARGET,
         "text": "ALERT: Hop 5 (203.0.113.9): 30% packet loss over last 20 probes", "time": 1.0}


class _Resp:
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


@pytest.fixture
def posted(monkeypatch):
    """Every request urlopen was given, instead of sending it."""
    seen = []
    monkeypatch.setattr(monmod.urllib.request, "urlopen", lambda req, timeout=None: seen.append(req) or _Resp())
    return seen


def _body(req):
    return json.loads(req.data)


def test_generic_json_is_the_payload_as_it_was(posted):
    assert monmod.send_webhook(HOOK, ALERT, "json") is None
    (req,) = posted
    assert _body(req) == ALERT and req.get_header("Content-type") == "application/json"


def test_ntfy_gets_a_title_priority_and_tags_and_the_text_as_the_message(posted):
    assert monmod.send_webhook(HOOK, ALERT, "ntfy") is None
    (req,) = posted
    assert req.data.decode("utf-8") == ALERT["text"]
    assert req.get_header("Title") == "PingerPlot alert: example.net"
    assert req.get_header("Priority") == "high" and req.get_header("Tags") == "warning"
    assert req.get_header("Content-type").startswith("text/plain")
    monmod.send_webhook(HOOK, dict(ALERT, event="clear", text="Cleared: ..."), "ntfy")
    assert posted[1].get_header("Priority") == "default"
    assert posted[1].get_header("Title") == "PingerPlot all clear: example.net"


def test_an_ntfy_title_is_one_line_and_survives_a_name_outside_latin_1(posted):
    assert monmod.send_webhook(HOOK, dict(ALERT, target="例え.example\r\nX-Evil: 1"), "ntfy") is None
    title = posted[0].get_header("Title")
    assert title.startswith("=?UTF-8?B?") and "\n" not in title and "\r" not in title


def test_slack_gets_text_with_its_markup_escaped(posted):
    payload = dict(ALERT, text="ALERT: Hop 5 (<!channel> & co.example.net): 30% packet loss")
    assert monmod.send_webhook(HOOK, payload, "slack") is None
    assert _body(posted[0]) == {"text": "*PingerPlot alert: example.net*\n"
                                        "ALERT: Hop 5 (&lt;!channel&gt; &amp; co.example.net): 30% packet loss"}


def test_teams_gets_an_adaptive_card(posted):
    assert monmod.send_webhook(HOOK, ALERT, "teams") is None
    body = _body(posted[0])
    assert body["type"] == "message"
    (attachment,) = body["attachments"]
    assert attachment["contentType"] == "application/vnd.microsoft.card.adaptive"
    card = attachment["content"]
    assert card["type"] == "AdaptiveCard"
    assert [b["text"] for b in card["body"]] == ["PingerPlot alert: example.net", ALERT["text"]]


def test_discord_gets_content_and_can_mention_nobody(posted):
    assert monmod.send_webhook(HOOK, dict(ALERT, text="@everyone " + "x" * 3000), "discord") is None
    body = _body(posted[0])
    assert body["content"].startswith("**PingerPlot alert: example.net**\n@everyone")
    assert len(body["content"]) == 2000 and body["allowed_mentions"] == {"parse": []}


def test_an_alert_goes_out_in_the_targets_format(posted):
    m = Monitor()
    m.alert_sound = False
    m.target_input = "example.net"
    m.webhook_url, m.webhook_format = HOOK, "slack"
    done = threading.Event()
    real = monmod.send_webhook
    m._deliver_webhook = lambda url, payload, fmt: (real(url, payload, fmt), done.set())
    m._log_event("alert", "ALERT: Hop 5 (203.0.113.9): 30% packet loss over last 20 probes")
    assert done.wait(5)
    assert _body(posted[0])["text"].startswith("*PingerPlot alert: example.net*\nALERT: Hop 5")
    m.shutdown()


def test_the_test_message_says_where_it_went_and_never_the_secret(posted):
    said = monmod.send_test_webhook(HOOK, "ntfy", "example.net")
    assert said == "Delivered to hooks.example.com."
    (req,) = posted
    assert req.get_header("Title") == "PingerPlot test message"
    assert "test message from PingerPlot for example.net" in req.data.decode("utf-8")


def test_a_failed_test_message_says_why_without_the_secret(monkeypatch):
    def refused(req, timeout=None):
        raise OSError(f"no route to {req.full_url}")
    monkeypatch.setattr(monmod.urllib.request, "urlopen", refused)
    said = monmod.send_test_webhook(HOOK, "slack")
    assert said.startswith("Not delivered to hooks.example.com: no route to")
    assert "XXSECRETXX" not in said and "/services" not in said


def test_the_generic_test_payload_is_marked_as_a_test(posted):
    monmod.send_test_webhook(HOOK, "json")
    body = _body(posted[0])
    assert body["event"] == "test" and body["app"] == "PingerPlot" and "test message" in body["text"]


# --- saved per target, checked on start ---------------------------------------------

def test_the_format_and_reminder_are_start_options(monkeypatch):
    monkeypatch.setattr(Monitor, "_run", lambda self, gen: None)
    m = Monitor()
    m.start("192.0.2.1", webhook_url=HOOK, webhook_format="Discord", webhook_remind_min=99999)
    opts = m.start_options()
    assert opts["webhook_format"] == "discord"
    assert opts["webhook_remind_min"] == monmod.WEBHOOK_REMIND_MAX_MIN
    with pytest.raises(ValueError, match="webhook_format must be one of"):
        m.start("192.0.2.1", webhook_format="teletype")
    m.shutdown()


def test_the_headless_config_documents_and_passes_them():
    assert headless.SAMPLE_CONFIG["defaults"]["webhook_format"] == "json"
    assert headless.SAMPLE_CONFIG["defaults"]["webhook_remind_min"] == 0
    _target, kwargs = headless._target_options({"webhook_format": "ntfy"},
                                               {"target": "192.0.2.1", "webhook_remind_min": 30})
    assert kwargs["webhook_format"] == "ntfy" and kwargs["webhook_remind_min"] == 30


def test_a_headless_target_with_an_unknown_format_is_skipped_with_the_reason(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(Monitor, "_run", lambda self, gen: None)
    targets = headless._build_monitors(
        {"targets": [{"target": "192.0.2.1", "webhook_format": "telex"},
                     {"target": "192.0.2.2", "webhook_format": "slack"}]}, tmp_path)
    try:
        assert [t.name for t in targets] == ["192.0.2.2"]
        assert "webhook_format must be one of" in capsys.readouterr().err
    finally:
        headless.shutdown_all(targets)


# --- the reminder ----------------------------------------------------------------------

def _alerting(remind_min, **options):
    path = SimPath(5)
    sim = Sim(path, alert_loss_pct=20.0, alert_window=20, webhook_url=HOOK,
              webhook_remind_min=remind_min, **options)
    fired = []
    sim.m._fire_webhook = lambda kind, text, where=None: fired.append((kind, text))
    sim.rounds(30)
    path.down = True
    sim.rounds(4)
    assert [k for k, _t in fired] == ["alert"]
    return path, sim, fired


def test_a_reminder_goes_every_n_minutes_while_the_alert_lasts():
    path, sim, fired = _alerting(5)
    sim.rounds(119)                     # 2.5 s rounds: 5 minutes is 120 of them
    assert [k for k, _t in fired] == ["alert"]
    sim.rounds(1)
    assert fired[-1] == ("reminder", "Still alerting after 5 min: Hop 5 (203.0.113.9): "
                                     "100% packet loss over last 20 probes")
    sim.rounds(120)
    assert [k for k, _t in fired] == ["alert", "reminder", "reminder"]
    assert fired[-1][1].startswith("Still alerting after 10 min")
    path.down = False
    sim.rounds(200)                     # it clears; the reminders stop
    assert [k for k, _t in fired] == ["alert", "reminder", "reminder", "clear"]


def test_no_reminder_when_it_is_off():
    _path, sim, fired = _alerting(0)
    sim.rounds(1000)
    assert [k for k, _t in fired] == ["alert"]


def test_no_reminder_while_this_computer_is_cut_off():
    from pingerplot import icmp
    path, sim, fired = _alerting(5)
    path.cut_off, path.routed = icmp.IP_GENERAL_FAILURE, False
    sim.rounds(300)
    assert [k for k, _t in fired] == ["alert"]
