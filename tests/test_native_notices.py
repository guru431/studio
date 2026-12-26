"""Поля обоих каналов уведомлений и правила устройства на границе Rust."""
import pytest

import ntfy
import push
from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    expected = getattr(reference, name)(*args)
    result = getattr(core, name)(*args)
    assert result == expected, (name, args)
    return result


def test_localized_payloads_keep_plain_text_and_fall_back_to_russian():
    for lang in ("ru", "en", "unknown"):
        for body in ("Проект 🖥", push.DECISION_NOTICE):
            args = (push.TITLES, body, lang, ntfy.LANGS[0])
            value = same("notice_text", body, lang, ntfy.LANGS[0])
            assert same("push_fields", *args, "chat/1", "chat-1")["body"] == value
            assert same("ntfy_fields", *args, "topic", "https://example.org/#/chat/1")["message"] == value
    for impl in (core, reference):
        with pytest.raises(KeyError, match="ru"):
            impl.notice_text({"en": "only"}, "en", "ru")


def test_ntfy_device_template_never_reuses_old_topic_or_enables_delivery():
    old = {"server": "https://example.org", "topic": "a" * 64, "has_token": 1}
    for row, template in ((None, None), (None, old), ({**old, "enabled": 1}, None)):
        settings = same("ntfy_settings", row, template, ntfy.DEFAULT_SERVER, "b" * 32)
        assert settings["enabled"] is bool(row)
        assert settings["has_token"] is bool(row or template)
        if template:
            assert settings["topic"] == "a" * 31 + "-" + "b" * 32


def test_visible_session_expires_at_deadline():
    seen = {"before": 4.999, "at": 5, "after": 5.001}
    assert same("notice_screens", seen, 20, 15, False) == ["after"]
    assert same("notice_screens", seen, 20, 15, True) == ["before", "at"]


def test_mute_by_kind_and_local_quiet_hours_including_midnight():
    rows = [{"digest": "off", "off": '["ask"]', "quiet_from": 0, "quiet_to": 1},
            {"digest": "always", "off": "[]", "quiet_from": None, "quiet_to": None},
            {"digest": "night", "off": "[]", "quiet_from": 1320, "quiet_to": 480, "timezone": "UTC"},
            {"digest": "day", "off": "[]", "quiet_from": 480, "quiet_to": 1320, "timezone": "UTC"}]

    def local_minute(now, zone):
        assert zone == "UTC"
        return int(now // 60)

    for minute in (0, 479, 480, 1319, 1320, 1439):
        assert same("notice_muted", rows, "ask", minute * 60, local_minute) == [
            "off", "day" if 480 <= minute < 1320 else "night"]


def test_preferences_roundtrip_preserves_kind_order_and_unicode_minutes():
    args = ("UTC", push.KINDS, push.REMIND_DEFAULT)
    assert same("notice_prefs", None, *args)["remind"] == push.REMIND_DEFAULT
    for start, end in ((None, None), ("00:00", "23:59"), ("0١:0٢", "12:00")):
        body = push.Prefs(off=["jobs", "done", "jobs"], quiet_from=start, quiet_to=end, remind=0)
        values = same("notice_values", body)
        row = dict(zip(("off", "quiet_from", "quiet_to", "remind"), values, strict=True))
        prefs = same("notice_prefs", row, *args)
        assert prefs["off"] == ["done", "jobs"]
        assert prefs["quiet_from"] == ("01:02" if start == "0١:0٢" else start)
