"""Паритет снимков диалогов, ссылок и состояний Open WebUI."""
from copy import deepcopy

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    original = deepcopy(args)
    expected = getattr(reference, name)(*original)
    actual = getattr(core, name)(*args)
    assert actual == expected
    assert args == original
    return actual


def test_conversation_links_only_human_documents_and_search():
    messages = [dict(role="user", content="https://example.org/a", tools=None),
                dict(role="assistant", content="https://example.org/b", tools='[{"results":[{"url":"https://example.org/c"}]}]')]
    output = same("conversation_links", messages, [{"text": None}, {"text": "https://example.org/d"}])
    assert set(output.values()) == {"https://example.org/a", "https://example.org/c", "https://example.org/d"}


def test_share_caps_count_utf8_and_changes_include_new_and_removed():
    old = {"title": "🌝", "messages": [], "item": {"segments": [{"text": "a"}, {"text": "в"}]}}
    new = {"title": "🌝", "messages": [], "item": {"segments": [{"text": "c"}]}}
    for first, second in ((old, new), (new, old)):
        assert len(same("share_comparison", first, second, "version", True)["changes"]) == 2
    raw = same("share_encoded", old, 1000, 0)
    assert same("share_encoded", old, len(raw.encode()) - 1, 0) is None
    same("share_card", dict(created=2, expires=None, views=1, viewed=3, fails=0), None, None)


def test_history_page_cursor_and_image_reserved_room():
    for start in (True, None, -1, 0, 1, 2, 2**80):
        same("share_history_page", {"items": [{"x": "😀"}], "start": start}, 2, 7, 8)
    for maximum in (68, 69):
        image = {"missing": True}
        same("share_history_image", image, b"abc", "image/png", 1, maximum)
        assert ("data" in image) == (maximum == 69)


def test_speech_records_exclude_missing_media_and_unfinished_batches():
    rows = [dict(state="done", text="текст", voice_name="", voice="voice", duration=4, media_id="one")]

    def shown(uid, mid):
        return {"file": mid} if mid == "one" else None

    records = same("shared_speech", rows + [dict(rows[0], media_id="missing")], {"done"}, 1, shown)
    assert len(records) == 1
    assert same("shared_speech", rows + [dict(state="running")], {"done"}, 1, shown) is None
    _, files = same("shared_item", dict(records=records), "title", {"messages": []}, {"file": "extra"})
    assert files == ["one", "extra"]


def test_owui_socket_idle_completion_and_early_reply():
    started = {"a": 0.0, "b": 1.0, "c": 2.0}
    turns = {"a": "x", "b": "y", "c": ""}
    inactive = {str(n): n for n in range(128)}
    assert not same("owui_idle", started, turns, False, 2.0, 86400.0, 90)
    for event in (dict(type="active", active=False, chat_id="z"), dict(type="pending", message_id="b"),
                  dict(type="done", message_id="c"), dict(type="active", active=True)):
        same("owui_settle", event, turns, started, inactive, 120.0)
    assert not turns and not started and "z" in inactive and len(inactive) == 128


def test_owui_escaped_events_session_and_mime():
    for raw in ('{"sid":"a"}', '{"sid":false}', '[]', '{}', 'bad'):
        same("owui_session_id", raw)
    for mime in ("image/png", "IMAGE/SVG+XML; charset=utf-8", "text/html", " video/mp4 ", "image/\n", ""):
        same("owui_upload_mime", mime)
        same("owui_file_headers", mime)
    for event in (dict(type="link", state="relogin"), dict(type="next", text="🐱\n")):
        same("owui_event_stream", event)
    with pytest.raises(ValueError):
        core.owui_event_stream(dict(type="data", value=float("nan")))
