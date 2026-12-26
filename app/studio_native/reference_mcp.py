"""Правила MCP, подсказки и схемы разделов. Эталон разработки без сборки Rust."""
import html
import json
import math
import re
import unicodedata


_HIDDEN = re.compile("[\x00-\x08\x0b-\x1f‪-‮⁦-⁩​-‏⁠﻿]")
_BLANKS = re.compile(r"\n(?:[ \t]*\n){3,}")
_RULE_TAG = re.compile(r"<(\s*/?\s*)(mcp-rules)", re.IGNORECASE)


def clean_instructions(text, limit, cut):
    text = _HIDDEN.sub("", unicodedata.normalize("NFC", text))
    text = _BLANKS.sub("\n\n\n", text)
    text = _RULE_TAG.sub(r"‹\1\2", text).strip()
    if len(text) > limit:
        text = text[:max(limit - len(cut), 0)].rstrip() + cut
    return text


def mcp_instructions(servers, files, frame, cut, limit, total):
    rules, left = [], total
    for name, instructions in servers:
        if left <= len(cut):
            break
        text = clean_instructions(instructions or "", min(limit, left), cut)
        if not text:
            continue
        left -= len(text)
        rules.append(f'<mcp-rules server="{html.escape(clean_instructions(name, 200, cut))}">\n{text}\n</mcp-rules>')
    parts = ([frame, *rules] if rules else []) + [line for line in files if line]
    return "\n\n".join(parts)


def knowledge_text(rows, excerpts):
    if excerpts:
        return "\n\n".join(f"[кусок {n}]\n{text}" for _, n, text in sorted(rows, key=lambda row: row[1]))
    return "".join(f'<excerpt source="{html.escape(name, quote=True)}" n="{n}">\n{text}\n</excerpt>\n'
                   for name, n, text in rows)


ARG = re.compile(r"[A-Za-z0-9_.-]{1,128}")


def _mcp_number(value):
    return type(value) is int or (type(value) is float and math.isfinite(value))


def _condition(raw):
    if not isinstance(raw, dict) or not isinstance(raw.get("arg"), str) or not ARG.fullmatch(raw["arg"]):
        return None
    if set(raw) == {"arg", "gt"} and _mcp_number(raw["gt"]):
        return {"arg": raw["arg"], "gt": raw["gt"]}
    if set(raw) == {"arg", "nonempty"} and raw["nonempty"] is True:
        return {"arg": raw["arg"], "nonempty": True}
    return None


def mcp_confirmation(raw, message_max, when_max):
    """`true` или `{"message", "when"}` → `{"message": str | None, "when": [...]}`; иначе None. Пустой `when` —
    подтверждение всегда; неверное условие тоже делает подтверждение безусловным (ошибка разметки не снимает его)."""
    if raw is True:
        return {"message": None, "when": []}
    if not isinstance(raw, dict):
        return None
    message = raw.get("message")
    message = message.strip()[:message_max] or None if isinstance(message, str) else None
    when = raw.get("when", [])
    conditions = [_condition(item) for item in when] if isinstance(when, list) and len(when) <= when_max else [None]
    return {"message": message, "when": [] if None in conditions else conditions}


def mcp_effective(tool, rule, public, message_max, when_max):
    hint = mcp_hints(tool, public, message_max, when_max)
    if rule is None:
        return hint
    if rule["open_world"] is not None:
        hint["open_world"] = bool(rule["open_world"])
    if rule["confirm"] == "never":
        hint["confirm"] = None
    elif rule["confirm"] is not None:
        try:
            test = mcp_confirmation(json.loads(rule["confirm"]), message_max, when_max)
        except ValueError:
            test = None
        hint["confirm"] = test or {"message": None, "when": []}
    return hint


def upload_hint(tools):
    upload = next((tool for tool in tools if isinstance(tool, dict) and tool.get("name") == "artifact_upload"), None)
    if upload is not None:
        return mcp_hints(upload, set(), 300, 16)["chat_files"]


def mcp_card(item, editor):
    shared = item["user_id"] is None
    out = {"id": item["id"], "name": item["name"], "url": "" if shared and not editor else item["url"],
           "enabled": bool(item["enabled"])}
    if shared:
        out["shared"] = True
        out["dialog_default"] = bool(item["dialog_default"])
        if editor:
            out["protected"] = bool(item["protected"])
    return out


