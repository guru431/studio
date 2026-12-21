"""Section tools through the same HTTP contract as the srvllm/s06 MCP service."""

import asyncio
import base64
import hashlib
import io
import json
from urllib.parse import quote, urlsplit

from fastapi import HTTPException
import httpx
from PIL import Image
import pytest

import mcp_sections
import mcp_sources
import media
import ocr_render
import state
from conftest import add_gateway, make_user, signin
from fakes import MP4, PNG_REAL, WAV_FAKE
from http_checks import wait_http_state
from scans import scan_pdf
from test_mcp import TOKEN, URL, add

JOB = "job_" + "1" * 32
ARTIFACT = "art_" + "2" * 32
PATH = f"/artifacts/{ARTIFACT}/content"


def receive_chunks(gateway):
    received = bytearray()
    completed = []
    complete_path = f"/artifacts/{ARTIFACT}/complete"
    total = 0

    async def transfer(request):
        nonlocal total
        assert request.headers["authorization"] == f"Bearer {TOKEN}"
        if request.method == "PATCH":
            header = request.headers["content-range"]
            start, end = len(received), len(received) + len(request.content)
            if not start:
                total = int(header.split("/")[-1])
            assert header == f"bytes {start}-{end - 1}/{total}"
            received.extend(request.content)
            return httpx.Response(200, json={"id": ARTIFACT, "received": end})
        assert request.url.path == complete_path and request.method == "POST"
        assert len(received) == total and json.loads(request.content) == {"sha256": hashlib.sha256(received).hexdigest()}
        completed.append(bytes(received))
        received.clear()
        return httpx.Response(200, json={"id": ARTIFACT, "ready": True})

    gateway.on.update({PATH: transfer, complete_path: transfer})
    return completed


def service(gateway, *, image=PNG_REAL, uploads=False, clone_models=False, limits=False, broken_schema=False,
            named_upload=False, catalogs=False, monkeypatch=None, photo_job=False, catalog_results=None, chat_model=None,
            upload_rejected=False, upload_transfer=False, translate_schema=None, chat_attachments=False, photo_mask=False,
            chat_sampling=None):
    def params(**types):
        return {key: {"type": value} for key, value in types.items()}

    video = params(artifact_id="string", prompt="string", seconds="integer", quality="string", smooth="boolean")
    tools = {"image_generate": (params(prompt="string", size="string", model="string", n="integer"), ["prompt"]),
             "video_create": (video, ["artifact_id"]), "video_estimate": (video, ["artifact_id"]),
             "text_translate": (params(text="string", source_lang="string", target_lang="string"),
                                ["text", "source_lang", "target_lang"]),
             "speech_synthesize": (params(text="string", voice="string", reference_artifact_id="string", reference_text="string")
                                   | {"engine": {"type": "string", "enum": ["default", "clone"]}}, ["text"]),
             **dict.fromkeys(("artifact_upload", "job_status", "job_result", "internal_action"), ({}, []))}
    if translate_schema:
        tools["text_translate"][0].update(translate_schema)
    if catalogs:
        video["model"] = {"type": "string", "enum": ["wan", "h3"], "default": "wan"}
        tools |= {"services_list": ({}, []), "models_list": ({}, []),
                  "llm_ask": (params(messages="array", model="string"), ["messages"])}
        if chat_model is not None:
            tools["llm_ask"][0]["model"] = chat_model
        if chat_sampling:
            tools["llm_ask"][0].update(chat_sampling)
        if chat_attachments:
            parts = [{"type": "object", "properties": {"type": {"const": kind}}} for kind in ("text", "image_url")]
            content = {"anyOf": [{"type": "string"}, {"type": "array", "items": {"oneOf": parts}}]}
            tools["llm_ask"][0]["messages"]["items"] = {"type": "object", "properties": {"content": content}}
    if uploads:
        tools.update(dict.fromkeys(("audio_transcribe", "document_read"), (params(artifact_id="string"), ["artifact_id"])))
    if named_upload:
        tools["artifact_upload"] = (params(data_base64="string", mime_type="string", name="string"),
                                    ["data_base64", "mime_type"])
    if upload_transfer:
        tools["artifact_prepare_upload"] = (params(size="integer", mime_type="string", name="string", storage="string"),
                                            ["size", "mime_type"])
    if clone_models:
        tools["speech_synthesize"][0]["model"] = {"type": "string", "enum": ["qwen3-tts", "f5-tts"], "default": "qwen3-tts"}
    if photo_mask:
        tools["image_edit"] = (params(artifact_id="string", prompt="string", mask_artifact_id="string"),
                               ["artifact_id", "prompt"])
    if limits:
        video["seconds"] = {"type": "number", "minimum": 1, "maximum": 600}
        video["quality"] = {"type": "string", "minimum": 10, "maximum": 2}   # бессмысленные пределы — решает инструмент
        tools["image_generate"][0]["size"] = {"type": "string", "enum": ["1024x1024", "1344x768"]}
    calls = []
    statuses = iter(("running", "completed"))

    async def rpc(request):
        assert request.headers["authorization"] == f"Bearer {TOKEN}"
        payload = json.loads(request.content)
        method = payload["method"]
        if method == "notifications/initialized":
            return httpx.Response(202)
        if method == "initialize":
            result = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}}
        elif method == "tools/list":
            result = {"tools": [{"name": name, "inputSchema": {"type": "object", "properties": props,
                                                              "required": required}} for name, (props, required) in tools.items()]}
            if broken_schema:
                schema = result["tools"][1]["inputSchema"]
                schema["properties"] = {**schema["properties"], "seconds": {"maximum": "__overflow__"}}
                content = json.dumps({"jsonrpc": "2.0", "id": payload["id"], "result": result})
                return httpx.Response(200, content=content.replace('"__overflow__"', '1e400'))
        else:
            name, args = (payload["params"][key] for key in ("name", "arguments"))
            calls.append((name, args))
            if name in {"image_generate", "image_edit"} and not photo_job:
                result = {"content": [{"type": "image", "mimeType": "image/png", "data": base64.b64encode(image).decode()}]}
            else:
                data = {"id": JOB, "status": "queued"}
                if catalog_results and name in catalog_results:
                    data = catalog_results[name]
                elif name == "services_list":
                    data = {"declarations": {"images": {"data": [{"id": "photo-a"}, {"id": "wan"}, {"id": "photo-a"}]}},
                            "services": {"video": {"model_limits": {"wan": {}}}}}
                elif name == "models_list":
                    data = {"data": [{"id": "chat-a", "mode": "chat"}, {"id": "chat-b", "mode": "chat"}]}
                elif name == "llm_ask":
                    data = {"text": "Reply from MCP"}
                elif name == "artifact_upload":
                    if upload_rejected:
                        return httpx.Response(413, text="Request Entity Too Large")
                    data = {"id": ARTIFACT}
                elif name == "artifact_prepare_upload":
                    data = {"id": ARTIFACT, "chunk_size": 1 << 20, "upload_path": "https://example.net/ignored"}
                elif name == "video_estimate":
                    data = {"text": "Estimated time"}
                elif name == "text_translate":
                    data = {"text": "Translated text"}
                elif name == "speech_synthesize":
                    data = {"text": "Synthesized speech"}
                elif name == "audio_transcribe":
                    data = {"text": "Transcribed audio"}
                elif name == "document_read":
                    data = {"text": "Recognized page"}
                elif name == "job_status":
                    data = {"status": next(statuses)}
                elif name == "job_result" and photo_job:
                    data = {"result": {"artifacts": [
                        {"id": aid, "mime_type": "image/png", "name": f"{index}.png",
                         "download_path": f"/artifacts/{aid}/content"}
                        for index, aid in enumerate((ARTIFACT, "art_" + "3" * 32))
                    ]}}
                elif name == "job_result":
                    data = {"result": {"artifacts": [{"id": ARTIFACT, "mime_type": "video/mp4", "name": "video.mp4",
                                                        "download_path": PATH, "download_url": "https://example.net/ignored"}]}}
                result = {"structuredContent": data}
                if name == "speech_synthesize" and not (catalog_results and name in catalog_results):
                    result["content"] = [{"type": "audio", "mimeType": "audio/wav",
                                          "data": base64.b64encode(WAV_FAKE).decode()}]
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": payload["id"], "result": result})

    async def download(request):
        assert request.headers["authorization"] == f"Bearer {TOKEN}"
        assert request.headers["range"] == "bytes=0-9"
        return httpx.Response(206, headers={"content-range": f"bytes 0-9/{len(MP4)}"}, content=MP4[:10])

    if monkeypatch is None:
        gateway.on.update({"/mcp": rpc, PATH: download})
    else:
        monkeypatch.setitem(gateway.on, "/mcp", rpc)
        monkeypatch.setitem(gateway.on, PATH, download)
    return calls


