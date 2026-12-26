"""Сверка контракта MCP, планов передачи, истории и возобновления заданий."""
from copy import deepcopy
from types import SimpleNamespace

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


def test_rpc_initialize_payload_and_declared_contracts():
    assert "id" not in same("rpc_payload", 3, "notifications/initialized", None, True)
    same("rpc_payload", 4, "tools/list", {}, False)
    for version in ("v1", None, "unknown", []):
        for instructions in (" ", None, " правила ", []):
            same("rpc_initialized", {"protocolVersion": version, "instructions": instructions, "capabilities": []}, ("v1",))
    features = SimpleNamespace(files={}, user_files=[], jobs=True, status=True)
    for tools in ([], [{"name": "job_list"}]):
        same("mcp_contract_flags", features, tools)


def test_result_text_images_unknown_tool_and_reuse_by_server_stamp():
    image = {"type": "image", "data": "YWJj", "mimeType": "image/png"}
    text = {"type": "text", "text": "Unknown TOOL"}
    for failed in (False, True):
        for content in ([], [image] * 4, [text, image, {}, None], [dict(text, text="\ud800")]):
            for structured in (None, {}, {"ω": "я" * 100}):
                same("mcp_output", dict(isError=failed, content=content, structuredContent=structured),
                     ("image/png",), (16, 5, 2), "фото", "пусто", lambda obj, n: reference.json_head(obj, max(0, n)))
    steps = [dict(sid=1, stamp="A", files=[dict(aid="a", local_media="1"), dict(path="p", local_media="2")]),
             dict(sid=1, stamp="B", files=[dict(aid="a", local_media="3")]), dict(sid=2, stamp="A", files=[])]
    assert same("copied_results", steps, 1, "A") == {"a": "1", "p": "2"}


def test_upload_plan_boundaries_replay_and_speech_parts():
    for offered in (None, False, 65535, 65536, 2**90):
        same("mcp_upload_ranges", (1 << 20) + 1, offered, 1 << 20)
    tool = {"schema": {"properties": {"text": {"maxLength": 5}}}}
    for replay in (False, True):
        same("mcp_run_arguments", tool, dict(artifact_id="a", text="b", legacy=True), {"artifact_id": {}}, replay)
    for text in ("😀", "😀a бббб", "1234567890", "12345678901", " " * 7):
        same("mcp_speech_parts", tool, text, 10, 2)


def test_history_initial_photo_video_and_batch():
    for seed in (True, 1.0, -1, 0, 2**53 - 1, 2**53):
        for size in ("001x24", "1x25", "1x999999"):
            args = dict(prompt="🐱", model="render", strength=0.1, size=size, seed=seed, artifact_id="art")
            same("mcp_job_initial", "photo", args, "mid", "mask", None, False, 5)
            same("mcp_job_initial", "video", args, "mid", None, None, True, 8)
    same("mcp_job_initial", "speech", {}, None, None, dict(parts=["1", "2"]), False, 10)


def test_history_merge_check_required_mime_failure_and_speech_continuation():
    for section, previous, required in [
        ("video", {"video": {"arguments": {}}}, "video/"),
        ("photo", {"photo": {"seed": 3}}, "image/"),
        ("speech", {"speech_batch": {"parts": ["a", "b"]}, "files": [{"mime": "audio/mp3"}]}, None),
        ("translate", {}, None),
    ]:
        for missing in (True, False):
            for mime in (None, "image/png", "video/mp4", "audio/mp3"):
                saved = [{"mime": mime}] if mime else []
                output = dict(files=[], text="")
                same("mcp_job_finish", section, output, deepcopy(previous), {"seed": 7}, saved,
                     (missing, [{"id": "a"}] if missing else [], 123.0), required)