def mcp_hints(tool, public, message_max, when_max) -> dict:
    """Пометки инструмента: `open_world` (аннотация или известное имя), `confirm` (подтверждение), `chat_files` —
    `max_bytes` из `_meta["studio/chat-files"]` или None, `poll` — опрос (`_meta["studio/poll"]`, только явное
    true): его повтор с теми же аргументами в одном ответе исполняется (`chat.StreamTask._calls`)."""
    annotations = tool.get("annotations")
    meta = tool.get("_meta")
    meta = meta if isinstance(meta, dict) else {}
    files = meta.get("studio/chat-files")
    limit = files.get("max_bytes") if isinstance(files, dict) else None
    name = tool.get("name")
    public_web = isinstance(name, str) and name.lower().replace("-", "_") in public
    return {"open_world": public_web or (isinstance(annotations, dict) and annotations.get("openWorldHint") is True),
            "confirm": mcp_confirmation(meta.get("studio/confirm"), message_max, when_max),
            "chat_files": limit if type(limit) is int and limit > 0 else None,
            "poll": meta.get("studio/poll") is True}


def _exceeds(value, bound):
    if isinstance(value, str):
        try:
            value = float(value)
        except ValueError:
            return False
    return _mcp_number(value) and value > bound


def _filled(value):
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, dict)):
        return bool(value)
    return value is not None and value is not False


def confirm_needed(hint, args) -> bool:
    """Нужно ли подтверждение вызова с аргументами `args`: `hint` — результат `hints`. Без условий — всегда,
    с условиями — если выполнено хотя бы одно."""
    confirm = hint.get("confirm")
    if confirm is None:
        return False
    if not confirm["when"]:
        return True
    if not isinstance(args, dict):
        return True
    return any(_exceeds(args.get(item["arg"]), item["gt"]) if "gt" in item else _filled(args.get(item["arg"]))
               for item in confirm["when"])


def valid_model_id(model, limit):
    return (isinstance(model, str) and 0 < len(model) <= limit
            and model.isprintable() and model == model.strip())


def model_catalog(payload, limit, maximum):
    """Models from the OpenAI-style listing returned by an MCP catalog tool, by valid ID."""
    items = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(items, list):
        return {}
    return {model: item for item in items[:maximum] if isinstance(item, dict)
            and valid_model_id(model := item.get("id"), limit)}


def declared_models(tool, limit, maximum):
    prop = _schema_at(tool, "schema", "properties", "model")
    prop = prop if isinstance(prop, dict) else {}
    models = _schema_at(tool, "models")
    if models is None:
        models = [prop["const"]] if "const" in prop else prop.get("enum", [prop.get("default")])
    return [model for model in models[:maximum] if valid_model_id(model, limit)
            and model not in {"auto", "default"}] if isinstance(models, list) else []


def service_models(data, paths):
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
            is_chat = group.get("gateway_path") in paths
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


def chat_sampling(tool, keys):
    """Per-chat overrides are sent only for numeric fields declared by this llm_ask tool."""
    properties = _schema_at(tool, "schema", "properties")
    return [key for key in keys if key != "reasoning_effort"
            and _schema_at(properties, key, "type") in ("number", "integer")]


def chat_message_limit(tool, default_count):
    """Respect narrower provider schemas, including during automatic history compaction."""
    messages = tool["schema"].get("properties", {}).get("messages", {}) if tool else {}
    maximum = messages.get("maxItems") if isinstance(messages, dict) else None
    return min(maximum, default_count) if type(maximum) is int and maximum > 0 else default_count


def _schema_at(schema, *keys):
    for key in keys:
        schema = schema.get(key) if isinstance(schema, dict) else None
    return schema


def chat_text_layout(tool, default_count):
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
                count = branch.get("maxItems", default_count)
    if (part is not None and (type(part) is not int or part <= 0)) or type(count) is not int or count < 1:
        part, count = None, 0
    return plain, part, count