def test_section_tools_discovered_for_owner_and_called_only_in_matching_section(studio, caplog):
    sid = add(studio)
    image = PNG_REAL + bytes(1 << 20)  # Inline media can exceed the chat RPC budget.
    calls = service(studio.gw, image=image)
    for section, names in [("photo", ["image_generate"]), ("video", ["video_create", "video_estimate"]), ("ocr", [])]:
        reply = studio.c.get(f"/api/mcp-tools/{section}")
        assert reply.status_code == 200
        assert [tool["name"] for server in reply.json()["items"] for tool in server["tools"]] == names
        assert TOKEN not in reply.text
    assert not calls
    reply = studio.c.post(f"/api/mcp-tools/video/servers/{sid}/run", json={"tool": "image_generate"})
    assert reply.status_code == 422 and not calls
    reply = studio.c.post(f"/api/mcp-tools/photo/servers/{sid}/run",
                          json={"tool": "image_generate", "arguments": {"prompt": "private prompt"}})
    assert base64.b64decode(reply.json()["files"][0]["base64"]) == image
    assert calls == [("image_generate", {"prompt": "private prompt"})]
    assert "private prompt" not in caplog.text and TOKEN not in caplog.text


def test_tool_timeout_is_distinct_from_catalog_timeout(studio, monkeypatch):
    sid = add(studio)
    service(studio.gw)
    url = f"/api/mcp-tools/photo/servers/{sid}/run"
    body = {"tool": "image_generate", "arguments": {"prompt": "cup"}}

    async def timeout(*args, **kwargs):
        raise TimeoutError

    monkeypatch.setattr(mcp_sections, "call", timeout)
    assert studio.c.post(url, json=body).json()["detail"]["message"] == "MCP не ответил вовремя"
    monkeypatch.setattr(mcp_sections.mcp.Session, "tools", timeout)
    assert studio.c.post(url, json=body).json()["detail"]["message"] == "MCP не успел вернуть список инструментов"


def test_mcp_file_translation_runs_in_the_regular_file_queue(studio):
    sid = add(studio)
    calls = service(studio.gw)
    selected = quote(json.dumps({"server_id": sid, "tool": "text_translate"}))
    queued = studio.c.post("/api/translate/files", files={"file": ("source.txt", b"Translate this", "text/plain")},
                           headers={"X-Studio-MCP": selected, "X-Studio-Source-Lang": "en", "X-Studio-Target-Lang": "ru"})
    assert queued.status_code == 202, queued.text
    item = queued.json()
    path = f"/api/translate/{item['id']}"
    done = wait_http_state(studio, path, {"done", "error"})
    assert done["state"] == "done" and done["kind"] == "file", done
    assert calls == [("text_translate", {"text": "Translate this", "source_lang": "en", "target_lang": "ru"})]
    assert "Translated text" in studio.c.get(path + "/export?format=txt").text


def test_section_upload_sends_the_file_name_only_to_a_server_that_takes_it(studio):
    """Итоги называются по имени файла («Совещание — протокол.docx»), если `artifact_upload` принимает `name`."""
    sid = add(studio)
    route = f"/api/mcp-tools/transcribe/servers/{sid}/run"
    payload = {"tool": "audio_transcribe", "files": {"artifact_id": {
        "data": base64.b64encode(WAV_FAKE).decode(), "mime_type": "audio/wav", "name": "Совещание 22.11.wav"}}}
    calls = service(studio.gw, uploads=True, named_upload=True)
    assert studio.c.post(route, json=payload).status_code == 200
    assert calls[0][0] == "artifact_upload" and calls[0][1]["name"] == "Совещание 22.11.wav"
    calls.clear()
    calls = service(studio.gw, uploads=True)
    assert studio.c.post(route, json=payload).status_code == 200
    assert calls[0][0] == "artifact_upload" and "name" not in calls[0][1]


@pytest.mark.parametrize("advertised", [True, False])
def test_transcription_uses_chunk_transfer_only_when_mcp_advertises_it(studio, monkeypatch, advertised):
    sid = add(studio)
    route = f"/api/mcp-tools/transcribe/servers/{sid}/run"
    raw = WAV_FAKE
    payload = {"tool": "audio_transcribe", "files": {"artifact_id": {
        "data": base64.b64encode(raw).decode(), "mime_type": "audio/wav", "name": "Audio.wav"}}}
    calls = service(studio.gw, uploads=True, named_upload=True, upload_rejected=True, upload_transfer=advertised)
    chunk_size = 4096
    assert 2 * chunk_size < len(raw) and len(raw) % chunk_size
    monkeypatch.setattr(mcp_sections, "ARTIFACT_UPLOAD_CHUNK", chunk_size)
    chunks = bytearray()
    complete_path = f"/artifacts/{ARTIFACT}/complete"

    async def transfer(request):
        assert request.headers["authorization"] == f"Bearer {TOKEN}"
        if request.method == "PATCH":
            end = len(chunks) + len(request.content) - 1
            assert request.headers["content-range"] == f"bytes {len(chunks)}-{end}/{len(raw)}"
            assert 0 < len(request.content) <= chunk_size
            chunks.extend(request.content)
            return httpx.Response(200, json={"id": ARTIFACT, "received": len(chunks)})
        assert request.url.path == complete_path and request.method == "POST"
        assert json.loads(request.content) == {"sha256": hashlib.sha256(raw).hexdigest()}
        assert bytes(chunks) == raw
        return httpx.Response(200, json={"id": ARTIFACT, "ready": True})

    studio.gw.on.update({PATH: transfer, complete_path: transfer})
    result = studio.c.post(route, json=payload)
    if advertised:
        assert result.status_code == 200, result.text
        assert calls[1:] == [("artifact_prepare_upload", {"size": len(raw), "mime_type": "audio/wav",
                                                           "name": "Audio.wav", "storage": "local"}),
                             ("audio_transcribe", {"artifact_id": ARTIFACT})]
    else:
        assert result.status_code == 413 and result.json()["detail"]["code"] == "too_big"
        assert [name for name, _ in calls] == ["artifact_upload"] and not chunks


@pytest.mark.integration
def test_scan_retry_uploads_stored_pages_in_chunks_after_inline_rejection(studio, monkeypatch):
    monkeypatch.setattr(ocr_render, "MAX_SIDE", 384)
    sid = add(studio)
    calls = service(studio.gw, uploads=True, upload_rejected=True)
    selection = quote(json.dumps({"server_id": sid, "tool": "document_read"}))
    response = studio.c.post("/api/ocr", headers={"x-studio-mcp": selection},
                             files={"file": ("scan.pdf", scan_pdf("ink", "ink", "ink", "ink"), "application/pdf")})
    assert response.status_code == 202, response.text
    route = f"/api/ocr/{response.json()['id']}"
    failed = wait_http_state(studio, route, {"done"})
    assert failed["failed_pages"] == 4
    assert [name for name, _ in calls] == ["artifact_upload"] * 4
    pages = [studio.c.get(f"/api/media/{page['media_id']}").content for page in failed["pages"]]
    calls = service(studio.gw, uploads=True, named_upload=True, upload_rejected=True, upload_transfer=True)
    studio.c.portal.call(mcp_sources.forget, sid)
    completed = receive_chunks(studio.gw)
    assert studio.c.post(f"{route}/retry", json={}).status_code == 202
    item = wait_http_state(studio, route, {"done"})
    assert item["failed_pages"] == 0
    assert [page["text"] for page in item["pages"]] == ["Recognized page"] * 4
    assert completed == pages
    assert [name for name, _ in calls] == ["artifact_upload", "artifact_prepare_upload", "document_read"] * 4


def test_document_read_uses_the_prepared_page_and_checks_the_heading(studio, monkeypatch):
    monkeypatch.setattr(ocr_render, "MAX_SIDE", 400)
    deskew = ocr_render.deskew
    prepared = []

    def prepare(png):
        aligned = deskew(png)
        prepared.append((png, aligned))
        return aligned

    monkeypatch.setattr(ocr_render, "deskew", prepare)
    sid = add(studio)
    draft = "# СЛУЖЕА БЕЗОПАСНОСТИ РОССИЙСКОЙ ФЕДЕРАЦИИ\n\nИсходящий № 123."
    excerpt = "ФЕДЕРАЛЬНАЯ\nСЛУЖБА БЕЗОПАСНОСТИ\nРОССИЙСКОЙ ФЕДЕРАЦИИ\n\nИсходящий № 923."
    calls = service(studio.gw, uploads=True, catalog_results={"document_read": {"markdown": draft}})
    original = studio.gw.on["/mcp"]
    reads = 0

    async def rpc(request):
        nonlocal reads
        response = await original(request)
        args = json.loads(request.content).get("params", {})
        if args.get("name") == "document_read":
            reads += 1
            if reads == 2:
                reply = response.json()
                reply["result"]["structuredContent"]["markdown"] = excerpt
                return httpx.Response(200, json=reply)
        return response

    monkeypatch.setitem(studio.gw.on, "/mcp", rpc)
    selection = quote(json.dumps({"server_id": sid, "tool": "document_read"}))
    response = studio.c.post("/api/ocr", headers={"x-studio-mcp": selection},
                             files={"file": ("scan.pdf", scan_pdf("ink"), "application/pdf")})
    assert response.status_code == 202
    route = f"/api/ocr/{response.json()['id']}"
    item = wait_http_state(studio, route, {"done"})
    page, = item["pages"]
    assert page["text"] == draft.replace("СЛУЖЕА", "СЛУЖБА") and page["edited"]
    assert [name for name, _ in calls] == ["artifact_upload", "document_read"] * 2
    preview = studio.c.get(f"/api/media/{page['media_id']}").content
    assert prepared == [(preview, base64.b64decode(calls[0][1]["data_base64"]))]
    with Image.open(io.BytesIO(base64.b64decode(calls[2][1]["data_base64"]))) as crop:
        with Image.open(io.BytesIO(preview)) as source:
            assert crop.height < source.height
    restored = studio.c.delete(f"{route}/pages/1/edit")
    assert restored.status_code == 200 and restored.json()["pages"][0]["text"] == draft


