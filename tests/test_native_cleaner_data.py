"""Контракт между Cleaner, серверным ядром и представлением для браузера."""
import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    expected = getattr(reference, name)(*args)
    actual = getattr(core, name)(*args)
    assert actual == expected
    return actual


def invalid(name, *args):
    with pytest.raises(ValueError) as expected:
        getattr(reference, name)(*args)
    with pytest.raises(ValueError) as actual:
        getattr(core, name)(*args)
    assert actual.value.args == expected.value.args


def test_preview_is_text_only_and_keeps_receipt_private():
    messages = [{"role": "user", "content": "😃\ud800"}]
    assert same("cleaner_text_messages", messages)
    assert not same("cleaner_text_messages", messages + [{"content": []}])
    assert same("cleaner_payload", "m", messages, None, True) == {"messages": messages}
    same("cleaner_payload", "m", messages, ({"action": "mask"},), False)
    shown = {"receipt": "private", "messages": messages, "extra": 1}
    assert "receipt" not in same("cleaner_preview_fields", shown, False)
    invalid("cleaner_preview_fields", {"messages": {}}, False)
    invalid("cleaner_preview_fields", shown, True)
    shown["destination"] = {"model": "local", "url": "https://example.org"}
    fields = same("cleaner_preview_fields", shown, True)
    assert fields["messages"] is messages and fields["counts"] is None


def test_event_framing_unicode_and_error_messages():
    kind = ""
    for line in ("event: text", 'data: {"text":"🙂"}', "", ": comment", "event:done", "event: done",
                 r'data: {"text":"\ud800","status":"done"}', "data: {}"):
        kind, data = same("cleaner_event", kind, line, len(line))
        if data is not None:
            same("cleaner_translation", kind, data)
    assert kind == "done"
    for line in ("data: {", "data: null", "data: []", "data: 3"):
        invalid("cleaner_event", kind, line, len(line))
    invalid("cleaner_event", kind, "😀😀", 1)
    assert same("cleaner_translation", "done", {"text": "", "error": "failed"}) == ("", "failed")
    assert same("cleaner_translation", "done", {"text": 1, "error": ""}) == (None, "Перевод оборвался")


def test_manual_status_history_and_workspace():
    address = "https://example.org"
    for legacy in (None, "https://old.example.org"):
        for automatic, allowed in (("", False), (address, False), (address, True)):
            access = same("cleaner_manual_status", automatic, allowed, legacy)
            for origin in (None, "", address):
                result = same("cleaner_manual_chats", access, [{"id": "a"}], origin)
                assert ("workspace_origin" in result) == (origin is not None)
    response = {"url": "remote", "items": []}
    view = same("cleaner_manual_view", response, address, "a")
    assert view["url"] == address + "/chats/a" and response["url"] == "remote"
