"""Run MCP tools directly from the corresponding Studio sections.

Section tools closed to the account by access groups (access.py) are neither listed nor run. Service calls Studio
makes itself (`artifact_upload`, `job_status`, `job_result`) only need access to the server: tool rules never block
uploading a source or collecting the result of a permitted tool.
"""

import asyncio
import base64
import binascii
from contextlib import AsyncExitStack, asynccontextmanager
import hashlib
import json
import math
import re
from types import SimpleNamespace
import uuid
from urllib.parse import unquote

from cryptography.fernet import InvalidToken
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response, StreamingResponse
import httpx
from pydantic import BaseModel, Field, ValidationError

import access
import auth
import cleaner_route
import clock
from connections import context_size
import forms
import images
import mcp_client as mcp
import mcp_sources
import protected_policy
import media
import operations
import security
import speech
import speeches
import state
from studio_native import core
import upstream
import voices
from chat_sampling import SamplingParams, catalogue as parameter_catalogue, reported as reported_parameters

router = APIRouter(prefix="/api/mcp-tools")
VIDEO_TOOLS = {"video_create", "generate_video"}
PHOTO_EDIT_TOOLS = {"image_edit", "edit_image"}
PHOTO_SOURCE_TOOLS = PHOTO_EDIT_TOOLS | {"upscale_image"}
TOOLS = {
    "chat": {"llm_ask"},
    "photo": {"image_generate", "image_edit", "image_describe", "generate_image", "edit_image", "describe_image", "upscale_image"},
    "video": VIDEO_TOOLS | {"video_estimate"},
    "speech": {"speech_synthesize", "synthesize_speech", "text_to_speech"},
    "transcribe": {"audio_transcribe", "transcribe_audio"},
    "ocr": {"document_read", "read_document", "ocr_image"},
    "translate": {"text_translate", "translate_text"},
}
FILE_FIELDS = {"photo": {"artifact_id": "image"}, "video": {"artifact_id": "image"},
               "ocr": {"artifact_id": "image"}, "speech": {"reference_artifact_id": "audio"},
               "transcribe": {"artifact_id": "audio"}}
UPLOAD_MAX = 12 << 20
ARTIFACT_UPLOAD_CHUNK = 1 << 20
ARTIFACT_PREPARE_UPLOAD = "artifact_prepare_upload"
PARAMS_MAX = 128 << 10
MODEL_CHOICES_MAX = 256
MODEL_ID_MAX = 128
RESULT_MAX = 4 << 20  # MCP-сервисы дублируют structuredContent в текстовом блоке.
DOWNLOAD_MAX = 512 << 20
DISCOVERY_TIMEOUT = 8
CHAT_PATHS = ("/v1/chat/completions", "/v1/messages")
CHAT_IMAGE_URL_MAX = 12 << 20
CHAT_IMAGE_TOTAL_MAX = 28 << 20
CHAT_MAX_OUTPUT = 32768
CHAT_MAX_MESSAGES = 100
TICKET_AGE = 3 * 60 * 60
JOB_ID = re.compile(r"job_[0-9a-f]{32}")
ARTIFACT_ID = re.compile(r"art_[0-9a-f]{32}")
ACTIVE = {"queued", "running", "waiting_gpu"}
GALLERY_ACTIVE = ACTIVE | {"saving"}
INLINE_MIME = {mime for mime in media.EXT if mime.startswith(("image/", "audio/", "video/"))}
TICKET_MIME = INLINE_MIME | {"text/plain", "text/markdown", "application/json", "application/octet-stream", media.DOCX}
SRT_MAX = 2 << 20                # файл .srt итога «Расшифровки», который Studio читает сама для вида расшифровки
SRT_MIME = "application/x-subrip"
# A queued Studio part has no upstream job ID yet. Only the watcher uses this sentinel.
SPEECH_QUEUE = "studio:speech-queue"
SPEECH_PARTS_MAX = 256
TRANSCRIBE_PART_MAX = 45 * 60  # 32 kbit/s fits the inline file budget even without chunked upload.


def section_tools(section: str) -> set[str]:
    if section not in TOOLS:
        raise mcp.refused("Такого раздела MCP нет", "not_found", 404)
    return TOOLS[section]


def clean_text(value, limit=60_000):
    return value[:limit].encode("utf-8", "replace").decode() if isinstance(value, str) else ""


def supported(section, tools, *, uid=None, sid=None, item=None):
    """Section tools of one server; with `sid` — only those the account may call (`access.tool_allowed`). With the
    server row `item` and the admin flag "web only through Cleaner" (`cleaner_route.web_only`) — no web tools (the
    "internet" mark with the admin policy, `mcp_sources.effective`): sections have no path through Cleaner."""
    by_name = {t["name"]: t for t in tools if isinstance(t, dict) and isinstance(t.get("name"), str)}
    has_upload = "artifact_upload" in by_name
    closed = item is not None and cleaner_route.web_only()
    rules = mcp_sources.policy(item["id"]) if closed and item["user_id"] is None else {}
    for name, tool in by_name.items():
        schema = tool.get("inputSchema")
        if name not in TOOLS[section] or not isinstance(schema, dict) or schema.get("type") != "object":
            continue
        if sid is not None and not access.tool_allowed(uid, sid, name):
            continue
        if closed and mcp_sources.effective(tool, rules.get(name))["open_world"]:
            continue
        properties, required = schema.get("properties", {}), schema.get("required", [])
        if (not isinstance(properties, dict) or len(properties) > 128
                or any(not isinstance(value, dict) for value in properties.values()) or not isinstance(required, list)
                or any(not isinstance(key, str) or key not in properties for key in required)):
            continue
        file_fields = FILE_FIELDS.get(section, {})
        if section == "photo" and name in PHOTO_EDIT_TOOLS and properties.get("mask_artifact_id", {}).get("type") == "string":
            file_fields = {**file_fields, "mask_artifact_id": "mask"}
        if not has_upload and file_fields.keys() & set(required):
            continue
        if name == "upscale_image" and (not has_upload or "artifact_id" not in properties):
            continue
        try:
            encoded = json.dumps(schema, ensure_ascii=False, allow_nan=False).encode("utf-8", "replace")
            schema = json.loads(encoded)
        except (ValueError, RecursionError):
            continue
        if section == "transcribe" and schema.get("properties", {}).get("diarization", {}).get("type") == "boolean":
            schema["properties"]["diarization"]["default"] = True
        limits = speech.tool_limits(tool)
        seconds = limits.max_seconds if limits else None
        if section == "transcribe":
            seconds = min(seconds, TRANSCRIBE_PART_MAX) if seconds else TRANSCRIBE_PART_MAX
        yield {"name": name, "title": clean_text(tool.get("title"), 160),
               "description": clean_text(tool.get("description"), 2000),
               "files": {key: kind for key, kind in file_fields.items() if has_upload and key in properties},
               "schema": schema, "jobs": {"job_status", "job_result"} <= by_name.keys(),
               "limits": {"max_seconds": seconds} if seconds else None}


def valid_model_id(model):
    return (isinstance(model, str) and 0 < len(model) <= MODEL_ID_MAX
            and model.isprintable() and model == model.strip())


def model_catalog(payload):
    """Models from the OpenAI-style listing returned by an MCP catalog tool, by valid ID."""
    items = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(items, list):
        return {}
    return {model: item for item in items[:MODEL_CHOICES_MAX] if isinstance(item, dict)
            and valid_model_id(model := item.get("id"))}


def declared_models(tool):
    prop = tool["schema"].get("properties", {}).get("model", {})
    models = tool.get("models")
    if models is None:
        models = [prop["const"]] if "const" in prop else prop.get("enum", [prop.get("default")])
    return [model for model in models[:MODEL_CHOICES_MAX] if valid_model_id(model)
            and model not in {"auto", "default"}] if isinstance(models, list) else []


def model_selection(sid, section):
    saved = state.DB.execute("SELECT models FROM mcp_section_models WHERE server_id=? AND section=?",
                             (sid, section)).fetchone()
    return json.loads(saved["models"]) if saved is not None else None


def restrict_tools(tools, chosen):
    if chosen is None:
        return tools
    result = []
    for tool in tools:
        prop = tool["schema"].get("properties", {}).get("model")
        known = declared_models(tool)
        if not known and prop is None:
            result.append(tool)
            continue
        models = [model for model in known if model in chosen]
        if not models:
            continue
        tool["models"] = models
        if prop is not None:
            tool["model_filtered"] = True
            prop["enum"] = models
            if prop.get("default") not in models:
                prop["default"] = models[0]
        result.append(tool)
    return result


def selected_model_argument(tool, args):
    if tool.get("model_filtered"):
        prop = tool["schema"]["properties"]["model"]
        args.setdefault("model", prop["default"])
        if args["model"] not in prop["enum"]:
            raise mcp.refused("Эта модель MCP недоступна в разделе. Выберите другую модель.", "invalid", 422)


async def service_declarations(session):
    async with asyncio.timeout(DISCOVERY_TIMEOUT):
        await session.initialize()
        return (await call(session, "services_list", {}, timeout=DISCOVERY_TIMEOUT)).get("structuredContent")


async def section_models(section, session, tools, listed, uid, *, load_services=None):
    """Some MCP servers expose model choices in services_list instead of the tool schema."""
    candidates = [tool for tool in tools
                  if (section != "photo" or tool["name"] in {"image_generate", "image_edit", "generate_image", "edit_image"})
                  and ((prop := tool["schema"].get("properties", {}).get("model", {})).get("type") == "string"
                       or (section == "ocr" and not prop))
                  and not prop.keys() & {"enum", "const", "default"}]
    describers = [tool for tool in tools if tool["name"] in {"image_describe", "describe_image"}
                  and not tool["schema"].get("properties", {}).get("model")]
    if not (candidates or describers) or not any(isinstance(tool, dict) and tool.get("name") == "services_list" for tool in listed):
        return
    if not access.tool_allowed(uid, session.sid, "services_list"):
        return
    try:
        data = await load_services() if load_services is not None else await service_declarations(session)
    except (HTTPException, TimeoutError):
        return
    if not isinstance(data, dict):
        return
    services = data.get("services")
    if section != "photo":
        name = {"transcribe": "asr", "speech": "tts", "translate": "llm"}.get(section, section)
        service = services.get(name) if isinstance(services, dict) else None
        if isinstance(service, dict):
            ids = service.get("models")
            ids = ids[:MODEL_CHOICES_MAX] if isinstance(ids, list) else [service.get("model")]
            choices = list(model_catalog({"data": [{"id": model} for model in ids]}))
            if choices:
                for tool in candidates:
                    tool["models"] = choices
        return
    vision = services.get("vision") if isinstance(services, dict) else None
    if isinstance(vision, dict):
        fixed = list(model_catalog({"data": [{"id": vision.get("model")}]}))
        if fixed:
            for tool in describers:
                tool["models"] = fixed
    declarations = data.get("declarations")
    images_catalog = declarations.get("images") if isinstance(declarations, dict) else None
    video = services.get("video") if isinstance(services, dict) else None
    video_models = video.get("model_limits") if isinstance(video, dict) else None
    choices = [name for name in model_catalog(images_catalog) if not isinstance(video_models, dict) or name not in video_models]
    if choices:
        for tool in candidates:
            tool["models"] = choices


def require_chat_policy():
    if cleaner_route.forced():
        raise mcp.refused("Ответы через MCP недоступны при обязательном Cleaner", "cleaner_forced")


def model_mode(item):
    info = item.get("model_info")
    mode = item.get("mode") or (info.get("mode") if isinstance(info, dict) else None)
    return mode.strip().lower() if isinstance(mode, str) and mode.strip() else None


def chat_service_models(data):
    """The shared platform publishes service defaults and, on mixed gateways, a grouped `/limits` roster."""
    chat_names, other_names = set(), set()
    if not isinstance(data, dict):
        return chat_names, other_names, False
    services = data.get("services")
    if isinstance(services, dict):
        for name, service in services.items():
            if isinstance(service, dict) and isinstance(model := service.get("model"), str):
                (chat_names if name == "llm" else other_names).add(model)
    declarations = data.get("declarations")
    limits = declarations.get("llm") if isinstance(declarations, dict) else None
    groups = limits.get("services") if isinstance(limits, dict) and limits.get("object") == "limits" else None
    split_catalog = False
    authoritative = False
    if isinstance(groups, list):
        for group in groups:
            if not isinstance(group, dict) or not isinstance(names := group.get("names"), list):
                continue
            is_chat = group.get("gateway_path") in CHAT_PATHS
            split_catalog |= is_chat
            declared = {name for name in names if isinstance(name, str) and name}
            (chat_names if is_chat else other_names).update(declared)
            active = group.get("models")
            if is_chat and (group.get("complete") is True or (
                    isinstance(active, list) and any(isinstance(name, str) and name for name in active))):
                authoritative = True
                if isinstance(active, list):
                    chat_names.update(name for name in active if isinstance(name, str) and name)
    return chat_names, other_names, split_catalog and not authoritative