@pytest.mark.parametrize("section,tool,field,raw,mime", [
    ("photo", "image_edit", "artifact_id", PNG_REAL, "image/png"),
    ("video", "video_create", "artifact_id", PNG_REAL, "image/png"),
    ("speech", "speech_synthesize", "reference_artifact_id", WAV_FAKE, "audio/wav"),
], ids=["photo", "video", "speech"])
def test_section_file_inputs_use_chunk_transfer(studio, section, tool, field, raw, mime):
    sid = add(studio)
    calls = service(studio.gw, photo_mask=True, upload_rejected=True, upload_transfer=True)
    completed = receive_chunks(studio.gw)
    args = {"text": "Read this", "engine": "clone"} if section == "speech" else {"prompt": "A cup"}
    response = studio.c.post(f"/api/mcp-tools/{section}/servers/{sid}/run", json={
        "tool": tool, "arguments": args, "files": {field: {"data": base64.b64encode(raw).decode(),
                                                          "mime_type": mime}}})
    assert response.status_code == 200, response.text
    assert completed == [base64.b64decode(calls[0][1]["data_base64"])]
    assert calls[1] == ("artifact_prepare_upload", {"size": len(completed[0]), "mime_type": mime, "storage": "local"})
    assert calls[2] == (tool, {**args, field: ARTIFACT})


def test_video_job_upload_status_and_private_range_download(studio):
    sid = add(studio)
    calls = service(studio.gw)
    base = "/api/mcp-tools/video"
    reply = studio.c.post(f"{base}/servers/{sid}/run", json={"tool": "video_create", "files": {
        "artifact_id": {"data": base64.b64encode(PNG_REAL).decode(), "mime_type": "image/png"}}})
    assert reply.status_code == 200, reply.text
    ticket = {"ticket": reply.json()["job"]}
    assert studio.c.post("/api/mcp-tools/photo/status", json=ticket).status_code == 404
    assert studio.c.post(f"{base}/status", json=ticket).json() == {"status": "running", "active": True, "error": ""}
    file = studio.c.post(f"{base}/status", json=ticket).json()["files"][0]
    assert file["mime"] == "video/mp4" and file["url"].startswith(f"{base}/files/")
    assert calls[0][0] == "artifact_upload" and calls[0][1]["mime_type"] == "image/png"
    assert calls[1:] == [("video_create", {"artifact_id": ARTIFACT}), ("job_status", {"job_id": JOB}),
                         ("job_status", {"job_id": JOB}), ("job_result", {"job_id": JOB})]
    ranged = studio.c.get(file["url"], headers={"Range": "bytes=0-9"})
    assert ranged.status_code == 206 and ranged.content == MP4[:10]
    assert ranged.headers["content-range"] == f"bytes 0-9/{len(MP4)}"
    assert ranged.headers["cache-control"] == "no-store"
    state.DB.execute("UPDATE users SET screen_lock=1, screen_lock_sections='[\"video\"]' WHERE login='owner'")
    state.DB.execute("UPDATE sessions SET seen=NULL")
    assert studio.c.get(file["url"]).status_code == 423
    assert studio.c.post(f"{base}/status", json=ticket).status_code == 423
    assert studio.c.get("/api/mcp-tools/photo").status_code == 200
    state.DB.execute("UPDATE users SET screen_lock=0 WHERE login='owner'")
    assert studio.c.put(f"/api/mcp/{sid}", json={"name": "Off", "url": URL, "enabled": False}).status_code == 200
    assert studio.c.get(base).json()["items"] == []
    assert studio.c.get(file["url"]).status_code == 404
    make_user(studio, "other")
    signin(studio, "other")
    assert studio.c.get(file["url"]).status_code == 404
    assert studio.c.post(f"{base}/status", json=ticket).status_code == 404
    assert studio.c.post(f"{base}/servers/{sid}/run", json={"tool": "video_create"}).status_code == 404


#: Пределы поля схемы → что принимает сервер (`check_bounds`) и чем страница их видит (`schemaLimits`, умолчание формы).
#: Одна таблица на обе стороны: браузерный `test_ui_section_limits.py` сверяет по ней страницу.
LIMIT_CASES = [
    # (случай, поле схемы, пробные значения, принимаются ли, умолчание у страницы)
    ("range", {"type": "number", "minimum": 1, "maximum": 600, "default": 3}, [0, 1, 600, 601, True, "5"],
     [False, True, True, False, False, False], 3),
    ("min_above_max", {"type": "number", "minimum": 50, "maximum": 10, "default": 999}, [5, 45, 999], [True] * 3, None),
    ("huge_enum", {"type": "string", "enum": ["832x1216", *(f"{n}x{n}" for n in range(99))]}, ["nope", "832x1216"],
     [True, True], None),
    ("long_enum_value", {"type": "string", "enum": ["a" * 81, "b"]}, ["c"], [True], None),
    ("astral_enum_value", {"type": "string", "enum": ["🛠" * 80], "default": "🛠" * 80},
     ["🛠" * 80, "🛠" * 79], [True, False], "🛠" * 80),
    ("default_out_of_range", {"type": "integer", "minimum": 1, "maximum": 60, "default": 999}, [60, 61], [True, False], None),
    ("over_limit", {"type": "number", "maximum": 10**7}, [5 * 10**6], [True], None),
    ("non_finite", {"type": "number", "minimum": 1, "maximum": float("inf")}, [0, 10**9], [True, True], None),
    ("text_bound", {"type": "number", "minimum": "1", "maximum": 10}, [0, 20], [True, True], None),
    ("enum", {"type": "string", "enum": ["1024x1024", "1344x768"], "default": "1344x768"}, ["1344x768", "999x999", True],
     [True, False, False], "1344x768"),
]


@pytest.mark.parametrize("case, prop, probes, accepted, default", LIMIT_CASES, ids=[case[0] for case in LIMIT_CASES])
def test_server_bounds_follow_the_page_limit_rules(case, prop, probes, accepted, default):
    tool = {"schema": {"properties": {"value": prop}}}

    def accepts(value):
        try:
            mcp_sections.check_bounds(tool, {"value": value})
        except HTTPException as exc:
            assert exc.status_code == 422
            return False
        return True

    assert [accepts(value) for value in probes] == accepted


def test_run_refuses_values_outside_schema(studio):
    sid = add(studio)
    calls = service(studio.gw, limits=True)
    video = f"/api/mcp-tools/video/servers/{sid}/run"
    for seconds in (601, 0, True, "5"):
        reply = studio.c.post(video, json={"tool": "video_estimate", "arguments": {"seconds": seconds}})
        assert reply.status_code == 422 and reply.json()["detail"]["message"] == "Значение «seconds» — от 1 до 600"
    reply = studio.c.post(f"/api/mcp-tools/photo/servers/{sid}/run",
                          json={"tool": "image_generate", "arguments": {"prompt": "p", "size": "999x999"}})
    assert reply.status_code == 422 and reply.json()["detail"]["message"] == "Значение «size» — не из списка инструмента"
    assert calls == []
    reply = studio.c.post(video, json={"tool": "video_estimate", "arguments": {"seconds": 600, "quality": "high"}})
    assert reply.json()["text"] == "Estimated time"
    assert calls == [("video_estimate", {"seconds": 600, "quality": "high"})]


def test_unavailable_mcp_does_not_hide_other_servers(studio):
    sid = add(studio)
    service(studio.gw)
    other = studio.c.post('/api/mcp', json={'name': 'Offline', 'url': URL + '-offline'}).json()
    reply = studio.c.get("/api/mcp-tools/photo").json()
    assert [server["id"] for server in reply["items"]] == [sid, other["id"]]
    assert reply["items"][0]["tools"][0]["name"] == "image_generate"
    assert reply["items"][1] == {"id": other["id"], "name": "Offline", "shared": False, "unavailable": True}


def test_overflow_in_one_tool_schema_keeps_the_servers_other_tools(studio):
    sid = add(studio)
    calls = service(studio.gw, broken_schema=True)
    base = "/api/mcp-tools/video"
    items = studio.c.get(base).json()["items"]
    assert [item["id"] for item in items] == [sid]
    assert [tool["name"] for tool in items[0]["tools"]] == ["video_estimate"]
    assert studio.c.post(f"{base}/servers/{sid}/run", json={"tool": "video_create"}).status_code == 409
    assert calls == []


