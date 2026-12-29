"""Контракт между Cleaner, серверным ядром и представлением для браузера."""

from studio_native import core


def test_preview_is_text_only_and_keeps_receipt_private(golden):
    messages = [{"role": "user", "content": "😃\ud800"}]
    assert golden(core.cleaner_text_messages, messages)
    assert not golden(core.cleaner_text_messages, messages + [{"content": []}])
    assert core.cleaner_payload("m", messages, None, True) == {"messages": messages}
    golden(core.cleaner_payload, "m", messages, ({"action": "mask"},), False)
    shown = {"receipt": "private", "messages": messages, "extra": 1}
    assert "receipt" not in golden(core.cleaner_preview_fields, shown, False)
    golden(core.cleaner_preview_fields, {"messages": {}}, False)
    golden(core.cleaner_preview_fields, shown, True)
    shown["destination"] = {"model": "local", "url": "https://example.org"}
    fields = golden(core.cleaner_preview_fields, shown, True)
    assert fields["messages"] is messages and fields["counts"] is None


def test_event_framing_unicode_and_error_messages(golden):
    kind = ""
    for line in ("event: text", 'data: {"text":"🙂"}', "", ": comment", "event:done", "event: done",
                 r'data: {"text":"\ud800","status":"done"}', "data: {}"):
        kind, data = golden(core.cleaner_event, kind, line, len(line))
        if data is not None:
            golden(core.cleaner_translation, kind, data)
    assert kind == "done"
    for line in ("data: {", "data: null", "data: []", "data: 3"):
        golden(core.cleaner_event, kind, line, len(line))
    golden(core.cleaner_event, kind, "😀😀", 1)
    assert core.cleaner_translation("done", {"text": "", "error": "failed"}) == ("", "failed")
    assert core.cleaner_translation("done", {"text": 1, "error": ""}) == (None, "Перевод оборвался")


def test_manual_status_history_and_workspace(golden):
    address = "https://example.org"
    for legacy in (None, "https://old.example.org"):
        for automatic, allowed in (("", False), (address, False), (address, True)):
            access = golden(core.cleaner_manual_status, automatic, allowed, legacy)
            for origin in (None, "", address):
                result = golden(core.cleaner_manual_chats, access, [{"id": "a"}], origin)
                assert ("workspace_origin" in result) == (origin is not None)
    response = {"url": "remote", "items": []}
    view = core.cleaner_manual_view(response, address, "a")
    assert view == {'url': 'https://example.org/chats/a', 'items': []}
    assert view["url"] == address + "/chats/a" and response["url"] == "remote"