def fit_chat_text(messages, layout):
    """Preserve text and roles; use multipart only when a user string exceeds its declared field limit."""
    from .reference import chunks, text_parts

    plain, part, count = layout
    if plain is None and part is None:
        return messages
    fitted = []
    for message in messages:
        content = message["content"]
        if message["role"] == "user" and isinstance(content, str) and plain is not None and len(content) > plain:
            stride = part or len(content)
            if count == 0 or len(content) > stride * count:
                return None
            pieces = [{"type": "text", "text": s} for s in chunks(content, stride, 0)]
            message = {**message, "content": pieces}
        elif message["role"] == "user" and isinstance(content, list) and part is not None:
            lengths = [len(p["text"]) if p["type"] == "text" else 0 for p in content]
            needed = text_parts(lengths, part, count)
            if needed is None:
                return None
            if needed > len(content):
                pieces = []
                for p in content:
                    if p["type"] == "text" and len(p["text"]) > part:
                        pieces.extend({**p, "text": s} for s in chunks(p["text"], part, 0))
                    else:
                        pieces.append(p)
                message = {**message, "content": pieces}
        fitted.append(message)
    return fitted


def thinking_field(properties):
    return next((name for name in ("enable_thinking", "thinking")
                 if properties.get(name, {}).get("type") == "boolean" and "const" not in properties[name]
                 and properties[name].get("enum") in (None, [True, False], [False, True])), None)


def chat_controls(tool):
    properties = tool["schema"].get("properties", {}) if tool else {}
    effort = properties.get("reasoning_effort", {})
    levels = [effort["const"]] if "const" in effort else effort.get("enum")
    toggle = thinking_field(properties)
    return {"mcp_ok": properties.get("tools", {}).get("type") == "array",
            "thinking_ok": bool(toggle or (effort.get("type") == "string" and isinstance(levels, list)
                                           and "none" in levels and any(level in levels for level in ("low", "medium", "high")))),
            "effort_levels": [level for level in ("low", "medium", "high")
                              if effort.get("type") == "string"
                              and (levels is None or isinstance(levels, list) and level in levels)]}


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


