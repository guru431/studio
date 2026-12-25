"""Разбор кадров и проба модели Studio CLI."""
import base64
import json


def cli_payload(chunks, purpose, maximum, values):
    raw = b"".join(base64.b64decode(chunk, validate=True) for chunk in chunks)
    if len(raw) > maximum or raw.count(b",") + raw.count(b"[") + raw.count(b"{") > values:
        raise ValueError
    body = json.loads(raw)
    if not isinstance(body, dict) or not isinstance(body.get("messages"), list):
        raise ValueError
    if purpose == "agent":
        # На телефоне изображения разрешены только по отдельному маршруту зрения.
        pending = [body]
        while pending:
            part = pending.pop()
            if isinstance(part, dict):
                if part.get("type") in ("image", "document"):
                    raise PermissionError
                pending.extend(part.values())
            elif isinstance(part, list):
                pending.extend(part)
    return body


def cli_probe(kind, model, image):
    payload = {"model": model, "messages": [{"role": "user", "content": "OK"}], "max_tokens": 1}
    if kind == "tools":
        payload.update(max_tokens=64, tools=[{"name": "check", "description": "Check availability",
            "input_schema": {"type": "object", "properties": {}, "additionalProperties": False}}],
            tool_choice={"type": "tool", "name": "check"})
    if kind == "vision":
        payload["max_tokens"] = 16
        payload["messages"][0]["content"] = [
            {"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                        "data": image}},
            {"type": "text", "text": "Name the color in one English word."}]
    return payload


def cli_warning(content, kind):
    parts = [part for part in content if isinstance(part, dict)]
    if kind == "tools" and not any(p.get("type") == "tool_use" and p.get("name") == "check"
                                   and p.get("input") == {} and p.get("id") for p in parts):
        return "tools"
    text = "".join(p["text"] for p in parts if isinstance(p.get("text"), str)).strip()
    if (kind == "vision" and text.lower().rstrip(".") != "blue") or (kind == "text" and not text):
        return "model"
    return None
