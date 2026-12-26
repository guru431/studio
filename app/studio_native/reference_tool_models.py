"""Параметры моделей, пресеты и профили Studio CLI."""
import json
import re

import httpx


def model_text(value):
    if any(ord(char) < 32 or 0xD800 <= ord(char) <= 0xDFFF for char in value):
        raise ValueError("недопустимые знаки")
    return value


def model_voices(value):
    if any(not 0 < len(key) <= 100 or not 0 < len(label) <= 100 for key, label in value.items()):
        raise ValueError("ID и подпись голоса — от 1 до 100 знаков")
    for key, label in value.items():
        model_text(key)
        model_text(label)
    return value


def model_api_id(options, model):
    return options.get(model, {}).get("api_id") or model


def model_operation(options, format):
    return next((model for model, option in options.items() if option.get("format") == format), None)


def provider_profile(s06, kind, base_url, profiles):
    if s06:
        return "s06"
    if kind == "srvllm":
        return "srvllm"
    return profiles.get(httpx.URL(base_url).host, "compatible")


def preset_items(rows):
    return [{"id": row["id"], "name": row["name"], "params": json.loads(row["params"]),
             "created": row["created"]} for row in rows]


MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:\[\]/@+-]{0,299}")


def cli_config_error(data, models, efforts):
    if (data["effort"] not in efforts or not MODEL.fullmatch(data["model"])
            or data["vision_model"] is not None and not MODEL.fullmatch(data["vision_model"])
            or set(data["aliases"]) - (models.keys() - {"model"})
            or any(v and not MODEL.fullmatch(v) for v in data["aliases"].values())):
        return "Проверьте модель и усилие Studio CLI"
    if data["compact"] >= data["context"] or data["output"] > data["context"]:
        return "Порог сжатия должен быть меньше контекста, а ответ должен помещаться в контекст"
    return None


def cli_profile(data, models):
    env = {key: data["aliases"].get(k) or data["model"] for k, key in models.items()}
    env.update(CLAUDE_CODE_MAX_CONTEXT_TOKENS=str(data["context"]),
               CLAUDE_CODE_MAX_OUTPUT_TOKENS=str(data["output"]),
               CLAUDE_CODE_AUTO_COMPACT_WINDOW=str(data["compact"]), CLAUDE_CODE_EFFORT_LEVEL=data["effort"],
               CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=str(int(data["disable_traffic"])),
               DISABLE_TELEMETRY=str(data["disable_telemetry"]).lower(),
               DISABLE_COST_WARNINGS=str(data["disable_cost_warnings"]).lower(), API_TIMEOUT_MS=str(data["timeout_ms"]))
    return {"env": env}


def cli_android_profile(data, effort, vision):
    profile = {k: data[k] for k in ("model", "context", "output", "compact", "timeout_ms")}
    profile.update(effort=effort or data["effort"], vision_model=data["model"] if vision == "main" else vision)
    return profile


def cli_catalog(model, effort, context, efforts):
    return {"models": [{"id": model, "label": model}], "efforts": list(efforts),
            "defaults": {"model": model, "effort": effort}, "context": context}


def cli_probe_content(status, body):
    if status in (401, 403):
        return "auth"
    if (status != 200 or not isinstance(body, dict) or body.get("type") != "message"
            or not isinstance(body.get("content"), list)):
        return "model"
    return body["content"]