async def chat_models(session, uid, *, managing=False, load_services=None):
    """Return the eligible models and their llm_ask tool from the same catalog."""
    if not managing and cleaner_route.forced():
        return [], None
    try:
        async with asyncio.timeout(DISCOVERY_TIMEOUT):
            found = await mcp_sources.catalog(session, DISCOVERY_TIMEOUT)
            names = {tool["name"] for tool in found.tools
                     if isinstance(tool, dict) and isinstance(tool.get("name"), str)}
            if not {"models_list", "llm_ask"} <= names or not all(
                    access.tool_allowed(uid, session.sid, name) for name in ("models_list", "llm_ask")):
                return [], None
            item = None if managing else mcp.row(uid, session.sid)
            tool = next(supported("chat", found.tools, uid=uid, sid=session.sid, item=item), None)
            if tool is None:
                return [], None
            await session.initialize()
            result = await call(session, "models_list", {}, timeout=DISCOVERY_TIMEOUT)
    except (HTTPException, TimeoutError):
        if managing:
            raise
        return [], None

    entries = model_catalog(result.get("structuredContent"))
    models = {name: model_mode(item) for name, item in entries.items()}
    chosen = model_selection(session.sid, "chat")
    schema = tool["schema"].get("properties", {}).get("model", {})
    choices = schema.get("enum")
    if isinstance(schema.get("const"), str):
        choices = [schema["const"]]
    if isinstance(choices, list):
        choices = [name for name, mode in models.items() if name in choices and mode in (None, "chat")]
    else:
        data = None
        has_services = "services_list" in names and access.tool_allowed(uid, session.sid, "services_list")
        if None in models.values() and has_services:
            try:
                data = await load_services() if load_services is not None else await service_declarations(session)
            except (HTTPException, TimeoutError):
                pass   # explicit chat modes and the tool default are still usable
        chat_names, other_names, split_catalog = chat_service_models(data)
        default = schema.get("default")
        # A restricted client can expose only models_list and llm_ask. Let its owner explicitly
        # select untyped catalogue entries. A provider roster, enum or explicit mode still wins.
        selectable = set(models if managing else chosen or ()) if not has_services and schema.get("type") == "string" else set()
        choices = [name for name, mode in models.items() if mode == "chat" or (mode is None and (
            name in chat_names or (name not in other_names and (split_catalog or name == default or name in selectable))))]
    if not managing:
        if chosen is not None:
            choices = [name for name in choices if name in chosen]
        props = tool["schema"].get("properties", {})
        defaults = parameter_catalogue({key: {"supported": True, "default": props[key].get("default")}
                                        for key in [*chat_sampling(tool), "reasoning_effort"] if key in props})
        tool = dict(tool, model_parameters={
            name: defaults | parameter_catalogue(entries[name].get("parameters")) for name in choices})
        found.chat_windows.clear()
        found.chat_windows.update((name, context_size(entries[name])) for name in choices)
    return choices, tool


async def chat_model_window(uid, sid, model):
    try:
        if cleaner_route.forced() or not all(access.tool_allowed(uid, sid, name) for name in ("models_list", "llm_ask")):
            return None
        item = mcp.row(uid, sid)
        if not item["enabled"]:
            return None
        session = mcp.Session(item, uid=uid)
        try:
            found = await mcp_sources.catalog(session, DISCOVERY_TIMEOUT)
            if model not in found.chat_windows:
                await chat_models(session, uid)
            return found.chat_windows.get(model)
        finally:
            await session.close()
    except (HTTPException, TimeoutError):
        return None


def chat_sampling(tool):
    """Per-chat overrides are sent only for numeric fields declared by this llm_ask tool."""
    properties = tool["schema"].get("properties", {})
    return [key for key in SamplingParams.model_fields if key != "reasoning_effort"
            and properties.get(key, {}).get("type") in ("number", "integer")]


def chat_message_limit(tool):
    """Respect narrower provider schemas, including during automatic history compaction."""
    messages = tool["schema"].get("properties", {}).get("messages", {}) if tool else {}
    maximum = messages.get("maxItems") if isinstance(messages, dict) else None
    return min(maximum, CHAT_MAX_MESSAGES) if type(maximum) is int and maximum > 0 else CHAT_MAX_MESSAGES


def _schema_at(schema, *keys):
    for key in keys:
        schema = schema.get(key) if isinstance(schema, dict) else None
    return schema


def chat_text_layout(tool):
    """Limits for a user string and for an equivalent array of text parts, as advertised by llm_ask."""
    content = _schema_at(tool, "schema", "properties", "messages", "items", "properties", "content")
    if not isinstance(content, dict):
        return None, None, 0
    branches = content.get("anyOf") or content.get("oneOf") or [content]
    plain, part, count = None, None, 0
    for branch in branches:
        if not isinstance(branch, dict):
            continue
        if branch.get("type") == "string" and type(branch.get("maxLength")) is int:
            plain = branch["maxLength"]
        if branch.get("type") != "array" or not isinstance(branch.get("items"), dict):
            continue
        items = branch["items"]
        for variant in items.get("oneOf") or items.get("anyOf") or [items]:
            props = variant.get("properties", {}) if isinstance(variant, dict) else {}
            if _schema_at(props, "type", "const") == "text" and _schema_at(props, "text", "type") == "string":
                part = props["text"].get("maxLength")
                count = branch.get("maxItems", CHAT_MAX_MESSAGES)
    if (part is not None and (type(part) is not int or part <= 0)) or type(count) is not int or count < 1:
        part, count = None, 0
    return plain, part, count


def fit_chat_text(messages, layout):
    """Preserve text and roles; use multipart only when a user string exceeds its declared field limit."""
    plain, part, count = layout
    if plain is None and part is None:
        return messages
    fitted = []
    for message in messages:
        content = message["content"]
        if message["role"] == "user" and isinstance(content, str) and plain is not None and len(content) > plain:
            stride = part or len(content)
            if count == 0 or len(content) > stride * count:
                raise mcp.refused("Текст сообщения превышает предел схемы модели MCP", "too_large", 413)
            pieces = [{"type": "text", "text": s} for s in core.chunks(content, stride, 0)]
            message = {**message, "content": pieces}
        elif message["role"] == "user" and isinstance(content, list) and part is not None:
            lengths = [len(p["text"]) if p["type"] == "text" else 0 for p in content]
            needed = core.text_parts(lengths, part, count)
            if needed is None:
                raise mcp.refused("Текст сообщения превышает предел схемы модели MCP", "too_large", 413)
            if needed > len(content):
                pieces = []
                for p in content:
                    if p["type"] == "text" and len(p["text"]) > part:
                        pieces.extend({**p, "text": s} for s in core.chunks(p["text"], part, 0))
                    else:
                        pieces.append(p)
                message = {**message, "content": pieces}
        fitted.append(message)
    return fitted


def _thinking_field(properties):
    return next((name for name in ("enable_thinking", "thinking")
                 if properties.get(name, {}).get("type") == "boolean" and "const" not in properties[name]
                 and properties[name].get("enum") in (None, [True, False], [False, True])), None)


def chat_controls(tool):
    properties = tool["schema"].get("properties", {}) if tool else {}
    effort = properties.get("reasoning_effort", {})
    levels = [effort["const"]] if "const" in effort else effort.get("enum")
    toggle = _thinking_field(properties)
    return {"mcp_ok": properties.get("tools", {}).get("type") == "array",
            "thinking_ok": bool(toggle or (effort.get("type") == "string" and isinstance(levels, list)
                                           and "none" in levels and any(level in levels for level in ("low", "medium", "high")))),
            "effort_levels": [level for level in ("low", "medium", "high")
                              if effort.get("type") == "string"
                              and (levels is None or isinstance(levels, list) and level in levels)]}


async def chat_source(uid, sid):
    """Resolve chat controls from the current, access-filtered tool schema."""
    if sid is None or cleaner_route.forced():
        return None, None
    try:
        item = mcp.row(uid, sid)
        if not item["enabled"]:
            return None, None
        session = mcp.Session(item, uid=uid)
        try:
            found = await mcp_sources.catalog(session, DISCOVERY_TIMEOUT)
            tool = next(supported("chat", found.tools, uid=uid, sid=sid, item=item), None)
            return item, tool
        finally:
            await session.close()
    except (HTTPException, TimeoutError):
        return None, None


def chat_attachments(tool):
    """The llm_ask content schema must explicitly accept OpenAI text and image parts."""
    content = _schema_at(tool, "schema", "properties", "messages", "items", "properties", "content")
    if not isinstance(content, dict):
        return False
    for union in ("anyOf", "oneOf"):
        branches = content.get(union)
        for branch in branches if isinstance(branches, list) else ():
            if _schema_at(branch, "type") != "array":
                continue
            items = _schema_at(branch, "items")
            parts = _schema_at(items, "anyOf") or _schema_at(items, "oneOf")
            if not isinstance(parts, list):
                continue
            types = [_schema_at(part, "properties", "type", "const") for part in parts]
            if "text" in types and "image_url" in types:
                return True
    return False


async def check_chat_model(uid, sid, model, *, attachments=False):
    require_chat_policy()
    item = mcp.row(uid, sid)
    if not item["enabled"] or not model:
        raise mcp.refused("Выберите модель сервера MCP", "invalid", 422)
    session = mcp.Session(item, uid=uid)
    try:
        models, tool = await chat_models(session, uid)
        if model not in models:
            raise mcp.refused("Эта модель MCP недоступна для чата. Выберите другую модель.")
        if attachments and not chat_attachments(tool):
            raise mcp.refused("Этот инструмент MCP не принимает вложения диалога")
    finally:
        await session.close()
    return item, tool


def chat_reply(data: dict) -> tuple[str, str | None, dict, dict]:
    """Keep the assistant message, including structured calls, from an MCP completion."""
    choices = data.get("choices")
    choice = choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], dict) else {}
    message = choice.get("message")
    message = message if isinstance(message, dict) else {}
    if applied := reported_parameters(data.get("applied_parameters")):
        message = dict(message, applied_parameters=applied)
    text = message.get("content")
    ending = choice.get("finish_reason")
    usage = data.get("usage")
    return (text if isinstance(text, str) else result_text(data), ending if isinstance(ending, str) else None,
            usage if isinstance(usage, dict) else {}, message)


async def ask_chat(uid, sid, model, messages, *, target, tool, options, continuing=False, accepted=None):
    require_chat_policy()
    item = mcp.row(uid, sid)
    if target != (item["url"], mcp_sources.stamp(item["secret_enc"])):
        raise mcp.refused("Подключение MCP изменилось — отправьте запрос заново", "changed")
    chosen = model_selection(sid, "chat")
    if chosen is not None and model not in chosen:
        raise mcp.refused("Эта модель MCP недоступна для чата. Выберите другую модель.")
    if len(messages) > chat_message_limit(tool):
        raise mcp.refused("Контекст превышает предел модели MCP. Продолжите в новом диалоге", "too_large", 413)
    messages = fit_chat_text(messages, chat_text_layout(tool))
    images = [len(part["image_url"]["url"]) for message in messages if isinstance(message["content"], list)
              for part in message["content"] if part["type"] == "image_url"]
    if max(images, default=0) > CHAT_IMAGE_URL_MAX or sum(images) > CHAT_IMAGE_TOTAL_MAX:
        raise mcp.refused("Фото превышают предел модели MCP", "too_large", 413)
    advertised = tool.get("model_parameters", {}).get(model, {})
    overrides = {key: options[key] for key in chat_sampling(tool) if key in options
                 and advertised.get(key, {}).get("supported") is not False}
    properties = tool["schema"].get("properties", {})
    controls = chat_controls(tool)
    if controls["mcp_ok"] and options.get("tools"):
        overrides["tools"] = options["tools"]
        if "tool_choice" in properties:
            overrides["tool_choice"] = "auto"
    if options.get("reasoning_effort") in controls["effort_levels"] and advertised.get("reasoning_effort", {}).get("supported") is not False:
        overrides["reasoning_effort"] = options["reasoning_effort"]
    if isinstance(options.get("thinking"), bool) and controls["thinking_ok"]:
        toggle = _thinking_field(properties)
        if toggle:
            overrides[toggle] = options["thinking"]
            if not options["thinking"]:
                overrides.pop("reasoning_effort", None)
        elif not options["thinking"]:
            overrides["reasoning_effort"] = "none"
        elif "reasoning_effort" not in overrides:
            levels = controls["effort_levels"]
            overrides["reasoning_effort"] = "medium" if "medium" in levels else levels[0]
    max_tokens = properties.get("max_tokens")
    limits = field_limits(max_tokens)
    if limits and max_tokens.get("type") == "integer" and limits["max"] is not None and limits["enum"] is None:
        budget = min(math.floor(limits["max"]), CHAT_MAX_OUTPUT, options.get("max_tokens", CHAT_MAX_OUTPUT))
        if budget >= max(limits["min"] or 1, 1):
            overrides["max_tokens"] = budget
    effort = properties.get("reasoning_effort")
    if continuing and "thinking" not in options and isinstance(effort, dict) and effort.get("type") == "string":
        choices = effort.get("enum")
        if isinstance(choices, list) and "none" in choices:
            overrides["reasoning_effort"] = "none"
    check_bounds(tool, overrides)
    session = mcp.Session(item, uid=uid)
    job_id = None
    try:
        await session.initialize()
        require_chat_policy()
        current = mcp.row(uid, sid)
        if (not current["enabled"] or not access.tool_allowed(uid, sid, "llm_ask")
                or current["secret_enc"] != item["secret_enc"] or current["url"] != item["url"]):
            raise mcp.refused("Инструмент MCP недоступен")
        result = await call(session, "llm_ask", {"model": model, "messages": messages, "wait_seconds": 2, **overrides})
        if accepted is not None:
            accepted()
        data = result.get("structuredContent")
        job_id = data.get("id") if isinstance(data, dict) else None
        if not isinstance(job_id, str) or not JOB_ID.fullmatch(job_id):
            return chat_reply(data) if isinstance(data, dict) else (first_text(result, RESULT_MAX), None, {}, {})
        args = {"job_id": job_id}
        while True:
            status = (await call(session, "job_status", args)).get("structuredContent")
            if isinstance(status, dict) and status.get("status") == "completed":
                job_id = None
                reply = (await call(session, "job_result", args)).get("structuredContent")
                value = reply.get("result") if isinstance(reply, dict) else None
                return chat_reply(value) if isinstance(value, dict) else ("", None, {}, {})
            if not isinstance(status, dict) or status.get("status") not in ACTIVE:
                error = status.get("error") if isinstance(status, dict) else None
                words = clean_text(error.get("message"), 600) if isinstance(error, dict) else ""
                raise mcp.refused(words or "Не удалось получить ответ модели MCP")
            await asyncio.sleep(2)
    except asyncio.CancelledError:
        # A closed SSE reader leaves the server task running. Only cancellation of the task itself
        # reaches this branch. Never guess a job ID or send it to a changed connector.
        if isinstance(job_id, str) and JOB_ID.fullmatch(job_id):
            try:
                async with asyncio.timeout(DISCOVERY_TIMEOUT):
                    current = mcp.row(uid, sid)
                    if (current["enabled"] and target == (current["url"], mcp_sources.stamp(current["secret_enc"]))
                            and access.tool_allowed(uid, sid, "job_cancel")):
                        catalog = await mcp_sources.catalog(session, DISCOVERY_TIMEOUT)
                        if any(t.get("name") == "job_cancel" for t in catalog.tools):
                            await call(session, "job_cancel", {"job_id": job_id}, timeout=DISCOVERY_TIMEOUT)
            except (HTTPException, TimeoutError):
                pass  # The backend may already be executing a non-cancellable request.
        raise
    finally:
        await session.close()