def test_video_can_use_only_a_readable_photo_from_studio_history(studio):
    from test_lock_policy import IMAGE, owner

    uid = owner(studio)
    sid = add(studio)
    calls = service(studio.gw, limits=True)
    source = media.save(uid, PNG_REAL, "image/png", "source.png")
    state.DB.execute(IMAGE, ("image", uid, "flux", "source", 1))
    state.DB.execute("UPDATE images SET media_id=? WHERE id='image'", (source,))
    payload = {"tool": "video_estimate", "files": {"artifact_id": {"media_id": source}}, "arguments": {"seconds": 7}}
    route = f"/api/mcp-tools/video/servers/{sid}/run"
    assert studio.c.post(route, json={**payload, "arguments": {"seconds": 601}}).status_code == 422
    assert calls == []
    assert studio.c.post(route, json=payload).json()["text"] == "Estimated time"
    assert calls[0][0] == "artifact_upload"
    assert calls[1] == ("video_estimate", {"artifact_id": ARTIFACT, "seconds": 7})
    calls.clear()
    state.DB.execute("UPDATE users SET screen_lock=1, screen_lock_sections='[\"photo\"]' WHERE id=?", (uid,))
    state.DB.execute("UPDATE sessions SET seen=NULL")
    assert studio.c.post(route, json=payload).status_code == 423
    assert calls == []


def test_speech_uses_the_selected_studio_voice_sample(studio):
    from test_lock_policy import owner

    uid = owner(studio)
    sid = add(studio)
    calls = service(studio.gw, clone_models=True)
    sample = media.save(uid, WAV_FAKE, "audio/wav", "sample.wav")
    vid = "e" * 32
    state.DB.execute("INSERT INTO voices(id,user_id,name,media_id,ref_text,duration,created) VALUES (?,?,?,?,?,1,1)",
                     (vid, uid, "Voice sample", sample, "Voice reference text"))
    route = f"/api/mcp-tools/speech/servers/{sid}/run"
    payload = {"tool": "speech_synthesize", "arguments": {"text": "Read this", "model": "f5-tts"}, "voice_id": vid}
    assert studio.c.post(route, json={**payload, "arguments": {"text": "Read this", "model": "foreign"}}).status_code == 422
    assert calls == []
    assert studio.c.post(route, json=payload).json()["text"] == "Synthesized speech"
    assert calls[0] == ("artifact_upload", {"data_base64": base64.b64encode(WAV_FAKE).decode(), "mime_type": "audio/wav"})
    assert calls[1] == ("speech_synthesize", {"text": "Read this", "model": "f5-tts", "engine": "clone", "reference_artifact_id": ARTIFACT,
                                             "reference_text": "Voice reference text"})
    calls.clear()
    assert studio.c.post(route, json={**payload, "voice_id": "f" * 32}).status_code == 404
    assert calls == []


def test_catalog_keeps_photo_video_and_chat_models_separate(studio):
    add(studio)
    calls = service(studio.gw, catalogs=True)
    photo = studio.c.get("/api/mcp-tools/photo").json()["items"][0]["tools"][0]
    assert photo["models"] == ["photo-a"]
    video = studio.c.get("/api/mcp-tools/video").json()["items"][0]["tools"][0]
    assert video["schema"]["properties"]["model"]["enum"] == ["wan", "h3"]
    chat = studio.c.get("/api/mcp-tools/chat").json()["items"][0]
    assert chat["shared"] is False
    assert chat["models"] == ["chat-a", "chat-b"]
    assert calls == [("services_list", {}), ("models_list", {})]


def test_shared_mcp_model_selection_filters_sections_and_is_enforced_for_members(studio):
    add_gateway(studio)
    calls = service(studio.gw, catalogs=True,
                    translate_schema={"model": {"type": "string", "enum": ["tr-a", "tr-b"], "default": "tr-a"}})
    make_user(studio, "admin", is_admin=True)
    make_user(studio, "member")
    signin(studio, "admin")
    made = studio.c.post("/api/admin/shared/mcp", json={"name": "Shared MCP", "url": URL, "token": TOKEN})
    assert made.status_code == 201, made.text
    sid = made.json()["id"]
    path = f"/api/mcp-tools/servers/{sid}/models"

    def select(section, models):
        return studio.c.put(f"{path}/{section}?shared=true", json={"models": models})

    setup = studio.c.get(path + "?shared=true").json()
    assert setup["sections"]["chat"] == {"available": ["chat-a", "chat-b"], "selected": None}
    assert setup["sections"]["photo"]["available"] == ["photo-a"]
    assert select("chat", ["chat-b"]).status_code == 204
    assert select("translate", ["tr-b"]).status_code == 204
    assert select("video", []).status_code == 204
    assert studio.c.get(path + "?shared=true").json()["sections"]["chat"]["selected"] == ["chat-b"]
    assert select("chat", [" bad-id"]).status_code == 422

    signin(studio, "member")
    assert studio.c.get(path + "?shared=true").status_code == 403
    assert select("chat", None).status_code == 403
    assert studio.c.put(f"{path}/chat", json={"models": None}).status_code == 404
    chat, = studio.c.get("/api/mcp-tools/chat").json()["items"]
    assert chat["models"] == ["chat-b"]
    assert studio.c.post("/api/chats", json={"mcp_model_sid": sid, "model": "chat-a"}).status_code == 409
    assert studio.c.get("/api/mcp-tools/video").json()["items"] == []
    assert studio.c.get("/api/mcp-tools/photo").json()["items"][0]["tools"][0]["models"] == ["photo-a"]
    translation, = studio.c.get("/api/mcp-tools/translate").json()["items"][0]["tools"]
    assert translation["schema"]["properties"]["model"] == {"type": "string", "enum": ["tr-b"], "default": "tr-b"}
    run = f"/api/mcp-tools/translate/servers/{sid}/run"
    args = {"text": "test", "source_lang": "en", "target_lang": "ru"}
    assert studio.c.post(run, json={"tool": "text_translate", "arguments": {**args, "model": "tr-a"}}).status_code == 422
    assert studio.c.post(run, json={"tool": "text_translate", "arguments": args}).status_code == 200
    assert [arguments["model"] for name, arguments in calls if name == "text_translate"] == ["tr-b"]

    signin(studio, "admin")
    assert select("chat", None).status_code == 204
    assert studio.c.get("/api/mcp-tools/chat").json()["items"][0]["models"] == ["chat-a", "chat-b"]
    assert studio.c.delete(f"/api/admin/shared/mcp/{sid}").status_code == 204
    assert state.DB.execute("SELECT COUNT(*) FROM mcp_section_models WHERE server_id=?", (sid,)).fetchone()[0] == 0


def test_mixed_gateway_models_use_the_services_declaration(studio):
    sid = add(studio)
    chat_names = ["qwen-27b", "qwen-native", "qwen-27b-fast", "qwen-native-fast"]
    groups = [
        {"gateway_path": "/v1/messages", "names": chat_names[:2]},
        {"gateway_path": "/v1/embeddings", "names": ["vectors", "vectors-version"]},
        {"gateway_path": "/v1/rerank", "names": ["ranker", "ranker-version"]},
        {"gateway_path": "/pages/ocr", "names": ["reader", "reader-version"]},
        {"gateway_path": "/speech/transcriptions", "names": ["recognizer"]},
    ]
    other_names = [name for group in groups[1:] for name in group["names"]]
    calls = service(studio.gw, catalogs=True, catalog_results={
        "models_list": {"data": [{"id": model} for model in chat_names + other_names]},
        "services_list": {"declarations": {"llm": {"object": "limits", "services": groups}}},
    })
    catalog = studio.c.get("/api/mcp-tools/chat").json()["items"][0]
    assert catalog["models"] == chat_names
    chosen = {"mcp_model_sid": sid, "model": "qwen-27b-fast"}
    created = studio.c.post("/api/chats", json=chosen)
    assert created.status_code == 201, created.text
    path = f"/api/chats/{created.json()['id']}"
    for method, url in ((studio.c.post, "/api/chats"), (studio.c.patch, path)):
        refused = method(url, json={**chosen, "model": "reader"})
        assert refused.status_code >= 400, refused.text
    assert all(name != "llm_ask" for name, _ in calls)