def _bound_number(value, maximum):
    """Число предела: конечное и не больше maximum по модулю (bool — не число)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return (isinstance(value, int) or math.isfinite(value)) and abs(value) <= maximum


def field_limits(prop, maximum, enum_max, text_max) -> dict | None:
    """Пределы поля схемы по тем же правилам, что `limits(key)` страницы (mcp-sections.js): {min, max, enum} или None —
    поле с бессмысленными пределами (не числа, min > max, больше maximum, enum длиннее enum_max или со значением
    длиннее text_max) не проверяет ни страница, ни сервер: решает сам инструмент."""
    if not isinstance(prop, dict):
        return None
    low, high = prop.get("minimum"), prop.get("maximum")
    if (low is not None and not _bound_number(low, maximum)) or (high is not None and not _bound_number(high, maximum)) or (
            low is not None and high is not None and low > high):
        return None
    choices = prop.get("enum")
    if choices is not None and (not isinstance(choices, list) or not 0 < len(choices) <= enum_max or not all(
            (isinstance(item, str) and len(item) <= text_max) or _bound_number(item, maximum) for item in choices)):
        return None
    return {"min": low, "max": high, "enum": choices}


KEY = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
JOB_ID = re.compile(r"job_[a-f0-9]{32}")
ARTIFACT_ID = re.compile(r"art_[0-9a-f]{32}")


def _contract(experimental, name):
    value = experimental.get(name)
    version = value.get("version") if isinstance(value, dict) else None
    return value if type(version) is int and version == 1 else None


def _size(value):
    return type(value) is int and value > 0


def _text(value, limit):
    return "".join(c for c in value if c.isprintable()).strip()[:limit] if isinstance(value, str) else ""


def mcp_features(capabilities, limits):
    maximum, count, title, accept = limits
    experimental = capabilities.get("experimental") if isinstance(capabilities, dict) else None
    if not isinstance(experimental, dict):
        return None, [], False, False
    files = _contract(experimental, "studio/files")
    files = ({"max_upload": files["max_upload"], "chunk": files["chunk"]}
             if files and _size(files.get("max_upload")) and _size(files.get("chunk")) else None)
    listed = _contract(experimental, "studio/user-files")
    raw = listed.get("files") if listed else None
    user_files, keys = [], set()
    for item in raw if isinstance(raw, list) else []:
        if (not isinstance(item, dict) or not isinstance(item.get("key"), str) or not KEY.fullmatch(item["key"])
                or item["key"] in keys or not _size(item.get("max_bytes"))):
            continue
        keys.add(item["key"])
        user_files.append({"key": item["key"], "title": _text(item.get("title"), title) or item["key"],
                           "accept": _text(item.get("accept"), accept),
                           "max_bytes": min(item["max_bytes"], maximum)})
        if len(user_files) >= count:
            break
    return (files, user_files, _contract(experimental, "studio/status") is not None,
                    _contract(experimental, "studio/jobs") is not None)


def mcp_file_item(spec, reply):
    reply = reply if isinstance(reply, dict) else {}
    size, mtime = reply.get("size"), reply.get("mtime")
    return {**spec, "present": reply.get("present") is True,
            "size": size if type(size) is int and size >= 0 else 0,
            "mtime": mtime if type(mtime) in (int, float) and mtime >= 0 else None}


def mcp_state(body, states, maximum, limit):
    if not isinstance(body, dict) or body.get("state") not in states:
        return None
    queue = body.get("queue")
    status = {"state": body["state"], "queue": queue if type(queue) is int and 0 <= queue <= maximum else 0,
              "message": _text(body.get("message"), limit)}
    if isinstance(queues := body.get("queues"), dict):
        status["queues"] = {name: value if type(value := queues.get(name)) is int and 0 <= value <= maximum else None
                            for name in ("aitools", "models")}
    return status


def mcp_jobs(body, states):
    found = []
    jobs = _schema_at(body, "jobs")
    for item in jobs if isinstance(jobs, list) else ():
        if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not JOB_ID.fullmatch(item["id"]):
            continue
        created = item.get("created_at")
        state = _text(item.get("status"), 32)
        found.append({"id": item["id"], "source": _text(item.get("source"), 24),
                      "status": state if state in states else "unknown",
                      "tool": _text(item.get("tool"), 64),
                      "created": created if type(created) in (int, float) and 0 <= created < 4102444800 else None})
    next_cursor = _schema_at(body, "next_cursor")
    if isinstance(next_cursor, str) and JOB_ID.fullmatch(next_cursor):
        return {"jobs": found, "next_cursor": next_cursor}
    return {"jobs": found}


def clean_text(value, limit=60_000):
    return value[:limit].encode("utf-8", "replace").decode() if isinstance(value, str) else ""


def blocks(result):
    content = result.get("content")
    return (item for item in content if isinstance(item, dict)) if isinstance(content, list) else ()


def mcp_first_text(result, limit=60_000):
    return clean_text("\n".join(item["text"] for item in blocks(result)
                                if item.get("type") == "text" and isinstance(item.get("text"), str)), limit)


def mcp_result_text(data, limit=60_000):
    segments = data.get("segments")
    if isinstance(segments, list):
        lines = []
        for segment in segments:
            if isinstance(segment, dict) and isinstance(segment.get("text"), str):
                speaker = clean_text(segment.get("speaker"), 80)
                lines.append(f"{speaker}: {segment['text']}" if speaker else segment["text"])
        if lines:
            return clean_text("\n".join(lines), limit)
    for key in ("text", "markdown", "translation"):
        if isinstance(data.get(key), str):
            return clean_text(data[key], limit)
    choices = data.get("choices")
    if isinstance(choices, list) and choices and isinstance(choices[0], dict):
        message = choices[0].get("message")
        if isinstance(message, dict):
            return clean_text(message.get("content"), limit)
    return ""


def mcp_artifacts(data):
    return [file for file, _ in artifact_items(data)]


def artifact_items(data):
    """Каждый файл (id, mime, имя) вместе с той записью, которая прошла проверку пути."""
    found = data.get("artifacts") if isinstance(data, dict) else None
    for artifact in found[:128] if isinstance(found, list) else ():
        if not isinstance(artifact, dict):
            continue
        aid, mime = artifact.get("id"), artifact.get("mime_type")
        if (isinstance(aid, str) and ARTIFACT_ID.fullmatch(aid) and isinstance(mime, str)
                and artifact.get("download_path") == f"/artifacts/{aid}/content"):
            yield (aid, mime, clean_text(artifact.get("name"), 120)), artifact


def mcp_chat_reply(data, applied) -> tuple[str, str | None, dict, dict]:
    """Keep the assistant message, including structured calls, from an MCP completion."""
    choices = data.get("choices")
    choice = choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], dict) else {}
    message = choice.get("message")
    message = message if isinstance(message, dict) else {}
    if applied:
        message = dict(message, applied_parameters=applied)
    text = message.get("content")
    ending = choice.get("finish_reason")
    usage = data.get("usage")
    return (text if isinstance(text, str) else mcp_result_text(data), ending if isinstance(ending, str) else None,
            usage if isinstance(usage, dict) else {}, message)