@router.get("/{section}")
async def catalog(section: str, request: Request, internal_only: bool = False):
    section_tools(section)
    uid = request.state.user.id
    rows = mcp.servers(uid, enabled_only=True)
    if internal_only or cleaner_route.forced():
        rows = [item for item in rows if not cleaner_route.is_external_url(item["url"])]

    async def discover(item):
        session = mcp.Session(item, uid=uid)
        source = {"id": session.sid, "name": item["name"], "shared": item["user_id"] is None}
        try:
            found = await mcp_sources.catalog(session, DISCOVERY_TIMEOUT)     # общий кэш каталогов MCP
            tools = list(supported(section, found.tools, uid=uid, sid=session.sid, item=item))
            if section == "chat":
                choices, tool = await chat_models(session, uid) if tools else ([], None)
                return {**source, "tools": tools if choices else [], "models": choices,
                        "protected": bool(item["protected"]), "trusted": protected_policy.mcp_model_trusted(item),
                        **chat_controls(tool if choices else None),
                        "attachments": bool(choices) and chat_attachments(tool),
                        "sampling": chat_sampling(tool) if choices else [],
                        "model_parameters": tool.get("model_parameters", {}) if choices else {}}
            await section_models(section, session, tools, found.tools, uid)
            return {**source, "tools": restrict_tools(tools, model_selection(session.sid, section))}
        except (HTTPException, TimeoutError, ValueError, RecursionError):
            return {**source, "unavailable": True}
        finally:
            await session.close()

    servers = await asyncio.gather(*(discover(item) for item in rows))
    return {"items": [server for server in servers if server.get("tools") or server.get("unavailable")],
            "max_upload_bytes": UPLOAD_MAX}


def model_settings_owner(request, shared):
    if shared:
        auth.require_admin(request)
        return None
    return request.state.user.id


@router.get("/servers/{sid}/models")
async def model_settings(sid: int, request: Request, shared: bool = False):
    owner = model_settings_owner(request, shared)
    uid = request.state.user.id
    session = mcp.Session(mcp.row(owner, sid, own=True), uid=uid, disabled_ok=True)
    sections = {}
    error = None
    loaded = False
    declarations = None

    async def load_services():
        nonlocal loaded, declarations, error
        if not loaded:
            loaded = True
            try:
                declarations = await service_declarations(session)
            except HTTPException as err:
                error = err.detail
            except TimeoutError:
                error = {"message": "MCP не успел вернуть список инструментов"}
        return declarations

    try:
        found = await mcp_sources.catalog(session, DISCOVERY_TIMEOUT, refresh=True)
        for section in (name for name in TOOLS if name != "chat"):
            tools = list(supported(section, found.tools, uid=uid, sid=sid))
            await section_models(section, session, tools, found.tools, uid, load_services=load_services)
            models = [model for tool in tools for model in declared_models(tool)]
            if models:
                sections[section] = list(dict.fromkeys(models))[:MODEL_CHOICES_MAX]
        models, _ = await chat_models(session, uid, managing=True, load_services=load_services)
        if models:
            sections["chat"] = models
    except (HTTPException, TimeoutError) as err:
        error = err.detail if isinstance(err, HTTPException) else {"message": "MCP не успел вернуть список инструментов"}
    finally:
        await session.close()
    saved = {row["section"]: json.loads(row["models"]) for row in state.DB.execute(
        "SELECT section, models FROM mcp_section_models WHERE server_id=?", (sid,))}
    return {"sections": {section: {"available": sections.get(section, []), "selected": saved.get(section)}
                         for section in TOOLS if section in sections or section in saved}, "error": error}


class ModelSelectionIn(BaseModel):
    models: list[str] | None = Field(max_length=MODEL_CHOICES_MAX)


@router.put("/servers/{sid}/models/{section}", status_code=204)
async def update_model_settings(sid: int, section: str, body: ModelSelectionIn, request: Request, shared: bool = False):
    section_tools(section)
    mcp.row(model_settings_owner(request, shared), sid, own=True)
    if body.models is None:
        state.DB.execute("DELETE FROM mcp_section_models WHERE server_id=? AND section=?", (sid, section))
    else:
        if any(not valid_model_id(model) or section != "chat" and model in {"auto", "default"} for model in body.models):
            raise mcp.refused("Неверный ID модели", "invalid", 422)
        state.DB.execute("INSERT INTO mcp_section_models(server_id,section,models) VALUES(?,?,?)"
                         " ON CONFLICT(server_id,section) DO UPDATE SET models=excluded.models",
                         (sid, section, json.dumps(list(dict.fromkeys(body.models)), ensure_ascii=False)))


class FileIn(BaseModel):
    data: str | None = None
    media_id: str | None = Field(default=None, pattern=forms.MEDIA_ID_RE.pattern, max_length=32)
    mime_type: str = Field(default="", max_length=100)
    name: str = Field(default="", max_length=255)


class RunIn(BaseModel):
    tool: str = Field(max_length=128)
    arguments: dict = Field(default_factory=dict, max_length=128)
    files: dict[str, FileIn] = Field(default_factory=dict, max_length=2)
    voice_id: str | None = Field(default=None, pattern=forms.MEDIA_ID_RE.pattern, max_length=32)
    record: bool = False
    photo_job_id: str | None = Field(default=None, pattern=forms.MEDIA_ID_RE.pattern, max_length=32)
    origin: speeches.Origin | None = None


class MediaSource(BaseModel):
    server_id: int = Field(gt=0)
    tool: str = Field(max_length=128)
    arguments: dict = Field(default_factory=dict, max_length=32)
    voice_id: str | None = Field(default=None, pattern=forms.MEDIA_ID_RE.pattern)


def media_source_header(request):
    value = request.headers.get("x-studio-mcp")
    if value is None:
        return None
    try:
        if len(value) <= PARAMS_MAX:
            return MediaSource.model_validate_json(unquote(value))
    except ValidationError:
        pass
    raise mcp.refused("Неверные параметры инструмента MCP", "invalid", 422)


def media_source_item(uid, section, source):
    sid, name = source["server_id"], source["tool"]
    item = mcp.row(uid, sid)
    mcp.require_destination(item["url"])
    if (not item["enabled"] or name not in section_tools(section) or not access.tool_allowed(uid, sid, name)
            or ("stamp" in source and source["stamp"] != mcp_sources.stamp(item["secret_enc"]))
            or (item["protected"] and source.get("protected") is False)):
        raise mcp.refused("Подключение или права MCP изменились")
    if item["protected"] and mcp.has_url(source["arguments"]):
        raise mcp.refused("Защищённый источник MCP не принимает адреса")
    return item


def pin_media_source(uid, section, selection: MediaSource):
    source = selection.model_dump(exclude_none=True)
    item = media_source_item(uid, section, source)
    try:
        packed = json.dumps(source, allow_nan=False)
    except (ValueError, RecursionError):
        packed = ""
    if not packed or len(packed) > PARAMS_MAX:
        raise mcp.refused("Неверные параметры инструмента MCP", "invalid", 422)
    return {**source, "stamp": mcp_sources.stamp(item["secret_enc"]), "protected": bool(item["protected"])}


def public_media_source(raw):
    if not raw:
        return None
    source = json.loads(raw)
    return {key: source[key] for key in ("server_id", "tool", "arguments", "voice_id") if key in source} | {
        "protected": protected_policy.source(raw)}


def require_media_share(row):
    if protected_policy.source(row["mcp_source"]):
        raise mcp.refused("Защищённый источник MCP", "protected")


def require_repeat_target(uid, table, record_id, target, *media_ids):
    """Повтор защищённого источника допустим, только если результат сохранит защиту."""
    if not protected_policy.record(table, uid, record_id) and not any(
            protected_policy.media_is_protected(uid, mid) for mid in media_ids if mid):
        return
    if not target or not mcp.row(uid, target["server_id"])["protected"]:
        raise mcp.refused("Защищённый источник MCP", "protected")
    target["protected"] = True


def ticket(session: mcp.Session, section: str, kind: str, *payload) -> str:
    return security.encrypt(json.dumps([session.uid, session.sid, security.digest(session.stamp.decode()),
                                       section, kind, clock.NOW(), *payload], ensure_ascii=False)).decode()


def redeem(request, section, encoded, kind):
    uid = request.state.user.id
    try:
        if len(encoded) > 1024:
            raise ValueError
        owner, sid, stamp, scope, purpose, issued, *payload = json.loads(security.decrypt(encoded.encode()))
        if owner != uid or scope != section or purpose != kind or not 0 <= clock.NOW() - issued <= TICKET_AGE:
            raise ValueError
        item = mcp.row(uid, sid)
        if not item["enabled"] or stamp != security.digest(item["secret_enc"].decode()):
            raise ValueError
    except (InvalidToken, TypeError, ValueError):
        raise mcp.refused("Результат MCP недоступен", "not_found", 404) from None
    mcp.require_destination(item["url"])
    return mcp.Session(item, uid=uid), payload


async def call(session, name, args, *, timeout=mcp.TIMEOUT, section_tool=False, allow=None):
    def check_section_tool():
        if allow is not None and not allow():
            raise mcp.refused("Подключение или права MCP изменились")
        if section_tool and not access.tool_allowed(session.uid, session.sid, name):
            raise mcp.refused("Нет доступа к инструменту MCP")
        if section_tool and mcp.row(session.uid, session.sid)["protected"] and mcp.has_url(args):
            raise mcp.refused(mcp.URL_REFUSED, "protected")
    result = await session.rpc("tools/call", {"name": name, "arguments": args}, max_bytes=RESULT_MAX, timeout=timeout,
                               on_call=check_section_tool if section_tool or allow is not None else None)
    if result.get("isError"):
        data = result.get("structuredContent")
        error = data.get("error") if isinstance(data, dict) else None
        message = clean_text(error.get("message"), 600) if isinstance(error, dict) else ""
        if name == "llm_ask" and isinstance(error, dict) and error.get("code") == "queue_full":
            raise mcp.refused(message or "Очередь модели MCP занята", "queue_full", 429)
        raise mcp.refused(message or first_text(result, 600) or "Инструмент MCP вернул ошибку")
    return result


def blocks(result):
    content = result.get("content")
    return (item for item in content if isinstance(item, dict)) if isinstance(content, list) else ()


def first_text(result, limit=60_000):
    return clean_text("\n".join(item["text"] for item in blocks(result)
                                if item.get("type") == "text" and isinstance(item.get("text"), str)), limit)