def test_vllm_chat_catalog_excludes_models_from_inactive_profiles(studio):
    sid = add(studio)
    active = ["qwen-27b", "qwen-flash-next"]
    fast = "qwen-27b-fast"
    inactive = ["qwen3.8-27b-abl", "qwen3.8-27b-abl-fast"]
    runtime = {"service": "deployment", "gateway_path": "/v1/messages", "names": [active[0], *inactive], "complete": True}
    calls = service(studio.gw, catalogs=True, catalog_results={
        "models_list": {"data": [{"id": name} for name in [*active, fast, *inactive, "emb-ru"]]},
        "services_list": {"declarations": {"llm": {"object": "limits", "services": [
            runtime,
            {"service": "embeddings", "gateway_path": "/v1/embeddings", "names": ["emb-ru"]},
        ]}}},
    })
    previous = {"mcp_model_sid": sid, "model": inactive[-1]}
    created = studio.c.post("/api/chats", json=previous)
    assert created.status_code == 201
    path = f"/api/chats/{created.json()['id']}"
    runtime["names"] = [*active, fast]

    catalog = studio.c.get("/api/mcp-tools/chat").json()["items"][0]
    assert catalog["models"] == [*active, fast]
    r = studio.c.post(path + "/turns", json={"text": "hello"})
    assert r.status_code == 409 and "Выберите другую модель" in r.json()["detail"]["message"]
    assert all(name != "llm_ask" for name, _ in calls)
    assert studio.c.patch(path, json={**previous, "model": fast}).status_code == 200
    assert "Reply from MCP" in studio.c.post(path + "/turns", json={"text": "hello"}).text


@pytest.mark.parametrize(("model_schema", "expected"), [
    ({"type": "string"}, ["confirmed", "default"]),
    ({"type": "string", "enum": ["allowed", "embedding"]}, ["allowed"]),
    ({"type": "string", "const": "allowed"}, ["allowed"]),
])
def test_mcp_chat_models_follow_the_tool_schema_and_catalog_metadata(studio, model_schema, expected):
    add(studio)
    service(studio.gw, catalogs=True, chat_model=model_schema, catalog_results={
        "models_list": {"data": [{"id": "confirmed", "model_info": {"mode": "chat"}},
                                 {"id": "default"}, {"id": "allowed"}, {"id": "unknown"},
                                 {"id": "embedding", "mode": "embedding"}]},
        "services_list": {"services": {"llm": {"model": "default"}}},
    })
    assert studio.c.get("/api/mcp-tools/chat").json()["items"][0]["models"] == expected


def test_recorded_jobs_and_results_are_owned_and_survive_independent_runs(studio):
    sid = add(studio)
    service(studio.gw)
    route = f"/api/mcp-tools/photo/servers/{sid}/run"
    for prompt in ("a red cup", "a blue plate"):
        reply = studio.c.post(route, json={"tool": "image_generate", "record": True,
                                           "arguments": {"prompt": prompt, "size": "832x1216", "seed": 12345}})
        assert reply.status_code == 200, reply.text
        assert reply.json()["history"]["status"] == "completed"
    items = studio.c.get("/api/mcp-tools/photo/history").json()["items"]
    assert [row["prompt"] for row in items] == ["a blue plate", "a red cup"]
    gallery = studio.c.get("/api/images").json()["items"]
    assert {photo["prompt"] for photo in gallery} == {"a blue plate", "a red cup"}
    assert all(photo["state"] == "done" and photo["media_id"] for photo in gallery)
    latest = studio.c.get("/api/images?limit=1").json()["items"][0]
    older = studio.c.get("/api/images", params={"before": latest["created"], "before_id": latest["id"]}).json()["items"]
    assert len(older) == 1 and older[0]["id"] != latest["id"]
    saved = studio.c.get("/api/images/" + latest["id"]).json()
    assert saved["media_id"] == latest["media_id"]
    assert saved["chain"][0]["prompt"] == saved["prompt"]
    assert saved["chain"][0]["seed"] == 12345 and saved["size"] == "832x1216"
    assert saved["mcp_server_id"] == sid and saved["mcp_tool"] == "image_generate"
    first = "/api/mcp-tools/photo/history/" + items[1]["id"]
    url = studio.c.get(first).json()["result"]["files"][0]["url"]
    assert studio.c.get(url).content == PNG_REAL
    assert studio.c.get("/api/my-files/servers").json() == [{"sid": 0, "name": "Студия", "local": True}]
    files = studio.c.post("/api/my-files/0/list", json={"path": ""}).json()["entries"]
    assert len(files) == 2 and all(file["section"] == "photo" for file in files)
    assert studio.c.get(files[0]["preview"]["url"]).content == PNG_REAL
    make_user(studio, "other-history")
    signin(studio, "other-history")
    other = add(studio)
    blocked = studio.c.post(f"/api/mcp-tools/photo/servers/{other}/run",
                            json={"photo_job_id": saved["mcp_job_id"], "tool": "image_generate",
                                  "arguments": {"prompt": saved["prompt"]}})
    assert blocked.status_code == 404
    assert studio.c.get(first).status_code == 404
    assert studio.c.get(url).status_code == 404
    assert studio.c.post("/api/my-files/0/list", json={"path": ""}).json()["entries"] == []


def test_background_photo_series_appears_in_gallery_and_deletes_individual_files(studio):
    sid = add(studio)
    service(studio.gw, photo_job=True)

    async def artifact(_request):
        return httpx.Response(200, content=PNG_REAL)

    studio.gw.on[PATH] = studio.gw.on["/artifacts/art_" + "3" * 32 + "/content"] = artifact
    route = f"/api/mcp-tools/photo/servers/{sid}/run"
    body = {"tool": "image_generate", "record": True, "arguments": {"prompt": "a cup", "model": "photo-b", "n": 2}}
    job = studio.c.post(route, json=body).json()["history"]
    rid = job["id"]
    pending = studio.c.get("/api/images/" + rid).json()
    assert pending["state"] == "queued" and pending["media_id"] is None
    assert [item["id"] for item in studio.c.get("/api/jobs").json()["running"]] == [rid]
    assert studio.c.delete("/api/images/" + rid).status_code == 409
    for _ in range(2):
        row = state.DB.execute("SELECT * FROM mcp_section_jobs WHERE id = ?", (rid,)).fetchone()
        asyncio.run(mcp_sections.refresh_history(row))
    photos = studio.c.get("/api/images?model=photo-b").json()["items"]
    assert len(photos) == 2 and all(p["mcp_job_id"] == rid and p["state"] == "done" for p in photos)
    assert [item["id"] for item in studio.c.get("/api/jobs").json()["finished"]] == [rid]
    polled = studio.c.get("/api/images/" + rid)
    assert polled.status_code == 200 and polled.json()["id"] in {p["id"] for p in photos}
    first, second = ["/api/images/" + p["id"] for p in photos]
    share = studio.c.post(first + "/share", json={"pin": "0123"})
    assert share.status_code == 201, share.text
    credentials = {"token": urlsplit(share.json()["url"]).fragment, "pin": "0123"}
    snapshot = studio.c.post("/share/unlock", json=credentials)
    assert snapshot.json()["item"]["file"]["file"] == photos[0]["media_id"]
    state.DB.execute("UPDATE mcp_servers SET protected = 1 WHERE id = ?", (sid,))
    assert studio.c.post("/share/unlock", json=credentials).status_code == 404
    assert studio.c.post(second + "/share", json={"pin": "0123"}).json()["detail"]["code"] == "protected"
    state.DB.execute("DELETE FROM mcp_servers WHERE id=?", (sid,))
    assert studio.c.post("/share/unlock", json=credentials).status_code == 404
    assert studio.c.post(second + "/share", json={"pin": "0123"}).json()["detail"]["code"] == "protected"
    import takeout
    uid = row["user_id"]
    assert mcp_sections.protected_policy.media_is_protected(uid, photos[0]["media_id"])
    assert not state.DB.execute(takeout.MCP_PHOTOS).fetchall()
    with pytest.raises(HTTPException) as refusal:
        mcp_sections.protected_policy.require_media(uid, False, photos[1]["media_id"])
    assert refusal.value.detail["code"] == "protected"
    assert studio.c.delete(first).status_code == 204
    assert studio.c.get(first).status_code == 404
    assert studio.c.get(second).json()["state"] == "done"
    trash = f"/api/trash/mcp_photo_trash/{photos[0]['id']}"
    assert studio.c.post(trash + "/restore").status_code == 204
    assert studio.c.get(first).status_code == 200
    assert studio.c.delete(first).status_code == 204
    assert studio.c.request("DELETE", trash, json={"password": "password-123"}).status_code == 204
    assert not state.DB.execute("SELECT 1 FROM chat_shares WHERE item_id = ?", (photos[0]["id"],)).fetchone()
    history = studio.c.get("/api/mcp-tools/photo/history/" + rid).json()
    remaining = "/api/media/" + photos[1]["media_id"]
    assert [f["url"] for f in history["result"]["files"]] == [remaining]
    assert studio.c.get(remaining).content == PNG_REAL


