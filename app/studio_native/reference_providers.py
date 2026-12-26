"""Подключения и профили после проверки прав и выбора доступных полей."""
import json


def connection_view(conn, base_url, order, accepts, dropped, hint):
    return {"id": conn.id, "name": conn.name, "kind": conn.kind, "base_url": base_url,
            "sections": [s for s in order if s in conn.sections], "accepts": accepts,
            "proxied": conn.proxied, "dropped": dropped, "token_hint": hint, "cleaner": conn.cleaner,
            "s06": conn.s06, "via_cleaner": conn.via_cleaner, "routed": conn.routed}


def connection_sections(wanted, supported, order):
    if not set(wanted) <= supported:
        raise ValueError("разделы — " + ", ".join(s for s in order if s in supported))
    return [s for s in order if s in wanted]


def moved_options(options):
    return {section: {model: {key: value for key, value in item.items() if key not in {"local", "transcript"}}
                      for model, item in catalog.items()}
            for section, catalog in options.items()}


def gateway_parameters(rows, model, catalogue):
    for row in rows if isinstance(rows, list) else ():
        if not isinstance(row, dict) or row.get("model_group") != model:
            continue
        metadata = row.get("custom_metadata")
        value = metadata.get("generation_parameters") if isinstance(metadata, dict) else None
        if isinstance(value, str) and len(value) <= 4096:
            try:
                return catalogue(json.loads(value))
            except (ValueError, RecursionError):
                return {}
    return {}


def profile_models(value, maximum, limit):
    if len(value) > maximum:
        raise ValueError(f"не больше {maximum} моделей")
    for name in value:
        if not 1 <= len(name) <= limit:
            raise ValueError(f"имя модели — от 1 до {limit} знаков")
        if "\x00" in name or any(0xD800 <= ord(ch) <= 0xDFFF for ch in name):
            raise ValueError("недопустимые знаки")
    return value


def profile_view(row, provider):
    return {"system_text": row["system_text"] if row else "",
            "params": json.loads(row["params"]) if row else {},
            "suggestions": json.loads(row["suggestions"]) if row else [],
            "model_params": json.loads(row["model_params"]) if row else {},
            "provider": provider}


def profile_values(data):
    text = data["system_text"].strip()
    params, suggestions = data["params"], data["suggestions"]
    per_model = {name: kept for name, kept in data["model_params"].items() if kept}
    if text or params or suggestions or per_model:
        return (text, json.dumps(params), json.dumps(suggestions, ensure_ascii=False),
                json.dumps(per_model, ensure_ascii=False))


def saved_params(row, model):
    if row is None:
        return {}
    own = json.loads(row["model_params"]).get(model, {}) if model is not None else {}
    return {**json.loads(row["params"]), **own}


def effort_params(provider, level):
    if provider == "openai":
        return {"reasoning_effort": level}
    return {"reasoning": {"effort": level}}
