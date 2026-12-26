"""Эталон отбора моделей MCP и сборки параметров llm_ask."""
import math

from .reference_arguments import clean_text
from .reference_generation import sampling_catalog
from .reference_mcp import chat_controls, field_limits, model_catalog, thinking_field
from .reference_models import context_size


def section_card(tool, schema, files, jobs, seconds, cap):
    if cap is not None:
        seconds = min(seconds, cap) if seconds else cap
    return {"name": tool["name"], "title": clean_text(tool.get("title"), 160),
            "description": clean_text(tool.get("description"), 2000),
            "files": files, "schema": schema, "jobs": jobs,
            "limits": {"max_seconds": seconds} if seconds else None}


def _model_property(tool):
    properties = tool["schema"].get("properties")
    model = properties.get("model") if isinstance(properties, dict) else None
    return model if isinstance(model, dict) else {}


def section_candidates(section, tools):
    candidates = [tool for tool in tools
                  if (section != "photo" or tool["name"] in {"image_generate", "image_edit", "generate_image", "edit_image"})
                  and ((prop := _model_property(tool)).get("type") == "string" or (section == "ocr" and not prop))
                  and not prop.keys() & {"enum", "const", "default"}]
    describers = [tool for tool in tools if tool["name"] in {"image_describe", "describe_image"}
                  and not _model_property(tool)]
    return candidates, describers


def section_declarations(section, candidates, describers, data, limit, maximum):
    if not isinstance(data, dict):
        return
    services = data.get("services")
    if section != "photo":
        name = {"transcribe": "asr", "speech": "tts", "translate": "llm"}.get(section, section)
        service = services.get(name) if isinstance(services, dict) else None
        if isinstance(service, dict):
            ids = service.get("models")
            ids = ids[:maximum] if isinstance(ids, list) else [service.get("model")]
            choices = list(model_catalog({"data": [{"id": model} for model in ids]}, limit, maximum))
            if choices:
                for tool in candidates:
                    tool["models"] = choices
        return
    vision = services.get("vision") if isinstance(services, dict) else None
    if isinstance(vision, dict):
        fixed = list(model_catalog({"data": [{"id": vision.get("model")}]}, limit, maximum))
        if fixed:
            for tool in describers:
                tool["models"] = fixed
    declarations = data.get("declarations")
    images_catalog = declarations.get("images") if isinstance(declarations, dict) else None
    video = services.get("video") if isinstance(services, dict) else None
    video_models = video.get("model_limits") if isinstance(video, dict) else None
    choices = [name for name in model_catalog(images_catalog, limit, maximum)
               if not isinstance(video_models, dict) or name not in video_models]
    if choices:
        for tool in candidates:
            tool["models"] = choices


def mcp_model_modes(entries, tool):
    modes = {}
    for name, item in entries.items():
        info = item.get("model_info")
        mode = item.get("mode") or (info.get("mode") if isinstance(info, dict) else None)
        modes[name] = mode.strip().lower() if isinstance(mode, str) and mode.strip() else None
    schema = _model_property(tool)
    choices = [schema["const"]] if isinstance(schema.get("const"), str) else schema.get("enum")
    return modes, choices if isinstance(choices, list) else None


def mcp_model_choices(models, tool, allowed, chosen, managing, has_services, services):
    if allowed is not None:
        choices = [name for name, mode in models.items() if name in allowed and mode in (None, "chat")]
    else:
        schema = _model_property(tool)
        chat_names, other_names, split_catalog = services
        default = schema.get("default")
        selectable = set(models if managing else chosen or ()) if not has_services and schema.get("type") == "string" else set()
        choices = [name for name, mode in models.items() if mode == "chat" or (mode is None and (
            name in chat_names or (name not in other_names and (split_catalog or name == default or name in selectable))))]
    if not managing and chosen is not None:
        choices = [name for name in choices if name in chosen]
    return choices


def mcp_model_parameters(entries, tool, choices, sampling, fields):
    props = tool["schema"].get("properties", {})
    defaults = sampling_catalog({key: {"supported": True, "default": props[key].get("default")}
                                 for key in [*sampling, "reasoning_effort"] if key in props})
    tool = dict(tool, model_parameters={
        name: defaults | sampling_catalog(entries[name].get("parameters")) for name in choices})
    return tool, {name: context_size(entries[name], fields) for name in choices}


def mcp_image_budget(messages, maximum, total):
    images = [len(part["image_url"]["url"]) for message in messages if isinstance(message["content"], list)
              for part in message["content"] if part["type"] == "image_url"]
    return max(images, default=0) <= maximum and sum(images) <= total


def mcp_chat_options(tool, model, options, sampling, continuing, output, bounds):
    advertised = tool.get("model_parameters", {}).get(model, {})
    overrides = {key: options[key] for key in sampling if key in options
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
        toggle = thinking_field(properties)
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
    limits = field_limits(max_tokens, *bounds)
    if limits and max_tokens.get("type") == "integer" and limits["max"] is not None and limits["enum"] is None:
        budget = min(math.floor(limits["max"]), output, options.get("max_tokens", output))
        if budget >= max(limits["min"] or 1, 1):
            overrides["max_tokens"] = budget
    effort = properties.get("reasoning_effort")
    if continuing and "thinking" not in options and isinstance(effort, dict) and effort.get("type") == "string":
        choices = effort.get("enum")
        if isinstance(choices, list) and "none" in choices:
            overrides["reasoning_effort"] = "none"
    return overrides