def test_retry_downloads_only_the_missing_mcp_artifact(studio):
    sid = add(studio)
    calls = service(studio.gw, photo_job=True)
    second = "/artifacts/art_" + "3" * 32 + "/content"
    attempts = []

    async def artifact(request):
        attempts.append(request.url.path)
        return httpx.Response(200, content=b"" if attempts.count(second) == 1 and request.url.path == second else PNG_REAL)

    studio.gw.on[PATH] = studio.gw.on[second] = artifact
    route = f"/api/mcp-tools/photo/servers/{sid}/run"
    body = {"tool": "image_generate", "record": True, "arguments": {"prompt": "a cup", "model": "photo-b", "n": 2}}
    rid = studio.c.post(route, json=body).json()["history"]["id"]
    for _ in range(2):
        row = state.DB.execute("SELECT * FROM mcp_section_jobs WHERE id = ?", (rid,)).fetchone()
        asyncio.run(mcp_sections.refresh_history(row))
    path = f"/api/mcp-tools/photo/history/{rid}"
    first = studio.c.get(path).json()
    assert first["retry_files"] == 1 and len(first["result"]["files"]) == 1
    assert "retry_artifacts" not in first["result"]
    original = state.DB.execute("SELECT result FROM mcp_section_jobs WHERE id=?", (rid,)).fetchone()[0]
    state.DB.execute("UPDATE mcp_section_jobs SET result=json_remove(result, '$.files') WHERE id=?", (rid,))
    assert studio.c.post(path + "/retry-files").status_code == 409
    state.DB.execute("UPDATE mcp_section_jobs SET result=? WHERE id=?", (original, rid))
    response = studio.c.post(path + "/retry-files")
    assert response.status_code == 200, response.text
    final = response.json()
    assert [file["url"] for file in final["result"]["files"]][:1] == [first["result"]["files"][0]["url"]]
    assert len({file["url"] for file in final["result"]["files"]}) == 2 and "retry_files" not in final
    assert attempts == [PATH, second, second]
    assert len([name for name, _ in calls if name == "image_generate"]) == 1


def test_mcp_photo_brush_validates_the_mask_and_retains_it_until_the_last_result_is_purged(studio):
    sid = add(studio)
    calls = service(studio.gw, photo_mask=True)
    route = f"/api/mcp-tools/photo/servers/{sid}/run"

    original = studio.c.post(route, json={"tool": "image_generate", "record": True, "arguments": {"prompt": "a cup"}})
    assert original.status_code == 200, original.text
    (source,) = studio.c.get("/api/images").json()["items"]
    source_id = source["media_id"]
    selection = Image.new("L", (64, 48))

    def file():
        output = io.BytesIO()
        selection.save(output, format="PNG")
        return {"data": base64.b64encode(output.getvalue()).decode()}

    body = {"tool": "image_edit", "record": True, "arguments": {"prompt": "change the handle"},
            "files": {"mask_artifact_id": file(), "artifact_id": {"media_id": source_id}}}
    refused = studio.c.post(route, json=body)
    assert refused.status_code == 400 and "выделите кистью" in refused.json()["detail"]["message"], refused.text
    assert [name for name, _ in calls] == ["image_generate"]

    selection.putpixel((16, 16), 255)
    body["files"]["mask_artifact_id"] = file()
    edit = studio.c.post(route, json=body)
    assert edit.status_code == 200, edit.text
    photos = studio.c.get("/api/images").json()["items"]
    assert len(photos) == 2
    edited = next(photo for photo in photos if photo["mcp_job_id"] == edit.json()["history"]["id"])
    mask_id = edited["mask_media_id"]
    assert mask_id and edited["kind"] == "brush"
    body["photo_job_id"] = edited["mcp_job_id"]
    body["files"]["mask_artifact_id"] = {"media_id": mask_id}
    repeat = studio.c.post(route, json=body)
    assert repeat.status_code == 200, repeat.text
    photos = studio.c.get("/api/images").json()["items"]
    assert len(photos) == 3
    repeated = next(photo for photo in photos if photo["mcp_job_id"] == repeat.json()["history"]["id"])
    assert repeated["mask_media_id"] == mask_id

    def purge(photo):
        assert studio.c.delete(f"/api/images/{photo['id']}").status_code == 204
        trash = f"/api/trash/mcp_photo_trash/{photo['id']}"
        assert studio.c.request("DELETE", trash, json={"password": "password-123"}).status_code == 204
        assert studio.c.get(f"/api/mcp-tools/photo/history/{photo['mcp_job_id']}").status_code == 404

    purge(edited)
    assert studio.c.get(f"/api/media/{mask_id}").status_code == 200
    purge(repeated)
    assert studio.c.get(f"/api/media/{mask_id}").status_code == 404
    assert studio.c.get(f"/api/media/{source_id}").status_code == 200


@pytest.mark.integration
def test_durable_video_job_copies_artifact_in_background(studio):
    sid = add(studio)
    calls = service(studio.gw, catalogs=True)

    async def artifact(_request):
        return httpx.Response(200, content=MP4)

    studio.gw.on[PATH] = artifact
    body = {"tool": "video_create", "record": True, "arguments": {"model": "h3", "prompt": "turn slowly", "seconds": 5, "seed": 17},
            "files": {"artifact_id": {"data": base64.b64encode(PNG_REAL).decode(), "mime_type": "image/png"}}}
    response = studio.c.post(f"/api/mcp-tools/video/servers/{sid}/run", json=body)
    assert response.status_code == 200, response.text
    job = response.json()["history"]
    assert job["active"] and job["model"] == "h3"
    queued = studio.c.get("/api/videos?model=h3").json()["items"]
    assert [(clip["id"], clip["state"]) for clip in queued] == [(job["id"], "queued")]
    assert queued[0]["source_media_id"] and not queued[0]["media_id"]
    other = studio.c.get("/api/mcp-tools/video/history?without_clips=true").json()
    assert other["items"] == [] and other["active"]["id"] == job["id"]
    assert studio.c.delete("/api/videos/" + job["id"]).status_code == 409
    for expected in ("in_progress", "done"):
        row = state.DB.execute("SELECT * FROM mcp_section_jobs WHERE id = ?", (job["id"],)).fetchone()
        asyncio.run(mcp_sections.refresh_history(row))
        viewed = studio.c.get("/api/videos/" + job["id"]).json()
        assert viewed["state"] == expected
    studio.gw.on.pop(PATH)
    result = studio.c.get("/api/mcp-tools/video/history/" + job["id"]).json()
    assert result["status"] == "completed" and result["active"] is False
    assert studio.c.get("/api/mcp-tools/video/history?without_clips=true").json() == {
        "items": [], "next": None, "active": None}
    assert studio.c.get(result["result"]["files"][0]["url"]).content == MP4
    assert viewed["prompt"] == "turn slowly" and viewed["seconds"] == 5
    assert viewed["chain"][-1]["prompt"] == "turn slowly"
    assert studio.c.get("/api/media/" + viewed["source_media_id"]).status_code == 200
    assert [entry["name"] for entry in studio.c.post("/api/my-files/0/list", json={"path": ""}).json()["entries"]] == ["video.mp4"]

    path = "/api/videos/" + viewed["id"]
    new = studio.c.post(path + "/repeat", json={"count": 2})
    assert new.status_code == 201, new.text
    assert len(new.json()["items"]) == 2
    repeated = [params for name, params in calls if name == "video_create"][1:]
    assert repeated == [{"artifact_id": ARTIFACT, "prompt": "turn slowly", "model": "h3", "seconds": 5}] * 2
    assert all(clip["source_media_id"] == viewed["source_media_id"] for clip in new.json()["items"])

    share = studio.c.post(path + "/share", json={"pin": "0123"})
    assert share.status_code == 201, share.text
    credentials = {"token": urlsplit(share.json()["url"]).fragment, "pin": "0123"}
    opened = studio.c.post("/share/unlock", json=credentials)
    assert opened.json()["item"]["prompt"] == "turn slowly"
    assert studio.c.delete(path).status_code == 204
    assert studio.c.post("/share/unlock", json=credentials).status_code == 404
    trash = "/api/trash/mcp_video_trash/" + viewed["id"]
    assert studio.c.post(trash + "/restore").status_code == 204
    assert studio.c.get(path).status_code == 200
    assert studio.c.delete(path).status_code == 204
    assert studio.c.request("DELETE", trash, json={"password": "password-123"}).status_code == 204
    assert studio.c.get("/api/media/" + viewed["media_id"]).status_code == 404
    assert studio.c.get("/api/media/" + viewed["source_media_id"]).status_code == 200  # retained by the repeats


