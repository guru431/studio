"""Совместимость результатов MCP с эталоном."""
from types import SimpleNamespace as Record

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    expected = getattr(reference, name)(*args)
    result = getattr(core, name)(*args)
    assert result == expected, name
    return result


def test_section_arguments_and_upload_order():
    args = {"text": "🙂текст", "x": "смещение"}
    assert same("mcp_run_size", "speech", True, args, 5) is None
    same("mcp_run_size", "speech", False, args, 5)
    same("mcp_run_size", "speech", True, args, 6)
    batch = same("mcp_speech_batch", ["abc", "def"], args, {"jobs": True})
    same("mcp_speech_next", core.json_encode({"speech_batch": batch}))
    fields = {"artifact_id": 1, "mask_artifact_id": 2}
    for files in (fields, {}, {"mask_artifact_id": 2}, {"other": 1}):
        body = Record(record=True, tool="photo", files=files)
        same("mcp_upload_plan", "photo", body, (), ("photo",))
        for voice in (None, "v"):
            same("mcp_run_files", files, {"files": fields}, {"n": 1}, voice)


def test_job_and_gallery_bindings_preserve_other_results():
    session = Record(uid=2, sid=3)
    for section in ("transcribe", "photo", "video", "translate"):
        same("mcp_history_start", "j", session, (section, "s", "t"), ("m", "текст", {"v": "🙂"}), 5, "sig", None)
        same("mcp_history_item_query", 2, section, "j")
        same("mcp_history_delete", 2, section, "j")
    item = {"id": "i", "user_id": 2, "mcp_job_id": "j", "media_id": "m"}
    for kind in (None, "images"):
        same("mcp_gallery_delete", item, "s", None, kind)
    for row in (None, {"result": None}, {"result": '{"files":[{"url":"/api/media/m"},{"url":"тест"}]}'}):
        same("mcp_gallery_update", row, "j", "m")
    assert same("mcp_track_files", "j", 2, [1, 2, 1, 3], lambda _, mid: mid != 2) == [("j", 2, 1), ("j", 2, 3)]


def test_download_failures_budget_and_ticket_issuance():
    def run(api, section, batch):
        state = api.McpDownloads(section, batch, False, 120)
        for aid, mime in (("x", "image/png"), ("y", "video/mp4"), (None, "audio/mpeg")):
            state.failed(aid, mime, "item")
        state.add("a", "image/png", "тест", 44)
        state.add("b", "audio/mp3", "音", 23)
        return (state.remaining, state.media_ids, state.saved, state.retryable, state.missing,
                state.required("t", ["t"], ["t"]))

    for section in ("photo", "video", "speech"):
        for batch in (False, True):
            assert run(core, section, batch) == run(reference, section, batch)
    for data in (None, {"segments": [{}]}, {"segments": [None, {"speaker": "name"}]}):
        same("mcp_segment_speakers", data)
    for api in (core, reference):
        result = api.mcp_present_files("t", [], [("a", "image/png", "x", {"name": "x"})],
                                       "photo", lambda *args: "ticket")
        assert result["files"] == [{"name": "x", "url": "/api/mcp-tools/photo/files/ticket"}]


def test_transfer_policy_and_cache():
    same("mcp_transfer_candidates", "c", 1, 3)
    for table, key in (("mcp_uploads", "attachment_id"), ("mcp_media_uploads", "chat_media_id")):
        file = dict(table=table, key=key, id="f")
        for done in (None, {"path": "p", "id": "x"}):
            same("mcp_transfer_query", file, 1, "s", 1, done)
    files = [{"media_id": 1}, {"media_id": 2}]
    assert same("mcp_transfer_files", files, False, 0, 3, lambda uid, mid: mid == 2) == files[:1]
    tools = [{"name": "a"}, {"name": "b"}]
    assert not same("mcp_transfer_tools", 3, 1, tools, {1: {"b"}}, lambda *args: True, lambda tool: None)
    for api in (core, reference):
        with pytest.raises(ValueError):
            api.mcp_transfer_query(dict(table="unknown", key="id"), 1, "s", 1, None)
        assert api.mcp_attachment_consent({}, 2, "v", False, "-") == '{"2": "-v"}'