def result_text(data, *, limit=60_000):
    segments = data.get("segments")
    if isinstance(segments, list):
        lines = []
        for segment in segments:
            if isinstance(segment, dict) and isinstance(segment.get("text"), str):
                speaker = clean_text(segment.get("speaker"), 80)
                lines.append(f"{speaker}: {segment['text']}" if speaker else segment["text"])
        if lines:
            return "\n".join(lines)
    for key in ("text", "markdown", "translation"):
        if isinstance(data.get(key), str):
            return data[key]
    choices = data.get("choices")
    if isinstance(choices, list) and choices and isinstance(choices[0], dict):
        message = choices[0].get("message")
        if isinstance(message, dict):
            return clean_text(message.get("content"), limit)
    return ""


def artifacts(data):
    """Файлы итога `(id, mime, имя)` с путём скачивания по контракту; прочие записи `artifacts` пропускаются."""
    found = data.get("artifacts") if isinstance(data, dict) else None
    for artifact in found[:128] if isinstance(found, list) else ():
        if not isinstance(artifact, dict):
            continue
        aid, mime = artifact.get("id"), artifact.get("mime_type")
        if (isinstance(aid, str) and ARTIFACT_ID.fullmatch(aid) and isinstance(mime, str)
                and artifact.get("download_path") == f"/artifacts/{aid}/content"):
            yield aid, mime, clean_text(artifact.get("name"), 120)


def present(session, section, result):
    data = result.get("structuredContent")
    files = []
    for item in blocks(result):
        mime, encoded = item.get("mimeType"), item.get("data")
        if (isinstance(mime, str) and mime in INLINE_MIME and isinstance(encoded, str) and encoded.isascii()
                and item.get("type") in ("image", "audio")):
            files.append({"mime": mime, "base64": encoded})
    if not isinstance(data, dict):
        return {"text": first_text(result), "files": files}
    metadata = {item.get("id"): item for item in data.get("artifacts", [])[:128]
                if isinstance(item, dict) and isinstance(item.get("id"), str)} if isinstance(data.get("artifacts"), list) else {}
    for aid, mime, name in artifacts(data):
        mime = mime if mime in TICKET_MIME else "application/octet-stream"
        # имя файла — для скачивания (`.srt`, `.docx`, `.md` под своим именем): только последняя часть пути
        plain = name.replace("\\", "/").rsplit("/", 1)[-1][:80]
        files.append({"mime": mime, "name": name,
                      "url": f"/api/mcp-tools/{section}/files/{ticket(session, section, 'file', aid, mime, plain)}"})
        item = metadata[aid]
        if section == "jobs" and "expires_at" in item and isinstance(item.get("path"), str):
            expires = item["expires_at"]
            if expires is None or type(expires) in (int, float) and 0 <= expires < 4102444800:
                files[-1].update(path=item["path"], expires_at=expires, artifact_id=aid)
    text = result_text(data)
    if data.get("truncated"):
        text = "Текст сокращён. Полный текст доступен в файле.\n" + text
    if not text and not files:
        text = json.dumps(data, ensure_ascii=False, indent=2)
    return {"text": clean_text(text), "files": files}


async def _srt_file(session, data) -> str:
    """Текст первого файла .srt итога (не больше SRT_MAX); нет, недоступен или больше — пусто."""
    for aid, mime, name in artifacts(data):
        if mime != SRT_MIME and not name.lower().endswith(".srt"):
            continue
        headers = httpx.Headers(session.headers(rpc=False))
        headers["Accept-Encoding"] = "identity"
        try:
            async with upstream.stream(SimpleNamespace(id=session.sid), "GET", endpoint(session, f"/artifacts/{aid}/content"),
                                       keyless=True, headers=dict(headers), timeout=mcp.TIMEOUT) as response:
                if response.status_code != 200:
                    return ""
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body += chunk
                    if len(body) > SRT_MAX:
                        return ""
        except (httpx.HTTPError, upstream.UpstreamRefused, ValueError):
            return ""
        return bytes(body).decode("utf-8-sig", "replace")
    return ""


def _joined(segments) -> list[dict]:
    """Соседние сегменты одного собеседника — одна реплика (номера меток источника сохраняются)."""
    out = []
    for s in segments:
        if out and s.speaker is not None and out[-1]["speaker"] == s.speaker:
            out[-1].update(end=s.end, text=f"{out[-1]['text']} {s.text}")
        else:
            out.append({"start": s.start, "end": s.end, "speaker": s.speaker, "text": s.text})
    return out


async def turns(session, result, text) -> list[dict]:
    """Расшифровка MCP по собеседникам для вида «Расшифровки»: сегменты итога с `speaker` (метки — «Собеседник N» по
    первому появлению), SRT или строки с метками в тексте, файл .srt итога. Не по собеседникам — пусто."""
    data = result.get("structuredContent")
    raw = data.get("segments") if isinstance(data, dict) else None
    if isinstance(raw, list) and any(isinstance(s, dict) and isinstance(s.get("speaker"), str) for s in raw):
        return _joined(speech.speakers(speech._segments(data)))
    found = speech.segments_from_srt(text) or speech.segments_from_labeled(text)
    if not found and isinstance(data, dict):
        found = speech.segments_from_srt(await _srt_file(session, data))
    return _joined(found)


async def shown(session, section, result):
    """Итог инструмента для страницы (`present`); у «Расшифровки» — ещё реплики по собеседникам (`turns`)."""
    out = present(session, section, result)
    if section == "transcribe" and (found := await turns(session, result, out["text"])):
        out["turns"] = found
    return out


@asynccontextmanager
async def media_tool(uid, section, source):
    item = media_source_item(uid, section, source)
    session = mcp.Session(item, uid=uid)
    try:
        try:
            found = await mcp_sources.catalog(session, DISCOVERY_TIMEOUT)
        except TimeoutError:
            raise mcp.refused("MCP не успел вернуть список инструментов") from None
        tools = await tools_for_run(section, session, found.tools, uid, item)
        tool = next((tool for tool in tools
                     if tool["name"] == source["tool"]
                     and (section in ("speech", "translate") or "artifact_id" in tool["files"])), None)
        if tool is None:
            raise mcp.refused("Инструмент недоступен в этом разделе MCP")
        yield session, tool, found.tools
    finally:
        await session.close()


def asr_model_options(tool, values):
    model = tool["schema"].get("properties", {}).get("model", {})
    options = model.get("x-studio-asr")
    if not isinstance(options, dict):
        return {}
    chosen = values.get("model", model.get("default"))
    if values.get("engine") == "dictation" or chosen in ("dictation", "gigaam-v3"):
        chosen = "gigaam"
    found = options.get(chosen) if isinstance(chosen, str) else None
    return found if isinstance(found, dict) else {}


def media_arguments(section, tool, values, supplied):
    properties = tool["schema"].get("properties", {})
    args = {key: value for key, value in values.items() if key in properties and key not in supplied}
    selected_model_argument(tool, args)
    if section == "transcribe" and properties.get("diarization", {}).get("type") == "boolean":
        options = asr_model_options(tool, args)
        if options.get("diarization") is False and (args.get("engine") == "dictation" or args.get("model") in ("dictation", "gigaam-v3")):
            args["model"] = "gigaam"
        args.setdefault("diarization", options.get("diarization", args.get("engine") != "dictation" or "num_speakers" in args))
    for key in tool["schema"].get("required", []):
        if key not in supplied and key not in args:
            prop = properties[key]
            if "const" in prop or "default" in prop:
                args[key] = prop.get("const", prop.get("default"))
            else:
                raise mcp.refused(f"Для MCP заполните поле «{clean_text(key, 80)}»", "invalid", 422)
    check_bounds(tool, args)
    return args


async def run_media(uid, section, source, session, tool, listed, data, mime, name, values=None):
    args = media_arguments(section, tool, source["arguments"] | (values or {}), {"artifact_id"})
    item = media_source_item(uid, section, source)
    if item["protected"] and mcp.has_url(args):
        raise mcp.refused("Защищённый источник MCP не принимает адреса")
    await session.ensure()
    args["artifact_id"] = (await upload_artifact(session, data, mime, name if accepts_name(listed) else None,
                                                transfer=artifact_transfer(listed)))["id"]
    return await media_result(uid, section, source, session, tool, listed, args)


async def media_result(uid, section, source, session, tool, listed, args):
    item = media_source_item(uid, section, source)
    selected_model_argument(tool, args)
    if item["protected"] and mcp.has_url(args):
        raise mcp.refused("Защищённый источник MCP не принимает адреса")
    operations.check(uid)
    await session.ensure()
    result = await call(session, tool["name"], args, timeout=speech.ASR_TIMEOUT_SEC)
    data = result.get("structuredContent")
    jid = data.get("id") if isinstance(data, dict) else None
    if not tool["jobs"] or not isinstance(jid, str) or not JOB_ID.fullmatch(jid):
        return result
    job_args = {"job_id": jid}
    try:
        async with asyncio.timeout(speech.ASR_TIMEOUT_SEC):
            while True:
                job = (await call(session, "job_status", job_args)).get("structuredContent")
                status = job.get("status") if isinstance(job, dict) else None
                if status == "completed":
                    response = (await call(session, "job_result", job_args)).get("structuredContent")
                    if isinstance(response, dict) and isinstance(response.get("result"), dict):
                        return {"structuredContent": response["result"]}
                    raise mcp.refused("MCP не вернул результат задания")
                if not isinstance(status, str) or status not in ACTIVE:
                    error = job.get("error") if isinstance(job, dict) else None
                    words = clean_text(error.get("message"), 600) if isinstance(error, dict) else ""
                    raise mcp.refused(words or "Задание MCP не завершилось")
                await clock.SLEEP(3)
    except TimeoutError:
        raise mcp.refused("Истекло время ожидания задания MCP") from None
    except asyncio.CancelledError:
        if any(entry.get("name") == "job_cancel" for entry in listed):
            try:
                await call(session, "job_cancel", job_args, timeout=DISCOVERY_TIMEOUT)
            except HTTPException:
                pass
        raise


async def transcript_segments(session, result):
    data = result.get("structuredContent")
    text = (result_text(data) if isinstance(data, dict) else "") or first_text(result, RESULT_MAX)
    raw = speech._segments({"segments": data.get("segments")} if isinstance(data, dict) else {})
    if raw:
        return [speech.Segment(s.start, s.end, s.speaker, clean_text(s.text, RESULT_MAX)) for s in raw]
    parsed = speech.segments_from_srt(text) or speech.segments_from_labeled(text)
    if not parsed and isinstance(data, dict):
        parsed = speech.segments_from_srt(await _srt_file(session, data))
    return parsed or speech._segments({"text": clean_text(text, RESULT_MAX)})


async def transcript_files(session, result):
    """Keep provider-generated protocols and subtitles beside the Studio transcript."""
    remaining = 32 << 20
    for aid, mime, name in artifacts(result.get("structuredContent")):
        if remaining <= 0 or (mime not in TICKET_MIME and mime != SRT_MIME):
            continue
        try:
            reply = await relay(session, aid, mime, SimpleNamespace(headers={}), name=name)
            if not isinstance(reply, ArtifactStream):
                continue
            try:
                if reply.status_code != 200:
                    continue
                mid = await media.save_stream(session.uid, reply.body_iterator, mime,
                                              name.replace("\\", "/").rsplit("/", 1)[-1] or "result", remaining)
            finally:
                await reply.stack.aclose()
        except (HTTPException, media.StorageError, ConnectionError):
            continue
        remaining -= state.DB.execute("SELECT size FROM media WHERE id = ?", (mid,)).fetchone()[0]
        yield mid


async def speech_audio(session, result):
    for block in blocks(result):
        mime, encoded = block.get("mimeType"), block.get("data")
        if block.get("type") == "audio" and mime in {"audio/wav", "audio/mpeg"} and isinstance(encoded, str):
            try:
                data = base64.b64decode(encoded, validate=True)
            except (ValueError, binascii.Error):
                break
            if data:
                return data, mime
    for aid, mime, name in artifacts(result.get("structuredContent")):
        if mime not in {"audio/wav", "audio/mpeg"}:
            continue
        response = await relay(session, aid, mime, SimpleNamespace(headers={}), name=name)
        if not isinstance(response, ArtifactStream):
            break
        data = bytearray()
        try:
            async for chunk in response.body_iterator:
                data += chunk
                if len(data) > 64 << 20:
                    raise mcp.refused("Аудио MCP превышает предел загрузки")
        except ConnectionError:
            raise mcp.refused("Не удалось скачать звук MCP") from None
        finally:
            await response.stack.aclose()
        if data:
            return bytes(data), mime
    raise mcp.refused("MCP не вернул аудио озвучки")


def artifact_transfer(tools):
    return next((tool for tool in tools if isinstance(tool, dict) and tool.get("name") == ARTIFACT_PREPARE_UPLOAD), None)


