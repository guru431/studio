"""Схемы и параметры инструментов разделов MCP."""
import json

from .reference_mcp import declared_models, field_limits


def clean_text(value, limit=60_000):
    return value[:limit].encode("utf-8", "replace").decode() if isinstance(value, str) else ""


def section_spec(schema, file_fields, has_upload, upscale, edit, transcribe):
    properties, required = schema.get("properties", {}), schema.get("required", [])
    if (not isinstance(properties, dict) or len(properties) > 128
            or any(not isinstance(value, dict) for value in properties.values()) or not isinstance(required, list)
            or any(not isinstance(key, str) or key not in properties for key in required)):
        return None
    if edit and properties.get("mask_artifact_id", {}).get("type") == "string":
        file_fields = {**file_fields, "mask_artifact_id": "mask"}
    if not has_upload and file_fields.keys() & set(required):
        return None
    if upscale and (not has_upload or "artifact_id" not in properties):
        return None
    try:
        encoded = json.dumps(schema, ensure_ascii=False, allow_nan=False).encode("utf-8", "replace")
        schema = json.loads(encoded)
    except (ValueError, RecursionError):
        return None
    if transcribe and schema.get("properties", {}).get("diarization", {}).get("type") == "boolean":
        schema["properties"]["diarization"]["default"] = True
    return schema, {key: kind for key, kind in file_fields.items() if has_upload and key in properties}


def restrict_tools(tools, chosen, limit, maximum):
    if chosen is None:
        return tools
    result = []
    for tool in tools:
        prop = tool["schema"].get("properties", {}).get("model")
        known = declared_models(tool, limit, maximum)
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


def select_model(tool, args):
    if tool.get("model_filtered"):
        prop = tool["schema"]["properties"]["model"]
        args.setdefault("model", prop["default"])
        if args["model"] not in prop["enum"]:
            raise ValueError("Эта модель MCP недоступна в разделе. Выберите другую модель.")


def asr_options(tool, values):
    model = tool["schema"].get("properties", {}).get("model", {})
    options = model.get("x-studio-asr")
    if not isinstance(options, dict):
        return {}
    chosen = values.get("model", model.get("default"))
    if values.get("engine") == "dictation" or chosen in ("dictation", "gigaam-v3"):
        chosen = "gigaam"
    found = options.get(chosen) if isinstance(chosen, str) else None
    return found if isinstance(found, dict) else {}


def media_arguments(section, tool, values, supplied, limits):
    properties = tool["schema"].get("properties", {})
    args = {key: value for key, value in values.items() if key in properties and key not in supplied}
    select_model(tool, args)
    if section == "transcribe" and properties.get("diarization", {}).get("type") == "boolean":
        options = asr_options(tool, args)
        if options.get("diarization") is False and (args.get("engine") == "dictation" or args.get("model") in ("dictation", "gigaam-v3")):
            args["model"] = "gigaam"
        args.setdefault("diarization", options.get("diarization", args.get("engine") != "dictation" or "num_speakers" in args))
    for key in tool["schema"].get("required", []):
        if key not in supplied and key not in args:
            prop = properties[key]
            if "const" in prop or "default" in prop:
                args[key] = prop.get("const", prop.get("default"))
            else:
                raise ValueError(f"Для MCP заполните поле «{clean_text(key, 80)}»")
    check_bounds(tool, args, limits)
    return args


def check_bounds(tool: dict, args: dict, limits) -> None:
    """Refuse values outside the limits the tool schema declares (`minimum`/`maximum`, `enum`) — the same limits the
    page form enforces (`field_limits`); a field with nonsense limits is left to the tool. Also the field types the page
    renders as extra fields (mcp-sections.js `extraFields`): `boolean` — only true/false, `integer` — a whole number,
    `string` with `maxLength` — a string that fits."""
    maximum, enum_max, text_max = limits
    properties = tool["schema"].get("properties", {})
    for key, value in args.items():
        prop = properties.get(key)
        kind = prop.get("type") if isinstance(prop, dict) else None
        number = isinstance(value, (int, float)) and not isinstance(value, bool)
        name = clean_text(key, 80)
        if kind == "boolean" and not isinstance(value, bool):
            raise ValueError(f"Значение «{name}» — да или нет")
        if kind == "integer" and (isinstance(value, bool) or isinstance(value, float) and not value.is_integer()):
            raise ValueError(f"Значение «{name}» — целое число")
        longest = prop.get("maxLength") if kind == "string" else None
        if (isinstance(longest, int) and not isinstance(longest, bool) and 0 < longest <= maximum
                and (not isinstance(value, str) or len(value) > longest)):
            raise ValueError(f"Значение «{name}» — строка до {longest} знаков")
        limits = field_limits(prop, maximum, enum_max, text_max)
        if limits is None:
            continue
        low, high = limits["min"], limits["max"]
        if (low is not None or high is not None) and (
                not number or (low is not None and value < low) or (high is not None and value > high)):
            lo, hi = (int(bound) if isinstance(bound, float) and bound.is_integer() else bound for bound in (low, high))
            words = (f"Значение «{name}» — от {lo} до {hi}" if lo is not None and hi is not None
                     else f"Значение «{name}» — не меньше {lo}" if hi is None else f"Значение «{name}» — не больше {hi}")
            raise ValueError(words)
        choices = limits["enum"]
        if choices is not None and (isinstance(value, bool) or value not in choices):
            raise ValueError(f"Значение «{clean_text(key, 80)}» — не из списка инструмента")


def history_view(row, details):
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
