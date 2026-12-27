import pytest

from studio_native import core, reference


pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    expected = getattr(reference, name)(*args)
    result = getattr(core, name)(*args)
    assert result == expected, name
    return result


def test_section_models_and_saved_selection():
    tools = [{"models": ["а", "б", "default"]}, {"schema": {"properties": {"model": {"enum": ["а", "я", "ё"]}}}}]
    assert same("mcp_section_models", tools, 8, 3) == ["а", "б", "я"]
    found = same("mcp_model_settings", {"photo": {}, "chat": {}, "ocr": {}, "speech": {}},
                 {"chat": ["а"], "photo": ["б"], "other": []}, {"ocr": [], "chat": ["я"]})
    assert list(found) == ["photo", "chat", "ocr"]
    assert found["ocr"] == {"available": [], "selected": []}
    for section in ("chat", "speech"):
        for models in (["а", "а"], ["auto"], ["default"], ["а\n"], ["x" * 129], []):
            same("mcp_selected_models", models, section, 128)
    spec = {"schema": {"properties": {"engine": {"enum": ["clone"]}, "reference_text": {}}},
            "files": {"reference_artifact_id": "audio"}}
    assert same("mcp_clone_supported", "speech", spec, {})
    assert not same("mcp_clone_supported", "speech", spec, {"image": 1})
    assert not same("mcp_clone_supported", "speech", {**spec, "schema": {}}, {})


def test_job_state_and_structured_errors():
    for message in (None, "\udfff", "я" * 601, ""):
        error = {"code": "queue_full", "message": message}
        result = {"isError": True, "structuredContent": {"error": error}, "content": [{"type": "text", "text": "fallback"}]}
        assert same("mcp_tool_error", "llm_ask", result)[2] == 429
        assert same("mcp_tool_error", "other", result)[2] == 409
        assert same("mcp_tool_error", "other", {}) is None
        same("mcp_clean_text", message, 12)
        for status in ("queued", "failed", "Z" * 88, None, {}):
            same("mcp_job_status", {"status": status, "error": error}, {"queued"})
    for data in (None, [], {"result": {}}, {"result": 42}, {"id": "job_" + "3" * 32}, {"id": "job_" + "A" * 32}):
        same("mcp_job_id", {"structuredContent": data})
        same("mcp_job_result", {"structuredContent": data})


def test_upload_time_and_inline_audio():
    for size in (0, 1, 384 << 10, (384 << 10) + 1):
        same("mcp_upload_payload", b"x" * size, "audio/wav", "запись" if size else None)
    audio = {"type": "audio", "mimeType": "audio/wav", "data": "YQ=="}
    for item in (None, 4, {**audio, "data": ""}, {**audio, "data": "!"}, {**audio, "mimeType": "video/mp4"}):
        same("mcp_inline_audio", {"content": [item, audio]})
    for body in (None, [{"key": "a", "present": True}, None, {"key": "a", "size": 1}]):
        same("mcp_user_files", [{"key": "a"}, {"key": "b"}], body)


def test_download_plan_pagination_and_retry():
    aid = "art_" + "a" * 32
    data = {"artifacts": [None, {"id": aid, "download_path": f"/artifacts/{aid}/content", "mime_type": "audio/wav"}]}
    file = {"mime": "audio/wav", "name": "/x\\y", "url": "url"}
    raw = {"mime": "image/png", "name": "/x/", "base64": "AA=="}
    plan, missing = same("mcp_history_files", data, [raw, file, file, raw], {"image/png": ".png"})
    assert missing and [p[2:] for p in plan] == [("result.png", None), ("y", aid), ("result.png", None)]
    saved = {"files": [{"url": "/api/media/1"}, {"url": "2"}], "retry_artifacts": [dict(file, id=aid)]}
    assert same("mcp_retry_ids", saved) == ["1", "2"]
    for entry in (None, [], saved | {"files": [None]}, saved | {"retry_artifacts": [file]}, saved | {"retry_artifacts": []}):
        assert same("mcp_retry_ids", entry) is None
    row = dict(id="1", server="", tool="", model="", prompt="", created=0, status="", error="", remote_id=None,
               server_id=1, has_photo=0, has_video=1, retry_files=0)
    for count in (1, 2, 3):
        same("mcp_history_page", [row, dict(row, id="2")], count)