async def upload_artifact(session, data, mime, name=None, *, transfer=None, allow_transfer=None, allow_upload=None):
    """Файл на сервер MCP (`artifact_upload`) → `{id, path}`; `path` — путь файла на сервере, если сервер его
    сообщил (иначе пусто), `name` — имя файла для сервера (файлы чата)."""
    args = {"data_base64": base64.b64encode(data).decode(), "mime_type": mime}
    if name:
        args["name"] = name
    # Keep the normal response budget and allow for sending the encoded body at 512 KiB/s.
    timeout = mcp.TIMEOUT + math.ceil(len(args["data_base64"]) / (512 << 10))
    try:
        reply = await call(session, "artifact_upload", args, timeout=timeout, allow=allow_upload)
    except HTTPException as exc:
        if exc.status_code != 413:
            raise
        if transfer is None or (allow_transfer is not None and not allow_transfer()):
            raise mcp.refused("Файл больше предела сервера MCP", "too_big", 413) from None
    else:
        return uploaded_artifact(reply)
    name = name if accepts_name([transfer], ARTIFACT_PREPARE_UPLOAD) else None
    return await upload_artifact_chunks(session, data, mime, name, allow_transfer)


def uploaded_artifact(reply):
    item = reply.get("structuredContent")
    aid = item.get("id") if isinstance(item, dict) else None
    if not isinstance(aid, str) or not ARTIFACT_ID.fullmatch(aid):
        raise mcp.refused("MCP не вернул идентификатор файла")
    path = item.get("path")
    path = path if isinstance(path, str) and len(path) <= 1024 and path.isprintable() else ""
    return {"id": aid, "path": path}


def accepts_name(tools, tool_name="artifact_upload") -> bool:
    """Схема `artifact_upload` сервера принимает `name` — как у файлов чата (`mcp_files.sync`): имя файла уходит только
    такому серверу. По нему сервер называет итоги («Совещание — протокол.docx»), а не по номеру загрузки."""
    upload_tool = next((t for t in tools if isinstance(t, dict) and t.get("name") == tool_name), None)
    schema = upload_tool.get("inputSchema") if upload_tool else None
    return isinstance(schema, dict) and isinstance(schema.get("properties"), dict) and "name" in schema["properties"]


async def upload_artifact_chunks(session, data, mime, name, allow_transfer=None):
    from mcp_contracts import _failed, call as http_call

    total = len(data)
    args = {"size": total, "mime_type": mime, "storage": "local"}
    if name:
        args["name"] = name
    plan = await call(session, ARTIFACT_PREPARE_UPLOAD, args, allow=allow_transfer)
    aid = uploaded_artifact(plan)["id"]
    offered = plan["structuredContent"].get("chunk_size")
    if type(offered) is not int or offered < (64 << 10):
        raise mcp.refused("MCP вернул неверные параметры загрузки")
    chunk = min(offered, ARTIFACT_UPLOAD_CHUNK)
    for start in range(0, total, chunk):
        if allow_transfer is not None and not allow_transfer():
            raise mcp.refused("Подключение или права MCP изменились")
        end = min(start + chunk, total)
        code, part = await http_call(session, "PATCH", f"/artifacts/{aid}/content", content=data[start:end],
                                     headers={"Content-Range": f"bytes {start}-{end - 1}/{total}"},
                                     timeout=mcp.TIMEOUT + math.ceil((end - start) / (512 << 10)))
        if code != 200:
            raise _failed(code, part)
        if not isinstance(part, dict) or part.get("id") != aid or part.get("received") != end:
            raise mcp.refused("MCP не подтвердил загрузку файла")
    checksum = json.dumps({"sha256": hashlib.sha256(data).hexdigest()}).encode("ascii")
    if allow_transfer is not None and not allow_transfer():
        raise mcp.refused("Подключение или права MCP изменились")
    code, done = await http_call(session, "POST", f"/artifacts/{aid}/complete", content=checksum,
                                 content_type="application/json")
    if code != 200:
        raise _failed(code, done)
    if not isinstance(done, dict) or done.get("id") != aid or done.get("ready") is not True:
        raise mcp.refused("MCP не подтвердил загрузку файла")
    return uploaded_artifact({"structuredContent": done})


def upload_bytes(file):
    try:
        data = base64.b64decode(file.data or "", validate=True)
    except (ValueError, UnicodeError):
        raise mcp.refused("Неверные данные файла MCP", "invalid", 422) from None
    if not data or len(data) > UPLOAD_MAX:
        raise mcp.refused(f"Файл MCP должен быть непустым и не больше {UPLOAD_MAX >> 20} МиБ", "too_big", 413)
    return data


async def prepare_upload(session, kind, file, *, named=False, original_size=False):
    name = file.name.strip() if named and isinstance(file.name, str) and file.name.strip() else None
    if file.media_id is not None:
        item = mcp.row(session.uid, session.sid)
        protected_policy.require_media(session.uid, protected_policy.mcp_model_trusted(item), file.media_id)
        if kind != "image" or file.data is not None:
            raise mcp.refused("Выберите одно исходное фото", "invalid", 422)
        try:
            if original_size:
                raw = await forms.history_file(session.uid, file.media_id)
                data = await asyncio.to_thread(forms.normalize_image, raw, forms.HISTORY_PIXELS, fit=False)
            else:
                data = await forms.photo(session.uid, None, file.media_id)
        except forms.UploadError as exc:
            raise mcp.refused(str(exc), "invalid", exc.status) from None
        mime, name = "image/png", None
    else:
        data = upload_bytes(file)
        if kind == "image":
            try:
                pixels = forms.HISTORY_PIXELS if original_size else forms.MAX_PIXELS
                data = await asyncio.to_thread(forms.normalize_image, data, pixels, fit=not original_size)
            except forms.UploadError as exc:
                raise mcp.refused(str(exc), "invalid", exc.status) from None
            mime = "image/png"
        else:
            mime = forms.audio_type(file.mime_type, file.name)
            if mime not in INLINE_MIME:
                raise mcp.refused("Выберите звуковой файл MCP", "invalid", 415)
    if original_size and len(data) > forms.MAX_UPLOAD:
        raise mcp.refused("После подготовки фото больше 10 МиБ", "too_big", 413)
    return data, mime, name


async def upload(session, kind, file, *, named=False, original_size=False, transfer=None):
    data, mime, name = await prepare_upload(session, kind, file, named=named, original_size=original_size)
    return (await upload_artifact(session, data, mime, name, transfer=transfer))["id"]


async def prepare_photo_mask(uid, file, image, item):
    protected_policy.require_media(uid, protected_policy.mcp_model_trusted(item), file.media_id)
    if file.media_id and file.data is not None:
        raise mcp.refused("Выберите одну маску", "invalid", 422)
    try:
        raw = await forms.history_file(uid, file.media_id) if file.media_id else upload_bytes(file)
        return await asyncio.to_thread(images.prepare_brush_mask, raw, image)
    except forms.UploadError as exc:
        raise mcp.refused(str(exc), "invalid", exc.status) from None


async def voice_arguments(session, section, tool, voice_id, files, args, *, transfer=None):
    props = tool["schema"].get("properties", {})
    engine = props.get("engine", {}).get("enum")
    if (section != "speech" or files or "reference_artifact_id" not in tool["files"] or "reference_text" not in props
            or not isinstance(engine, list) or "clone" not in engine):
        raise mcp.refused("Инструмент MCP не принимает образец голоса", "invalid", 422)
    audio, text = await voices.reference(session.uid, voice_id)
    if not audio or len(audio) > UPLOAD_MAX:
        raise mcp.refused("Образец голоса превышает предел MCP", "too_big", 413)
    values = {"engine": "clone", "reference_text": text}
    check_bounds(tool, {**args, **values})
    aid = (await upload_artifact(session, audio, "audio/wav", transfer=transfer))["id"]
    return {**values, "reference_artifact_id": aid}


LIMIT_MAX = 10**6
ENUM_MAX = 64
ENUM_TEXT = 80