def test_legacy_mcp_video_results_are_listed_and_owner_scoped(studio):
    uid = make_user(studio, "video-owner")
    signin(studio, "video-owner")
    sid = add(studio)
    stamp = mcp_sections.mcp_sources.stamp(state.DB.execute("SELECT secret_enc FROM mcp_servers WHERE id = ?", (sid,)).fetchone()[0])
    calls = service(studio.gw, catalogs=True)
    preview = "640×640, 5 с (1 отрезк.), seed 424648865. Запрос для Wan: expanded prompt."
    files = [media.save(uid, MP4, "video/mp4", f"clip-{number}.mp4") for number in range(2)]
    legacy_id = "e" * 32
    result = {"text": preview, "files": [{"url": f"/api/media/{mid}", "mime": "video/mp4"} for mid in files]}
    state.DB.execute("INSERT INTO mcp_section_jobs(id, user_id, section, server_id, server, tool, model, prompt, "
                     "created, stamp, status, result) VALUES (?, ?, 'video', ?, 'Spark', 'video_create', '', ?, ?, ?, 'completed', ?)",
                     (legacy_id, uid, sid, "original prompt", studio.clock[0], stamp, json.dumps(result)))
    state.DB.executemany("INSERT INTO mcp_section_files(job_id, user_id, media_id) VALUES (?, ?, ?)",
                         [(legacy_id, uid, mid) for mid in files])
    opts = {"model": "wan", "limit": 1}
    first, = studio.c.get("/api/videos", params=opts).json()["items"]
    second, = studio.c.get("/api/videos", params=opts | {"before": first["created"], "before_id": first["id"]}).json()["items"]
    assert {first["id"], second["id"]} == set(files)
    assert studio.c.get("/api/videos", params=opts | {"after": second["created"], "after_id": second["id"]}).json()["items"] == [first]
    assert (first["prompt"], first["seconds"], first["seed"], first["size"]) == ("original prompt", 5, 424648865, "640×640")
    path = "/api/videos/" + first["id"]
    step = studio.c.get(path).json()["chain"][-1]
    assert step["media_id"] == first["media_id"] and not step.get("gone")
    make_user(studio, "other-video")
    signin(studio, "other-video")
    assert studio.c.get(path).status_code == studio.c.delete(path).status_code == 404
    assert studio.c.get("/api/videos").json()["items"] == []
    signin(studio, "video-owner")
    assert studio.c.post(path + "/repeat", json={}).status_code == 409
    assert studio.c.delete(path).status_code == 204
    assert [clip["id"] for clip in studio.c.get("/api/videos").json()["items"]] == [second["id"]]
    assert studio.c.get("/api/media/" + second["id"], headers={"Range": "bytes=0-9"}).content == MP4[:10]
    source = {"data": base64.b64encode(PNG_REAL).decode(), "mime_type": "image/png"}
    repeat = studio.c.post("/api/videos/" + second["id"] + "/repeat", json={"count": 2, "source": source})
    assert repeat.status_code == 201, repeat.text
    assert len(repeat.json()["items"]) == 2
    assert len({clip["source_media_id"] for clip in repeat.json()["items"]}) == 1
    assert [args for name, args in calls if name == "video_create"] == [
        {"artifact_id": ARTIFACT, "prompt": "original prompt", "seconds": 5}] * 2


def test_video_mcp_cancel_uses_the_regular_gallery_route(studio):
    sid = add(studio)
    calls = service(studio.gw, catalog_results={"job_cancel": {"status": "cancelled"}})
    payload = {"tool": "video_create", "record": True, "files": {"artifact_id": {
        "data": base64.b64encode(PNG_REAL).decode(), "mime_type": "image/png",
    }}}
    queued = studio.c.post(f"/api/mcp-tools/video/servers/{sid}/run", json=payload)
    assert queued.status_code == 200, queued.text
    path = f"/api/videos/{queued.json()['history']['id']}"
    cancelled = studio.c.post(path + "/cancel")
    assert cancelled.status_code == 200 and cancelled.json()["state"] == "cancelled", cancelled.text
    assert calls[-1] == ("job_cancel", {"job_id": JOB})
    assert studio.c.get(path).json()["state"] == "cancelled"


def test_chat_model_uses_mcp_and_saves_normal_conversation(studio):
    sid = add(studio)
    calls = service(studio.gw, catalogs=True)
    created = studio.c.post("/api/chats", json={"mcp_model_sid": sid, "model": "chat-b"})
    assert created.status_code == 201, created.text
    row = created.json()
    assert row["mcp_model_sid"] == sid and row["connection_id"] is None
    path = "/api/chats/" + row["id"]
    sent = studio.c.post(path + "/turns", json={"text": "hello", "request_id": "mcp-chat-first-message"})
    assert sent.status_code == 200 and "Reply from MCP" in sent.text, sent.text
    assert any(name == "llm_ask" and args["model"] == "chat-b" for name, args in calls)
    assert [m["content"] for m in studio.c.get(path).json()["messages"]] == ["hello", "Reply from MCP"]
    another = studio.c.post(path + "/turns", json={"text": "follow-up"})
    assert another.status_code == 200
    sent = [args["messages"] for name, args in calls if name == "llm_ask"][-1]
    assert [m["content"] for m in sent[-3:]] == ["hello", "Reply from MCP", "follow-up"]


@pytest.mark.parametrize("metadata, limit", [
    ({"max_input_tokens": 131072}, 131072),
    ({"max_input_tokens": 1048576}, 1048576),
    ({"max_model_len": 262144}, 262144),
    ({"model_info": {"max_input_tokens": 98304}}, 98304),
])
def test_mcp_chat_estimate_reads_and_reuses_the_model_window(studio, metadata, limit):
    sid = add(studio)
    calls = service(studio.gw, catalogs=True, catalog_results={
        "models_list": {"data": [{"id": "chat-b", "mode": "chat", **metadata}]},
    })
    created = studio.c.post("/api/chats", json={"mcp_model_sid": sid, "model": "chat-b"})
    assert created.status_code == 201, created.text
    path = f"/api/chats/{created.json()['id']}/estimate"
    for text in ("", "Продолжить ответ"):
        estimate = studio.c.post(path, json={"text": text})
        assert estimate.status_code == 200 and estimate.json()["limit"] == limit, estimate.text
    assert [name for name, _ in calls].count("models_list") == 1


def test_mcp_chat_reports_response_speed_for_a_single_result(studio, no_pings):
    from test_chat import messages, new_chat, sse
    sid = add(studio)
    service(studio.gw, catalogs=True, catalog_results={"llm_ask": {"id": JOB}, "job_status": {"status": "completed"}})
    original = studio.gw.on["/mcp"]

    async def gateway(request):
        body = json.loads(request.content)
        if body.get("params", {}).get("name") == "job_result":
            studio.clock[0] += 2.5
            data = {"choices": [{"message": {"content": "Ответ"}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 100, "completion_tokens": 25}}
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"],
                                             "result": {"structuredContent": {"result": data}}})
        return await original(request)

    studio.gw.on["/mcp"] = gateway
    chat_id = new_chat(studio, mcp_model_sid=sid, model="chat-b")
    result = studio.c.post(f"/api/chats/{chat_id}/turns", json={"text": "Вопрос"})
    events = sse(result, metrics=True)
    assert events[-1][0] == "done", events
    assert events[-1][1]["gen_ms"] == 2500
    assert messages(studio, chat_id)[-1]["usage"] == {"in": 100, "out": 25}


def test_chat_mcp_runs_studio_tools_and_forwards_reasoning(studio, monkeypatch):
    import chat_stream
    sid = add(studio)
    calls = service(studio.gw, catalogs=True,
                    chat_sampling={"tools": {"type": "array"},
                                   "reasoning_effort": {"type": "string", "enum": ["low", "medium", "high"]}},
                    catalog_results={"internal_action": {"text": "Result from the tool"}})
    original = studio.gw.on["/mcp"]

    async def upstream(request):
        body = json.loads(request.content)
        params = body.get("params", {})
        if params.get("name") != "llm_ask":
            return await original(request)
        args = params["arguments"]
        calls.append(("llm_ask", args))
        last = args["messages"][-1]
        if last.get("tool_call_id") == "ask-test":
            assert json.loads(last["content"]) == {"question": "Which option?", "answer": "First"}
            message, ending = {"content": "Answer using the tool"}, "stop"
        elif last.get("tool_call_id") == "web-test":
            assert args["messages"][-2]["tool_call_id"] == "call-test"
            assert "Result from the tool" in args["messages"][-2]["content"]
            assert "Download Python" in last["content"]
            message, ending = {"content": None, "tool_calls": [{"id": "ask-test", "type": "function",
                "function": {"name": "ask_user", "arguments": '{"question":"Which option?","options":["First","Second"]}'}}]}, "tool_calls"
        else:
            tool_name = next(spec["function"]["name"] for spec in args["tools"]
                             if spec["function"]["name"].endswith("internal_action"))
            assert "web_search" in {spec["function"]["name"] for spec in args["tools"]}
            message, ending = {"content": None, "tool_calls": [
                {"id": "call-test", "type": "function", "function": {"name": tool_name, "arguments": "{}"}},
                {"id": "web-test", "type": "function", "function": {"name": "web_search", "arguments": '{"query":"python"}'}},
            ]}, "tool_calls"
        result = {"choices": [{"message": message, "finish_reason": ending}]}
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": {"structuredContent": result}})

    studio.gw.on["/mcp"] = upstream
    assert studio.c.put("/api/me/exa-key", json={"key": "exa-test-key"}).status_code == 204
    created = studio.c.post("/api/chats", json={"mcp_model_sid": sid, "model": "chat-b"}).json()
    assert created["mcp_ok"] and created["effort_ok"] and "search" in created["web_tools"]
    path = "/api/chats/" + created["id"]
    assert studio.c.patch(path, json={"mcp_ids": [sid], "web": True, "effort": "high"}).status_code == 200
    sent = studio.c.post(path + "/turns", json={"text": "Use the tool"})
    assert sent.status_code == 200 and "event: pending" in sent.text, sent.text
    pending = studio.c.get(path).json()["messages"][-1]["pending"]
    assert studio.c.patch(path, json={"sampling": {"reasoning_effort": "low"}}).status_code == 200
    async def current_window(uid, server, model):
        assert server == sid and model == "chat-b"
        return 65536
    observed = []
    original_run = chat_stream.StreamTask.run
    async def resumed_run(task):
        observed.append((task.limit, task.sampling["reasoning_effort"]))
        await original_run(task)
    monkeypatch.setattr(mcp_sections, "chat_model_window", current_window)
    monkeypatch.setattr(chat_stream.StreamTask, "run", resumed_run)
    resumed = studio.c.post(f"{path}/pending/{pending['id']}",
                            json={"action": "answer", "answer": "First", "request_id": "answer-for-mcp-chat"})
    assert resumed.status_code == 200 and "Answer using the tool" in resumed.text, resumed.text
    assert ("internal_action", {}) in calls
    rounds = [args for name, args in calls if name == "llm_ask"]
    assert observed == [(65536, "low")]
    assert [args["reasoning_effort"] for args in rounds] == ["high", "high", "low"]
    assert not studio.gw.chat_requests


