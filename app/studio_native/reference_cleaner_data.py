"""Эталон обработки ответов Cleaner. Сеть и проверки доступа остаются в клиенте."""
import json


def cleaner_text_messages(messages):
    return all(isinstance(m.get("content"), str) for m in messages)


def cleaner_payload(model, messages, rules, local):
    return {"messages": messages} if local else {"model": model, "messages": messages, "rules": list(rules)}


def cleaner_preview_fields(shown, local):
    if not isinstance(shown.get("messages"), list):
        raise ValueError("Cleaner вернул неверный предпросмотр")
    if local:
        destination = shown.get("destination")
        if (not isinstance(destination, dict) or not isinstance(destination.get("model"), str)
                or not isinstance(destination.get("url"), str)):
            raise ValueError("Cleaner не показал назначение локального запроса")
    return {k: shown.get(k) for k in ("messages", "counts", "deliverable", "blocked", "leaks", "replacements",
                                      "destination", "route")}


def cleaner_event(kind, line, maximum):
    if len(line) > maximum:
        raise ValueError("Ответ Cleaner слишком длинный")
    if line.startswith("event: "):
        return line[7:], None
    if line.startswith("data: "):
        try:
            data = json.loads(line[6:])
        except ValueError:
            raise ValueError("Cleaner оборвал ответ") from None
        if not isinstance(data, dict):
            raise ValueError("Cleaner вернул неверный ответ")
        return kind, data
    return kind, None


def cleaner_translation(kind, data):
    text = data.get("text")
    error = None
    if kind == "done" and data.get("status") != "done":
        error = data.get("error") or "Перевод оборвался"
    return text if isinstance(text, str) else None, error


def cleaner_manual_status(address, allowed, legacy):
    if address:
        return {"configured": allowed, "base_url": address, "automatic": True, "legacy_base_url": legacy or ""}
    return {"configured": legacy is not None, "base_url": legacy or ""}


def cleaner_manual_chats(access, items, origin):
    out = {"items": items, "configured": access["configured"], "automatic": access.get("automatic", False)}
    if origin is not None:
        out["workspace_origin"] = origin
    return out


def cleaner_manual_view(result, address, chat_id):
    return result | {"url": f"{address}/chats/{chat_id}"}
