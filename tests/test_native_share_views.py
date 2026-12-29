"""Паритет снимков диалогов, ссылок и состояний Open WebUI."""

import pytest

from studio_native import core


def test_conversation_links_only_human_documents_and_search(golden):
    messages = [dict(role="user", content="https://example.org/a", tools=None),
                dict(role="assistant", content="https://example.org/b", tools='[{"results":[{"url":"https://example.org/c"}]}]')]
    output = golden(core.conversation_links, messages, [{"text": None}, {"text": "https://example.org/d"}], track=True)
    assert set(output.values()) == {"https://example.org/a", "https://example.org/c", "https://example.org/d"}


def test_share_caps_count_utf8_and_changes_include_new_and_removed(golden):
    old = {"title": "🌝", "messages": [], "item": {"segments": [{"text": "a"}, {"text": "в"}]}}
    new = {"title": "🌝", "messages": [], "item": {"segments": [{"text": "c"}]}}
    for first, second in ((old, new), (new, old)):
        assert len(golden(core.share_comparison, first, second, "version", True, track=True)["changes"]) == 2
    raw = golden(core.share_encoded, old, 1000, 0, track=True)
    assert golden(core.share_encoded, old, len(raw.encode()) - 1, 0, track=True) is None
    golden(core.share_card, dict(created=2, expires=None, views=1, viewed=3, fails=0), None, None, track=True)


def test_history_page_cursor_and_image_reserved_room(golden):
    for start in (True, None, -1, 0, 1, 2, 2**80):
        golden(core.share_history_page, {"items": [{"x": "😀"}], "start": start}, 2, 7, 8, track=True)
    for maximum in (68, 69):
        image = {"missing": True}
        golden(core.share_history_image, image, b"abc", "image/png", 1, maximum, track=True)
        assert ("data" in image) == (maximum == 69)


def test_speech_records_exclude_missing_media_and_unfinished_batches(golden):
    rows = [dict(state="done", text="текст", voice_name="", voice="voice", duration=4, media_id="one")]

    def shown(uid, mid):
        return {"file": mid} if mid == "one" else None

    records = golden(core.shared_speech, rows + [dict(rows[0], media_id="missing")], {"done"}, 1, shown, track=True)
    assert len(records) == 1
    assert golden(core.shared_speech, rows + [dict(state="running")], {"done"}, 1, shown, track=True) is None
    _, files = golden(core.shared_item, dict(records=records), "title", {"messages": []}, {"file": "extra"}, track=True)
    assert files == ["one", "extra"]


def test_owui_socket_idle_completion_and_early_reply(golden):
    started = {"a": 0.0, "b": 1.0, "c": 2.0}
    turns = {"a": "x", "b": "y", "c": ""}
    inactive = {str(n): n for n in range(128)}
    assert not golden(core.owui_idle, started, turns, False, 2.0, 86400.0, 90, track=True)
    for event in (dict(type="active", active=False, chat_id="z"), dict(type="pending", message_id="b"),
                  dict(type="done", message_id="c"), dict(type="active", active=True)):
        golden(core.owui_settle, event, turns, started, inactive, 120.0, track=True)
    assert not turns and not started and "z" in inactive and len(inactive) == 128


def test_owui_escaped_events_session_and_mime(golden):
    for raw in ('{"sid":"a"}', '{"sid":false}', '[]', '{}', 'bad'):
        golden(core.owui_session_id, raw, track=True)
    for mime in ("image/png", "IMAGE/SVG+XML; charset=utf-8", "text/html", " video/mp4 ", "image/\n", ""):
        golden(core.owui_upload_mime, mime, track=True)
        golden(core.owui_file_headers, mime, track=True)
    for event in (dict(type="link", state="relogin"), dict(type="next", text="🐱\n")):
        golden(core.owui_event_stream, event, track=True)
    with pytest.raises(ValueError):
        core.owui_event_stream(dict(type="data", value=float("nan")))