@pytest.mark.parametrize("completion, status", [
    pytest.param("}</style></html>", "done", id="continuation"),
    pytest.param("x" * 60_001 + "}</style></html>", "done", id="long-continuation"),
    pytest.param("", "error", id="empty-continuation"),
])
def test_chat_mcp_preserves_and_continues_truncated_output(studio, completion, status):
    sid = add(studio)
    partial = "<html><style>body{"
    replies = iter([(partial, "length"), (completion, "stop")])
    calls = service(studio.gw, catalogs=True,
                    chat_sampling={"max_tokens": {"type": "integer", "minimum": 1, "maximum": 16000},
                                   "reasoning_effort": {"type": "string", "enum": ["none", "high"]}},
                    catalog_results={"llm_ask": {"id": JOB}, "job_status": {"status": "completed"}})
    original = studio.gw.on["/mcp"]

    async def upstream(request):
        body = json.loads(request.content)
        if body.get("params", {}).get("name") != "job_result":
            return await original(request)
        text, ending = next(replies)
        result = {"choices": [{"message": {"content": text}, "finish_reason": ending}],
                  "usage": {"prompt_tokens": 10, "completion_tokens": 12}}
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"],
                                         "result": {"structuredContent": {"result": result}}})

    studio.gw.on["/mcp"] = upstream
    opened = studio.c.post("/api/chats", json={"mcp_model_sid": sid, "model": "chat-b"})
    assert opened.status_code == 201
    path = "/api/chats/" + opened.json()["id"]
    assert studio.c.post(path + "/turns", json={"text": "Build an HTML page"}).status_code == 200
    answer = studio.c.get(path).json()["messages"][-1]
    assert answer["status"] == status
    assert answer["content"] == partial + (completion or "\n\n[ответ обрезан пределом длины модели]")
    assert answer["usage"] == {"in": 20, "out": 24}
    first, follow_up = [args for name, args in calls if name == "llm_ask"]
    assert first["max_tokens"] == follow_up["max_tokens"] == 16000
    assert first["reasoning_effort"] == follow_up["reasoning_effort"] == "high"
    assert follow_up["messages"][-2]["content"] == partial


def test_chat_mcp_preserves_the_partial_answer_after_a_backend_abort(studio):
    from test_chat import messages, new_chat, sse
    sid = add(studio)
    result = {"choices": [{"message": {"content": "Начало ответа"}, "finish_reason": "abort"}]}
    calls = service(studio.gw, catalogs=True, catalog_results={"llm_ask": result})
    cid = new_chat(studio, mcp_model_sid=sid, model="chat-b")

    events = sse(studio.c.post(f"/api/chats/{cid}/turns", json={"text": "Вопрос"}))
    assert events[-1] == ("error", {"message": "модель оборвала ответ"})
    answer = messages(studio, cid)[-1]
    assert (answer["status"], answer["content"]) == ("error", "Начало ответа")
    assert [name for name, _ in calls].count("llm_ask") == 1


def test_chat_mcp_sends_only_advertised_sampling_overrides(studio):
    sid = add(studio)
    calls = service(studio.gw, catalogs=True, chat_sampling={"temperature": {"type": "number", "maximum": 1}})
    item = studio.c.get("/api/mcp-tools/chat").json()["items"][0]
    assert item["sampling"] == ["temperature"]
    settings = {"temperature": 0, "top_p": 0.8}
    created = studio.c.post("/api/chats", json={"mcp_model_sid": sid, "model": "chat-b", "sampling": settings})
    assert created.status_code == 201 and created.json()["sampling"] == settings
    path = "/api/chats/" + created.json()["id"]
    assert "Reply from MCP" in studio.c.post(path + "/turns", json={"text": "hello"}).text
    sent = [args for name, args in calls if name == "llm_ask"][-1]
    assert sent["temperature"] == 0 and "top_p" not in sent
    assert "max_tokens" not in sent
    assert studio.c.patch(path, json={"sampling": None}).json()["sampling"] == {}
    assert "Reply from MCP" in studio.c.post(path + "/turns", json={"text": "again"}).text
    assert "temperature" not in [args for name, args in calls if name == "llm_ask"][-1]


def test_chat_mcp_transcript_consent_belongs_to_the_model_and_connection(studio, fake_audio):
    from test_chat import done_transcript, from_transcript

    add_gateway(studio)
    sid = add(studio)
    calls = service(studio.gw, catalogs=True, chat_attachments=True)
    att = from_transcript(studio, done_transcript(studio)).json()["id"]
    chat = studio.c.post("/api/chats", json={"mcp_model_sid": sid, "model": "chat-b"}).json()
    path = f"/api/chats/{chat['id']}"
    body = {"attachment_ids": [att]}
    denied = studio.c.post(path + "/turns", json=body)
    assert denied.status_code == 409 and denied.json()["detail"]["code"] == "external"
    assert studio.c.get(path).json()["messages"] == []
    assert not any(name == "llm_ask" for name, _ in calls)

    sent = studio.c.post(path + "/turns", json=body | {"external_ok": True})
    assert sent.status_code == 200 and "Reply from MCP" in sent.text
    assert "Здравствуйте" in [args["messages"][-1]["content"] for name, args in calls if name == "llm_ask"][-1]
    assert studio.c.post(path + "/turns", json={"text": "follow-up"}).status_code == 200

    changed = studio.c.patch(path, json={"mcp_model_sid": sid, "model": "chat-a"})
    assert changed.status_code == 200 and changed.json()["external"]
    denied = studio.c.post(path + "/turns", json={"text": "follow-up to another model"})
    assert denied.status_code == 409 and denied.json()["detail"]["code"] == "external"
    assert all(args["model"] == "chat-b" for name, args in calls if name == "llm_ask")


def test_forced_cleaner_stops_external_media_and_transport(studio, monkeypatch):
    sid = add(studio)
    mcp = mcp_sections.mcp
    monkeypatch.setattr(mcp.cleaner_route, "forced", lambda: True)
    monkeypatch.setattr(mcp.cleaner_route, "is_external_url", lambda _: True)
    for section, tools in mcp_sections.TOOLS.items():
        if section == "chat":
            continue
        assert not studio.c.get(f"/api/mcp-tools/{section}").json()["items"]
        response = studio.c.post(f"/api/mcp-tools/{section}/servers/{sid}/run", json={"tool": sorted(tools)[0]})
        assert response.status_code == 409 and response.json()["detail"]["code"] == "cleaner_forced"
    row = state.DB.execute("SELECT * FROM mcp_servers WHERE id=?", (sid,)).fetchone()
    session = mcp.Session(row, uid=row["user_id"])
    with pytest.raises(HTTPException) as exc:
        asyncio.run(session.rpc("tools/call", {"name": "image_generate"}))
    assert exc.value.detail["code"] == "cleaner_forced"


def test_disabled_owner_stops_polling_remote_media(studio):
    sid = add(studio)
    service(studio.gw, photo_job=True)
    reply = studio.c.post(f"/api/mcp-tools/photo/servers/{sid}/run", json={
        "tool": "image_generate", "record": True, "arguments": {"prompt": "cup", "model": "photo-b", "n": 2}})
    rid = reply.json()["history"]["id"]
    row = state.DB.execute("SELECT * FROM mcp_section_jobs WHERE id=?", (rid,)).fetchone()
    state.DB.execute("UPDATE users SET disabled=1 WHERE id=?", (row["user_id"],))
    asyncio.run(mcp_sections.refresh_history(row))
    assert tuple(state.DB.execute("SELECT status,remote_id FROM mcp_section_jobs WHERE id=?", (rid,)).fetchone()) == (
        "cancelled", None)