def _number(value):
    """Число предела: конечное и не больше LIMIT_MAX по модулю (bool — не число)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return (isinstance(value, int) or math.isfinite(value)) and abs(value) <= LIMIT_MAX


def field_limits(prop) -> dict | None:
    """Пределы поля схемы по тем же правилам, что `limits(key)` страницы (mcp-sections.js): {min, max, enum} или None —
    поле с бессмысленными пределами (не числа, min > max, больше LIMIT_MAX, enum длиннее ENUM_MAX или со значением
    длиннее ENUM_TEXT) не проверяет ни страница, ни сервер: решает сам инструмент."""
    if not isinstance(prop, dict):
        return None
    low, high = prop.get("minimum"), prop.get("maximum")
    if (low is not None and not _number(low)) or (high is not None and not _number(high)) or (
            low is not None and high is not None and low > high):
        return None
    choices = prop.get("enum")
    if choices is not None and (not isinstance(choices, list) or not 0 < len(choices) <= ENUM_MAX or not all(
            (isinstance(item, str) and len(item) <= ENUM_TEXT) or _number(item) for item in choices)):
        return None
    return {"min": low, "max": high, "enum": choices}


def check_bounds(tool: dict, args: dict) -> None:
    """Refuse values outside the limits the tool schema declares (`minimum`/`maximum`, `enum`) — the same limits the
    page form enforces (`field_limits`); a field with nonsense limits is left to the tool. Also the field types the page
    renders as extra fields (mcp-sections.js `extraFields`): `boolean` — only true/false, `integer` — a whole number,
    `string` with `maxLength` — a string that fits."""
    properties = tool["schema"].get("properties", {})
    for key, value in args.items():
        prop = properties.get(key)
        kind = prop.get("type") if isinstance(prop, dict) else None
        number = isinstance(value, (int, float)) and not isinstance(value, bool)
        name = clean_text(key, 80)
        if kind == "boolean" and not isinstance(value, bool):
            raise mcp.refused(f"Значение «{name}» — да или нет", "invalid", 422)
        if kind == "integer" and isinstance(value, float) and not value.is_integer():
            raise mcp.refused(f"Значение «{name}» — целое число", "invalid", 422)
        longest = prop.get("maxLength") if kind == "string" else None
        if (isinstance(longest, int) and not isinstance(longest, bool) and 0 < longest <= LIMIT_MAX
                and (not isinstance(value, str) or len(value) > longest)):
            raise mcp.refused(f"Значение «{name}» — строка до {longest} знаков", "invalid", 422)
        limits = field_limits(prop)
        if limits is None:
            continue
        low, high = limits["min"], limits["max"]
        if (low is not None or high is not None) and (
                not number or (low is not None and value < low) or (high is not None and value > high)):
            lo, hi = (int(bound) if isinstance(bound, float) and bound.is_integer() else bound for bound in (low, high))
            words = (f"Значение «{name}» — от {lo} до {hi}" if lo is not None and hi is not None
                     else f"Значение «{name}» — не меньше {lo}" if hi is None else f"Значение «{name}» — не больше {hi}")
            raise mcp.refused(words, "invalid", 422)
        choices = limits["enum"]
        if choices is not None and (isinstance(value, bool) or value not in choices):
            raise mcp.refused(f"Значение «{clean_text(key, 80)}» — не из списка инструмента", "invalid", 422)


@router.post("/{section}/servers/{sid}/run")
async def run(section: str, sid: int, request: Request):
    if section == "chat":
        raise mcp.refused("Для модели MCP откройте диалог", "not_found", 404)
    try:
        body = RunIn.model_validate_json(await forms.read_body(request, UPLOAD_MAX * 4 // 3 + PARAMS_MAX))
    except ValidationError:
        raise mcp.refused("Неверные параметры инструмента MCP", "invalid", 422) from None
    return await run_tool(section, sid, request.state.user.id, body)


def _check_read_source(uid: int, origin: speeches.Origin, url: str) -> None:
    restriction = speeches.read_restriction(uid, origin)
    if restriction and cleaner_route.is_external_url(url):
        raise HTTPException(409, restriction)


async def run_tool(section: str, sid: int, uid: int, body: RunIn, *, stamp=None):
    names = section_tools(section)
    item = mcp.row(uid, sid)
    mcp.require_destination(item["url"])
    if stamp is not None and stamp != mcp_sources.stamp(item["secret_enc"]):
        raise mcp.refused("Подключение или права MCP изменились")
    if body.origin is not None:
        if section != "speech" or body.record or body.files or body.voice_id:
            raise mcp.refused("Неверные параметры инструмента MCP", "invalid", 422)
        _check_read_source(uid, body.origin, item["url"])
    long_speech = section == "speech" and body.record and isinstance(body.arguments.get("text"), str)
    parameters = {key: value for key, value in body.arguments.items() if key != "text"} if long_speech else body.arguments
    if long_speech and len(body.arguments["text"]) > speeches.LONG_MAX:
        raise mcp.refused("Текст озвучки больше 200 000 знаков", "too_big", 413)
    try:
        arguments = json.dumps(parameters, allow_nan=False)
    except (ValueError, RecursionError):
        raise mcp.refused("Неверные параметры инструмента MCP", "invalid", 422) from None
    if body.tool not in names or len(arguments) > PARAMS_MAX or not access.tool_allowed(uid, sid, body.tool):
        raise mcp.refused("Инструмент недоступен в этом разделе MCP", "invalid", 422)
    if item["protected"] and mcp.has_url(body.arguments):
        raise mcp.refused(mcp.URL_REFUSED, "protected")
    session = mcp.Session(item, uid=uid)
    gallery_source = gallery_mask = None
    new_gallery_files = []
    try:
        if body.photo_job_id:
            prior = history_row(uid, "photo", body.photo_job_id)
            if section != "photo" or (prior["server_id"], prior["tool"], prior["stamp"]) != (
                    sid, body.tool, mcp_sources.stamp(session.stamp)):
                raise mcp.refused("Подключение или права MCP изменились")
        try:
            async with asyncio.timeout(DISCOVERY_TIMEOUT):
                listed = await session.tools()
        except TimeoutError:
            raise mcp.refused("MCP не успел вернуть список инструментов") from None
        tools = await tools_for_run(section, session, listed, uid, item)
        named = accepts_name(listed)
        transfer = artifact_transfer(listed)
        tool = next((candidate for candidate in tools if candidate["name"] == body.tool), None)
        if tool is None:
            raise mcp.refused("Инструмент недоступен в этом разделе MCP")
        args = {key: value for key, value in body.arguments.items() if key not in body.files}
        if stamp is not None:  # Replay may restore parameters from an older tool schema.
            args = {key: value for key, value in args.items() if key in tool["schema"].get("properties", {})}
        selected_model_argument(tool, args)
        if not body.files.keys() <= tool["files"].keys():
            raise mcp.refused("Инструмент не принимает этот файл MCP", "invalid", 422)
        mask_file = body.files.get("mask_artifact_id")
        if mask_file is not None and ("artifact_id" not in body.files or body.voice_id or args.get("n", 1) != 1):
            raise mcp.refused("Для правки кистью нужно одно исходное фото и одна маска", "invalid", 422)
        parts = []
        if long_speech and "text" in args:
            cap = tool["schema"].get("properties", {}).get("text", {}).get("maxLength")
            limit = min(cap, speeches.TEXT_MAX) if type(cap) is int and cap > 0 else speeches.TEXT_MAX
            if len(args["text"]) > limit:
                if len(args["text"]) <= SPEECH_PARTS_MAX * limit:
                    parts = speeches.split_text(args["text"], limit)
                if not parts or len(parts) > SPEECH_PARTS_MAX:
                    raise mcp.refused("Слишком много частей озвучки для выбранного инструмента", "too_big", 413)
                args["text"] = parts[0]
        if body.voice_id:
            for key in ("voice", "reference_artifact_id"):
                args.pop(key, None)
            args.update(await voice_arguments(session, section, tool, body.voice_id, body.files, args, transfer=transfer))
        else:
            check_bounds(tool, args)
            keep_source = (section == "video" and body.tool in VIDEO_TOOLS
                           or section == "photo" and body.tool in PHOTO_SOURCE_TOOLS)
            for key, file in body.files.items():
                if key == "mask_artifact_id":
                    continue  # mask and image use the same normalized dimensions
                if key == "artifact_id" and (mask_file is not None or (body.record and keep_source)):
                    image, mime, name = await prepare_upload(session, "image", file, named=named,
                                                             original_size=body.tool == "upscale_image")
                    mask = await prepare_photo_mask(uid, mask_file, image, item) if mask_file is not None else None
                    args[key] = (await upload_artifact(session, image, mime, name, transfer=transfer))["id"]
                    if mask is not None:
                        args["mask_artifact_id"] = (await upload_artifact(session, mask, "image/png", transfer=transfer))["id"]
                    if body.record:
                        operations.check(uid)
                        gallery_source = file.media_id
                        if gallery_source is None:
                            gallery_source = await media.save_async(uid, image, mime, "studio-source.png", thumb=True)
                            new_gallery_files.append(gallery_source)
                        if mask is not None:
                            gallery_mask = mask_file.media_id
                            if gallery_mask is None:
                                gallery_mask = await media.save_async(uid, mask, "image/png", "studio-mask.png")
                                new_gallery_files.append(gallery_mask)
                else:
                    args[key] = await upload(session, tool["files"][key], file, named=named,
                                             original_size=body.tool == "upscale_image", transfer=transfer)
        check_bounds(tool, args)
        if not access.tool_allowed(uid, sid, body.tool):   # правило могли сменить, пока шла загрузка файла
            raise mcp.refused("Инструмент недоступен в этом разделе MCP", "invalid", 422)
        if mcp.row(uid, sid)["protected"] and mcp.has_url(body.arguments):
            raise mcp.refused(mcp.URL_REFUSED, "protected")
        if body.record:
            operations.check(uid)
        if len(parts) > 1:
            batch = {"parts": parts, "args": {key: val for key, val in args.items() if key != "text"},
                     "jobs": tool["jobs"]}
            return await record_result(session, section, item["name"], body.tool, args, None, SPEECH_QUEUE,
                                       speech_batch=batch)
        if body.origin is not None:
            _check_read_source(uid, body.origin, session.url)
        result = await call(session, body.tool, args, section_tool=True)
        data = result.get("structuredContent")
        jid = data.get("id") if isinstance(data, dict) else None
        if body.record:
            remote_id = jid if tool["jobs"] and isinstance(jid, str) and JOB_ID.fullmatch(jid) else None
            return await record_result(session, section, item["name"], body.tool, args, result, remote_id,
                                       gallery_source=gallery_source, gallery_mask=gallery_mask)
        if tool["jobs"] and isinstance(jid, str) and JOB_ID.fullmatch(jid):
            return {"job": ticket(session, section, "job", jid), "status": "queued"}
        return await shown(session, section, result)
    except TimeoutError:
        raise mcp.refused("MCP не ответил вовремя") from None
    finally:
        try:
            await session.close()
        finally:
            for mid in new_gallery_files:
                if not media.referenced(uid, mid):
                    await media.delete_async(uid, mid)


async def tools_for_run(section, session, listed, uid, item):
    tools = list(supported(section, listed, uid=uid, sid=session.sid, item=item))
    chosen = model_selection(session.sid, section)
    if chosen is not None:
        await section_models(section, session, tools, listed, uid)
    return restrict_tools(tools, chosen)


class JobIn(BaseModel):
    ticket: str = Field(max_length=1024)


@router.post("/{section}/status")
async def status(section: str, body: JobIn, request: Request):
    section_tools(section)
    session, (jid,) = redeem(request, section, body.ticket, "job")
    try:
        await session.initialize()
        job = (await call(session, "job_status", {"job_id": jid})).get("structuredContent")
        if not isinstance(job, dict) or not isinstance(job.get("status"), str):
            raise mcp.refused("MCP вернул неверное состояние задания")
        if job["status"] == "completed":
            reply = (await call(session, "job_result", {"job_id": jid})).get("structuredContent")
            if isinstance(reply, dict) and isinstance(reply.get("result"), dict):
                return await shown(session, section, {"structuredContent": reply["result"]})
            raise mcp.refused("MCP не вернул результат задания")
        error = job.get("error")
        return {"status": clean_text(job["status"], 80), "active": job["status"] in ACTIVE,
                "error": clean_text(error.get("message"), 600) if isinstance(error, dict) else ""}
    finally:
        await session.close()


HISTORY_PAGE = 30
HISTORY_MAX_WAIT = 3 * 3600
HISTORY_BATCH = 12
HISTORY_ACTIVE: set[str] = set()


def history_view(row, *, details=True):
    output = {key: row[key] for key in ("id", "server", "tool", "model", "prompt", "created", "status", "error")} | {
        "active": row["remote_id"] is not None, "server_id": row["server_id"],
        "result": json.loads(row["result"]) if details and row["result"] else None,
    }
    if output["result"] is not None:
        output["result"].pop("speech_batch", None)
        output["result"].pop("translate", None)
        if pending := output["result"].pop("retry_artifacts", []):
            output["retry_files"] = len(pending)
    if not details:
        output["has_photo"] = bool(row["has_photo"])
        output["has_video"] = bool(row["has_video"])
        if row["retry_files"]:
            output["retry_files"] = row["retry_files"]
    return output


async def record_result(session, section, server, tool, args, result, remote_id, *, gallery_source=None, gallery_mask=None,
                        speech_batch=None):
    operations.check(session.uid)
    rid = uuid.uuid4().hex
    stamp = mcp_sources.stamp(session.stamp)
    text = "\n\n".join(speech_batch["parts"]) if speech_batch else args.get("text")
    prompt = clean_text(args.get("prompt") or text, 24_000)
    model = clean_text(args.get("model"), MODEL_ID_MAX)
    metadata = {}
    if section == "photo":
        if gallery_source is not None:
            metadata["source_media_id"] = gallery_source
        if gallery_mask is not None:
            metadata["mask_media_id"] = gallery_mask
        size = args.get("size")
        if isinstance(size, str) and re.fullmatch(r"[1-9][0-9]{0,4}x[1-9][0-9]{0,4}", size):
            metadata["size"] = size
        seed, strength = args.get("seed"), args.get("strength")
        if type(seed) is int and 0 <= seed <= 2**53 - 1 and args.get("n", 1) == 1:
            metadata["seed"] = seed
        if type(strength) in (int, float) and 0 <= strength <= 1:
            metadata["strength"] = strength
    initial = {"photo": metadata} if metadata else {}
    if speech_batch:
        initial["speech_batch"] = speech_batch
    if section == "translate":
        import translate
        if translation := translate.mcp_metadata(args, session.sid):
            initial["translate"] = translation
    if section == "video" and tool in VIDEO_TOOLS:
        initial["video"] = {"source_media_id": gallery_source,
                            "arguments": {key: value for key, value in args.items() if key not in {"artifact_id", "prompt"}}}
    state.DB.execute("BEGIN")
    try:
        state.DB.execute("INSERT INTO mcp_section_jobs(id, user_id, section, server_id, server, tool, model, prompt, "
                         "created, stamp, remote_id, status, result) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                         (rid, session.uid, section, session.sid, server, tool, model, prompt, clock.NOW(), stamp,
                          remote_id, "queued" if remote_id else "saving", json.dumps(initial) if initial else None))
        state.DB.executemany("INSERT INTO mcp_section_files(job_id, user_id, media_id) VALUES (?, ?, ?)",
                             ((rid, session.uid, mid) for mid in dict.fromkeys((gallery_source, gallery_mask))
                              if mid and media.alive(session.uid, mid)))
        state.DB.execute("COMMIT")
    except BaseException:
        state.DB.execute("ROLLBACK")
        raise
    if remote_id is None:
        try:
            await save_history(session, section, rid, result)
        except BaseException:
            end_history(rid, "failed", "Не удалось сохранить результат MCP")
            raise
    return {"history": history_view(state.DB.execute("SELECT * FROM mcp_section_jobs WHERE id = ?", (rid,)).fetchone())}


def end_history(rid, status, error=""):
    row = state.DB.execute("UPDATE mcp_section_jobs SET status = ?, error = ?, remote_id = NULL, finished = ?,"
                           " result = CASE WHEN section = 'speech' THEN json_remove(result, '$.speech_batch') ELSE result END"
                           " WHERE id = ? RETURNING section", (status, error, clock.NOW(), rid)).fetchone()
    if row and row["section"] == "transcribe":
        import transcripts
        transcripts.import_mcp_history(rid)


async def cancel_gallery(uid, section, rid):
    row = history_row(uid, section, rid)
    if row["status"] not in GALLERY_ACTIVE:
        return
    if rid in HISTORY_ACTIVE or not row["remote_id"]:
        raise mcp.refused("Задание обновляется — попробуйте ещё раз")
    if section == "photo":
        # Like direct image generation, Studio discards the result of a cancelled request.
        end_history(rid, "cancelled", "отменено")
        return
    item = media_source_item(uid, section, {"server_id": row["server_id"], "tool": row["tool"],
                                           "stamp": row["stamp"], "arguments": {}})
    session = mcp.Session(item, uid=uid)
    HISTORY_ACTIVE.add(rid)
    try:
        await session.ensure()
        result = await call(session, "job_cancel", {"job_id": row["remote_id"]})
        status = result.get("structuredContent")
        if not isinstance(status, dict) or status.get("status") != "cancelled":
            raise mcp.refused("Сервер MCP пока не подтвердил отмену")
        end_history(rid, "cancelled", "отменено")
    finally:
        HISTORY_ACTIVE.discard(rid)
        await session.close()


async def _save_artifact(session, aid, mime, name, maximum):
    reply = await relay(session, aid, mime, SimpleNamespace(headers={}), name=name)
    if not isinstance(reply, ArtifactStream):
        raise ValueError("artifact response")
    try:
        if reply.status_code != 200:
            raise ValueError("incomplete artifact")

        async def nonempty():
            size = 0
            async for chunk in reply.body_iterator:
                size += len(chunk)
                yield chunk
            if size == 0:
                raise ConnectionError("MCP artifact is empty")

        return await media.save_stream(session.uid, nonempty(), mime, name, maximum)
    finally:
        await reply.stack.aclose()


async def save_history(session, section, rid, result):
    output = await shown(session, section, result)
    operations.check(session.uid)
    data = result.get("structuredContent")
    sources = iter(artifacts(data) if isinstance(data, dict) else ())
    remaining = DOWNLOAD_MAX
    saved, media_ids, retryable = [], [], []
    missing = False
    row = state.DB.execute("SELECT result, tool FROM mcp_section_jobs WHERE id = ?", (rid,)).fetchone()
    stored = row["result"]
    previous = json.loads(stored) if stored else {}
    batch = previous.get("speech_batch")
    if batch:
        remaining -= state.DB.execute(
            "SELECT COALESCE(SUM(m.size), 0) FROM mcp_section_files f JOIN media m ON m.id = f.media_id WHERE f.job_id = ?",
            (rid,)).fetchone()[0]
    for file in output["files"]:
        aid = None
        mime = file["mime"]
        name = clean_text(file.get("name"), 120).replace("\\", "/").rsplit("/", 1)[-1]
        name = name or "result" + media.EXT.get(mime, ".bin")
        try:
            if "url" in file:
                source = next(sources, None)
                if source is None:
                    missing = True
                    continue
                aid, _, _ = source
                mid = await _save_artifact(session, aid, mime, name, remaining)
            else:
                raw = base64.b64decode(file["base64"], validate=True)
                if not raw or len(raw) > remaining:
                    raise ValueError("result size")
                mid = await media.save_async(session.uid, raw, mime, name, thumb=mime.startswith("image/"))
        except (HTTPException, media.StorageError, ConnectionError, ValueError, binascii.Error):
            missing = True
            if aid and not batch and ((section == "photo" and mime.startswith("image/"))
                                      or (section == "video" and mime.startswith("video/"))):
                retryable.append({"id": aid, "mime": mime, "name": name})
            continue
        remaining -= state.DB.execute("SELECT size FROM media WHERE id = ?", (mid,)).fetchone()[0]
        media_ids.append(mid)
        saved.append({"mime": mime, "name": name, "url": f"/api/media/{mid}"})
    output["files"] = previous.get("files", []) + saved if batch else saved
    if retryable:
        output["retry_artifacts"] = retryable
    operations.check(session.uid)
    if section == "photo":
        output["photo"] = images.mcp_photo_metadata(output | previous)
        if isinstance(data, dict) and len(saved) == 1:
            seed = data.get("seed")
            if type(seed) is int and 0 <= seed <= 2**53 - 1:
                output["photo"]["seed"] = seed
    elif section == "video":
        metadata = previous.get("video")
        if metadata is not None:
            metadata["finished"] = clock.NOW()
            seed = data.get("seed") if isinstance(data, dict) else None
            if type(seed) is int and 0 <= seed <= 2**53 - 1:
                metadata["seed"] = seed
            output["video"] = metadata
    audio_missing = batch and not any(file["mime"].startswith("audio/") for file in saved)
    if batch and not audio_missing and not missing and batch["parts"][1:]:
        output["speech_batch"] = {**batch, "parts": batch["parts"][1:]}
    state.DB.execute("BEGIN")
    try:
        state.DB.executemany("INSERT INTO mcp_section_files(job_id, user_id, media_id) VALUES (?, ?, ?)",
                             ((rid, session.uid, mid) for mid in media_ids))
        if (section == "translate" and previous.get("translate") and output["text"].strip()
                and not output["files"] and not missing):
            import translate
            if translate.store_mcp_translation(session.uid, rid, previous["translate"], output["text"]):
                output["translation_id"] = rid
        state.DB.execute("UPDATE mcp_section_jobs SET result = ? WHERE id = ?",
                         (json.dumps(output, ensure_ascii=False), rid))
        if "speech_batch" in output:
            state.DB.execute("UPDATE mcp_section_jobs SET status = 'queued', remote_id = ? WHERE id = ?",
                             (SPEECH_QUEUE, rid))
        else:
            required = ("image/" if section == "photo" and row["tool"] in images.MCP_PHOTO_TOOLS else
                        "video/" if section == "video" and row["tool"] in VIDEO_TOOLS else None)
            required_missing = required and not any(file["mime"].startswith(required) for file in saved)
            failed = audio_missing or required_missing or (missing and (batch or not (saved or output["text"])))
            end_history(rid, "failed" if failed else "completed",
                        "MCP не вернул аудио для части озвучки" if audio_missing else
                        "Часть файлов MCP не удалось сохранить" if missing and output["files"] else
                        "Файлы MCP не удалось сохранить" if missing else
                        "MCP не вернул файл результата" if required_missing else "")
        state.DB.execute("COMMIT")
    except BaseException:
        state.DB.execute("ROLLBACK")
        raise


async def start_speech_part(session, row, item):
    mcp.require_destination(item["url"])
    rid = row["id"]
    batch = json.loads(row["result"])["speech_batch"]
    try:
        with operations.bind(session.uid):
            operations.check(session.uid)
            args = {**batch["args"], "text": batch["parts"][0]}
            if cleaner_route.web_only() or model_selection(session.sid, "speech") is not None:
                async with asyncio.timeout(DISCOVERY_TIMEOUT):
                    listed = await session.tools()
                tools = await tools_for_run("speech", session, listed, session.uid, item)
                tool = next((tool for tool in tools if tool["name"] == row["tool"]), None)
                if tool is None:
                    raise mcp.refused("Подключение или права MCP изменились")
                selected_model_argument(tool, args)
            if not access.tool_allowed(session.uid, session.sid, row["tool"]):
                raise mcp.refused("Подключение или права MCP изменились")
            operations.check(session.uid)
            # До отправки очередь можно продолжить. После отправки повтор может создать второе задание.
            if not state.DB.execute("UPDATE mcp_section_jobs SET status = 'saving'"
                                    " WHERE id = ? AND status = 'queued' AND remote_id = ?", (rid, SPEECH_QUEUE)).rowcount:
                return
            result = await call(session, row["tool"], args, section_tool=True)
            operations.check(session.uid)
            data = result.get("structuredContent")
            remote = data.get("id") if isinstance(data, dict) else None
            if batch["jobs"] and isinstance(remote, str) and JOB_ID.fullmatch(remote):
                state.DB.execute("UPDATE mcp_section_jobs SET status = 'queued', remote_id = ? WHERE id = ?", (remote, rid))
            else:
                await save_history(session, "speech", rid, result)
    except (HTTPException, TimeoutError):
        end_history(rid, "failed", "Не удалось запустить часть озвучки MCP")


def stop_user(uid):
    state.DB.execute("UPDATE mcp_section_jobs SET remote_id=NULL, status='cancelled', finished=?"
                     " WHERE user_id=? AND (remote_id IS NOT NULL OR status='saving')", (clock.NOW(), uid))


async def refresh_history(row):
    rid, uid, sid = row["id"], row["user_id"], row["server_id"]
    if rid in HISTORY_ACTIVE:
        return
    HISTORY_ACTIVE.add(rid)
    try:
        if not state.DB.execute("SELECT 1 FROM users WHERE id=? AND disabled=0", (uid,)).fetchone():
            stop_user(uid)
            return
        if clock.NOW() - row["created"] > HISTORY_MAX_WAIT:
            end_history(rid, "failed", "Истекло время ожидания задания MCP")
            return
        try:
            item = mcp.row(uid, sid)
            mcp.require_destination(item["url"])
            if (not item["enabled"] or row["stamp"] != mcp_sources.stamp(item["secret_enc"])
                    or not access.tool_allowed(uid, sid, row["tool"])):
                raise mcp.refused("Подключение или права MCP изменились")
        except HTTPException:
            end_history(rid, "failed", "Подключение или права MCP изменились")
            return
        session = mcp.Session(item, uid=uid)
        try:
            await session.initialize()
            if row["remote_id"] == SPEECH_QUEUE:
                if state.DB.execute("SELECT 1 FROM mcp_section_jobs WHERE id = ?", (rid,)).fetchone():
                    if row["status"] == "queued":
                        await start_speech_part(session, row, item)
                    else:
                        end_history(rid, "failed", "Не удалось запустить часть озвучки MCP")
                return
            args = {"job_id": row["remote_id"]}
            job = (await call(session, "job_status", args, timeout=DISCOVERY_TIMEOUT)).get("structuredContent")
            if not isinstance(job, dict) or not isinstance(job.get("status"), str):
                return
            status = job["status"]
            if status in ACTIVE:
                state.DB.execute("UPDATE mcp_section_jobs SET status = ? WHERE id = ?", (status, rid))
            elif status == "completed":
                response = (await call(session, "job_result", args, timeout=DISCOVERY_TIMEOUT)).get("structuredContent")
                if isinstance(response, dict) and isinstance(response.get("result"), dict):
                    with operations.bind(uid):
                        operations.check(uid)
                        if state.DB.execute("SELECT 1 FROM mcp_section_jobs WHERE id = ?", (rid,)).fetchone():
                            await save_history(session, row["section"], rid, {"structuredContent": response["result"]})
                else:
                    end_history(rid, "failed", "MCP не вернул результат задания")
            else:
                error = job.get("error")
                words = clean_text(error.get("message"), 600) if isinstance(error, dict) else ""
                end_history(rid, clean_text(status, 80), words or "Задание MCP не завершилось")
        except HTTPException as error:
            if error.status_code == 401 or (isinstance(error.detail, dict) and
                                            error.detail.get("code") in ("history_changed", "cleaner_forced")):
                end_history(rid, "cancelled")
        except TimeoutError:
            pass
        finally:
            await session.close()
    finally:
        HISTORY_ACTIVE.discard(rid)


async def watch_history():
    for rid, remote in state.DB.execute("SELECT id, remote_id FROM mcp_section_jobs WHERE status = 'saving'").fetchall():
        if remote == SPEECH_QUEUE:
            end_history(rid, "failed", "Не удалось запустить часть озвучки MCP")
        elif remote is None:
            end_history(rid, "failed", "Сохранение результата прервано перезапуском Studio")
    cursor = (0.0, "")
    while True:
        rows = state.DB.execute("SELECT * FROM mcp_section_jobs WHERE remote_id IS NOT NULL"
                                " AND user_id IN (SELECT id FROM users WHERE disabled=0) AND (created, id) > (?, ?)"
                                " ORDER BY created, id LIMIT ?", (*cursor, HISTORY_BATCH)).fetchall()
        if rows:
            await asyncio.gather(*(refresh_history(row) for row in rows), return_exceptions=True)
            cursor = (rows[-1]["created"], rows[-1]["id"])
        if len(rows) < HISTORY_BATCH:
            cursor = (0.0, "")
            await asyncio.sleep(4)


@router.get("/{section}/history")
async def history(section: str, request: Request, before: str = "", without_clips: bool = False):
    section_tools(section)
    uid = request.state.user.id
    if before and not forms.MEDIA_ID_RE.fullmatch(before):
        raise mcp.refused("Неверная страница истории MCP", "invalid", 422)
    cursor = state.DB.execute("SELECT created, rowid FROM mcp_section_jobs WHERE user_id = ? AND section = ? AND id = ?",
                              (uid, section, before)).fetchone() if before else None
    if before and cursor is None:
        raise mcp.refused("Запись истории MCP недоступна", "not_found", 404)
    extra = " AND (created, rowid) < (?, ?)" if cursor else ""
    has_video = ("EXISTS (SELECT 1 FROM mcp_section_files f JOIN media m ON m.id = f.media_id"
                 " WHERE f.job_id = j.id AND f.user_id = j.user_id AND m.mime LIKE 'video/%')")
    filtered = without_clips and section == "video"
    if filtered:
        extra += (f" AND (json_type(j.result, '$.retry_artifacts') = 'array' OR NOT"
                  f" (j.tool IN {tuple(sorted(VIDEO_TOOLS))} AND (j.status <> 'completed' OR {has_video})))")
    if section == "translate":
        extra += " AND json_extract(j.result, '$.translation_id') IS NULL"
    if section == "transcribe":
        extra += (" AND NOT EXISTS (SELECT 1 FROM transcripts t WHERE t.id = j.id AND t.user_id = j.user_id"
                  " AND t.deleted IS NOT NULL)")
    rows = state.DB.execute("SELECT j.*, EXISTS (SELECT 1 FROM mcp_section_files f JOIN media m ON m.id = f.media_id"
                            " WHERE f.job_id = j.id AND m.mime LIKE 'image/%'"
                            f" AND {images.MCP_PHOTO_RESULT}) AS has_photo,"
                            f" {has_video} AS has_video, json_array_length(j.result, '$.retry_artifacts') AS retry_files"
                            " FROM mcp_section_jobs j WHERE user_id = ? AND section = ?"
                            + extra + " ORDER BY created DESC, rowid DESC LIMIT ?",
                            (uid, section, *(tuple(cursor) if cursor else ()), HISTORY_PAGE + 1)).fetchall()
    page = {"items": [history_view(row, details=False) for row in rows[:HISTORY_PAGE]],
            "next": rows[HISTORY_PAGE - 1]["id"] if len(rows) > HISTORY_PAGE else None}
    if filtered and not before:
        active = state.DB.execute("SELECT * FROM mcp_section_jobs WHERE user_id = ? AND section = 'video'"
                                  " AND remote_id IS NOT NULL ORDER BY created DESC, rowid DESC LIMIT 1", (uid,)).fetchone()
        page["active"] = history_view(active) if active is not None else None
    return page


def history_row(uid, section, rid):
    section_tools(section)
    visible = (" AND NOT EXISTS (SELECT 1 FROM transcripts t WHERE t.id = j.id AND t.user_id = j.user_id"
               " AND t.deleted IS NOT NULL)"
               if section == "transcribe" else "")
    row = state.DB.execute("SELECT * FROM mcp_section_jobs j WHERE user_id = ? AND section = ? AND id = ?" + visible,
                           (uid, section, rid)).fetchone()
    if row is None:
        raise mcp.refused("Запись истории MCP недоступна", "not_found", 404)
    return row


@router.get("/{section}/history/{rid}")
async def history_item(section: str, rid: str, request: Request):
    row = history_row(request.state.user.id, section, rid)
    return history_view(row)


@router.post("/{section}/history/{rid}/retry-files")
async def retry_files(section: str, rid: str, request: Request):
    uid = request.state.user.id
    row = history_row(uid, section, rid)
    saved = json.loads(row["result"] or "{}")
    pending = saved.get("retry_artifacts") if isinstance(saved, dict) else None
    if (section not in ("photo", "video") or row["remote_id"] or rid in HISTORY_ACTIVE
            or not isinstance(pending, list) or not pending
            or not isinstance(saved.get("files"), list)
            or any(not isinstance(f, dict) or not isinstance(f.get("url"), str) for f in saved["files"])
            or any(not isinstance(f, dict) or not all(isinstance(f.get(k), str) for k in ("id", "mime", "name"))
                   for f in pending)):
        raise mcp.refused("Нет доступной повторной передачи", "gone", 409)
    item = media_source_item(uid, section, {"server_id": row["server_id"], "tool": row["tool"],
                                           "stamp": row["stamp"], "arguments": {}})
    session = mcp.Session(item, uid=uid)
    HISTORY_ACTIVE.add(rid)
    try:
        await session.ensure()
        remaining = DOWNLOAD_MAX - state.DB.execute(
            "SELECT coalesce(sum(size), 0) FROM media WHERE user_id = ? AND id IN (SELECT value FROM json_each(?))",
            (uid, json.dumps([file["url"].removeprefix("/api/media/") for file in saved["files"]]))).fetchone()[0]
        for file in list(pending):
            with operations.bind(uid):
                operations.check(uid)
                history_row(uid, section, rid)
                try:
                    mid = await _save_artifact(session, file["id"], file["mime"], file["name"], remaining)
                except HTTPException as error:
                    operations.check(uid)
                    if error.status_code != 404:
                        continue
                    pending.remove(file)
                    saved["expired_artifacts"] = saved.get("expired_artifacts", 0) + 1
                    state.DB.execute("UPDATE mcp_section_jobs SET result = ? WHERE id = ?",
                                     (json.dumps(saved, ensure_ascii=False), rid))
                    continue
                except (media.StorageError, ConnectionError, ValueError):
                    continue
                try:
                    state.DB.execute("BEGIN")
                    operations.check(uid)
                    state.DB.execute("INSERT INTO mcp_section_files(job_id, user_id, media_id) VALUES (?, ?, ?)",
                                     (rid, uid, mid))
                    remaining -= state.DB.execute("SELECT size FROM media WHERE id = ?", (mid,)).fetchone()[0]
                    pending.remove(file)
                    saved["files"].append({"mime": file["mime"], "name": file["name"], "url": f"/api/media/{mid}"})
                    state.DB.execute("UPDATE mcp_section_jobs SET result = ?, status = 'completed' WHERE id = ?",
                                     (json.dumps(saved, ensure_ascii=False), rid))
                    state.DB.execute("COMMIT")
                except BaseException:
                    state.DB.execute("ROLLBACK")
                    await media.delete_async(uid, mid)
                    raise
        error = ("Часть файлов MCP не удалось сохранить" if pending else
                 "Срок хранения части файлов MCP истёк" if saved.get("expired_artifacts") else "")
        if not pending:
            saved.pop("retry_artifacts", None)
        state.DB.execute("UPDATE mcp_section_jobs SET result = ?, error = ? WHERE id = ?",
                         (json.dumps(saved, ensure_ascii=False), error, rid))
        return history_view(history_row(uid, section, rid))
    finally:
        HISTORY_ACTIVE.discard(rid)
        await session.close()


@router.delete("/{section}/history/{rid}", status_code=204)
async def delete_history(section: str, rid: str, request: Request):
    uid = request.state.user.id
    row = history_row(uid, section, rid)
    if section == "transcribe" and state.DB.execute(
        "SELECT 1 FROM transcripts WHERE id = ? AND user_id = ? AND legacy_result IS NOT NULL", (rid, uid)
    ).fetchone():
        import transcripts
        return await transcripts.delete(rid, request)
    if section == "translate" and row["result"] and json.loads(row["result"]).get("translation_id"):
        raise mcp.refused("Запись истории MCP недоступна", "not_found", 404)
    if row["remote_id"] or row["status"] == "saving" or rid in HISTORY_ACTIVE:
        raise mcp.refused("Дождитесь завершения задания MCP")
    mids = state.DB.execute("SELECT media_id FROM mcp_section_files WHERE job_id = ?", (rid,)).fetchall()
    state.DB.execute("BEGIN")
    try:
        share_kind = {"photo": "images", "video": "videos"}.get(section)
        if share_kind:
            state.DB.execute("DELETE FROM chat_shares WHERE user_id = ? AND item_kind = ? AND item_id IN"
                             " (SELECT media_id FROM mcp_section_files WHERE job_id = ?)", (uid, share_kind, rid))
        state.DB.execute("DELETE FROM mcp_section_jobs WHERE id = ?", (rid,))
        state.DB.execute("COMMIT")
    except BaseException:
        state.DB.execute("ROLLBACK")
        raise
    for (mid,) in mids:
        if not media.referenced(uid, mid):
            await media.delete_async(uid, mid)
    return Response(status_code=204)


def trash_gallery(row, section, *, source_id=None):
    if row["status"] in GALLERY_ACTIVE:
        raise HTTPException(409, {"code": "running", "message": "сначала отмените"})
    state.DB.execute("INSERT INTO mcp_gallery_trash(id, user_id, mcp_job_id, section, media_id, source_media_id,"
                     " prompt, created, deleted) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                     (row["id"], row["user_id"], row["mcp_job_id"], section, row["media_id"], source_id,
                      row["prompt"], row["created"], clock.NOW()))


async def purge_gallery(uid, item_id):
    row = state.DB.execute("SELECT g.*, j.status, json_extract(j.result, '$.photo.mask_media_id') AS mask_id"
                           " FROM mcp_gallery_trash g JOIN mcp_section_jobs j ON j.id = g.mcp_job_id"
                           " WHERE g.id = ? AND g.user_id = ?", (item_id, uid)).fetchone()
    if row is not None:
        await delete_gallery_file(row, source_id=row["source_media_id"], mask_id=row["mask_id"],
                                  share_kind="images" if row["section"] == "photo" else "videos")


async def delete_gallery_file(row, *, source_id=None, mask_id=None, share_kind=None):
    """Drop one result, retaining the job and inputs while another output still refers to them."""
    uid, job_id, mid = row["user_id"], row["mcp_job_id"], row["media_id"]
    if row["status"] in GALLERY_ACTIVE or row["mcp_job_id"] in HISTORY_ACTIVE:
        raise HTTPException(409, {"code": "running", "message": "Дождитесь завершения задания MCP"})
    state.DB.execute("BEGIN")
    try:
        state.DB.execute("DELETE FROM mcp_gallery_trash WHERE id = ? AND user_id = ?", (row["id"], uid))
        if share_kind and mid:
            state.DB.execute("DELETE FROM chat_shares WHERE user_id = ? AND item_kind = ? AND item_id = ?",
                             (uid, share_kind, mid))
        state.DB.execute("DELETE FROM mcp_section_files WHERE job_id = ? AND user_id = ? AND media_id = ?", (job_id, uid, mid))
        remaining = state.DB.execute("SELECT result FROM mcp_section_jobs WHERE id = ? AND EXISTS"
                                    " (SELECT 1 FROM mcp_section_files WHERE job_id = ? AND media_id IS NOT ? AND media_id IS NOT ?)",
                                    (job_id, job_id, source_id, mask_id)).fetchone()
        if remaining is None:
            state.DB.execute("DELETE FROM mcp_section_jobs WHERE id = ?", (job_id,))
        elif remaining["result"]:
            result = json.loads(remaining["result"])
            result["files"] = [file for file in result.get("files", []) if file["url"] != f"/api/media/{mid}"]
            state.DB.execute("UPDATE mcp_section_jobs SET result = ? WHERE id = ?", (json.dumps(result, ensure_ascii=False), job_id))
        state.DB.execute("COMMIT")
    except BaseException:
        state.DB.execute("ROLLBACK")
        raise
    for media_id in {mid, source_id, mask_id} - {None}:
        if not media.referenced(uid, media_id):
            await media.delete_async(uid, media_id)


class ArtifactStream(StreamingResponse):
    def __init__(self, stack, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.stack = stack

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            await self.stack.aclose()


@router.get("/{section}/files/{encoded}")
async def download(section: str, encoded: str, request: Request):
    if section != "jobs":  # A separate, owner-bound ticket from the MCP jobs contract.
        section_tools(section)
    session, (aid, mime, *name) = redeem(request, section, encoded, "file")    # билеты до 0.41.0 — без имени
    return await relay(session, aid, mime, request, name=name[0] if name and isinstance(name[0], str) else "")


GONE_FILE = "Файла больше нет на сервере MCP"


def endpoint(session: mcp.Session, path: str) -> httpx.URL:
    """Адрес маршрута контракта на хосте сервера MCP: тот же хост и порт, путь — из кода Studio (`/artifacts/…`,
    `/status`, `/user-files/…`), никогда не из ответа сервера или инструмента."""
    if not path.startswith("/") or not path.isascii() or "?" in path or "#" in path:
        raise ValueError("contract path")
    mcp.require_destination(session.url)
    return httpx.URL(session.url).copy_with(raw_path=path.encode())


async def relay(session, aid, mime, request, *, name=""):
    """Файл результата MCP `aid` потоком через Studio: диапазоны (`Range`), `nosniff`, предел DOWNLOAD_MAX;
    не картинка, звук или видео — вложением (под именем `name`, если оно есть). Сервер ответил 404 — 404 GONE_FILE."""
    # The transfer path is part of the service contract. Never fetch a URL from a tool result.
    url = endpoint(session, f"/artifacts/{aid}/content")
    headers = httpx.Headers(session.headers(rpc=False))
    headers["Accept-Encoding"] = "identity"
    headers.pop("Range", None)
    value = request.headers.get("range", "")
    if value:
        if len(value) > 64 or not media.RANGE_RE.fullmatch(value):
            return Response(status_code=416)
        headers["Range"] = value
    async with AsyncExitStack() as stack:
        try:
            response = await stack.enter_async_context(upstream.stream(
                SimpleNamespace(id=session.sid), "GET", url, keyless=True, headers=dict(headers), timeout=mcp.TIMEOUT))
        except (httpx.HTTPError, upstream.UpstreamRefused, ValueError):
            raise mcp.refused("Файл MCP недоступен") from None
        outgoing = {key: response.headers[key] for key in ("content-length", "content-range", "accept-ranges")
                    if key in response.headers}
        if response.status_code == 416:
            return Response(status_code=416, headers={k: v for k, v in outgoing.items() if k != "content-length"})
        length = outgoing.get("content-length", "")
        if response.status_code == 404:
            raise mcp.refused(GONE_FILE, "not_found", 404)
        if (response.status_code not in (200, 206) or response.headers.get("content-encoding", "identity") != "identity"
                or (length and (not re.fullmatch(r"[0-9]{1,10}", length) or int(length) > DOWNLOAD_MAX))):
            raise mcp.refused("Файл MCP недоступен или превышает предел загрузки")
        outgoing["X-Content-Type-Options"] = "nosniff"
        outgoing["Content-Security-Policy"] = "sandbox; default-src 'none'"
        if mime not in INLINE_MIME:
            outgoing["Content-Disposition"] = (media.disposition(name) if name
                                               else f'attachment; filename="result{media.EXT.get(mime, ".bin")}"')

        async def chunks():
            size = 0
            try:
                async for chunk in response.aiter_bytes():
                    size += len(chunk)
                    if size > DOWNLOAD_MAX:
                        raise ConnectionError("MCP artifact exceeds the transfer limit")
                    yield chunk
            except httpx.HTTPError:
                raise ConnectionError("MCP artifact transfer was interrupted") from None

        return ArtifactStream(stack.pop_all(), chunks(), media_type=mime, status_code=response.status_code, headers=outgoing)
