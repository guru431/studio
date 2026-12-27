"""Настройки просьбы мосту, выбор движка и доступные поля ответа."""
import json
import re

from .reference_event_feed import without_overlay


def bridge_arguments(args):
    try:
        json.dumps(args, ensure_ascii=False).encode()
    except UnicodeEncodeError:
        return False
    return True


def bridge_window(window):
    return window if window is not None and re.fullmatch(r"[0-9a-f]{32}", window) else None


def bridge_options(args, hello, op, passive, uid, timeout, default):
    if hello.get("pin_timeout"):
        args["idle_sec"] = timeout
    elif timeout != default:
        raise ValueError("обновите мост на компьютере до 0.9.0 для настройки таймера PIN")
    if passive and hello.get("passive_requests"):
        args["passive"] = True
    if op in ("steer", "watch", "unsent_ack") and hello.get("unsent_recovery"):
        args["actor"] = uid
    return op in ("chats", "activity", "chat_search", "chat_search_all"), op in ("state", "subagents")


def bridge_visible(data, op, hide_studio, allowed):
    if hide_studio and isinstance(data.get("items"), list):
        data = {**data, "items": [i for i in data["items"] if isinstance(i, dict) and i.get("engine") != "studio"]}
    if allowed is not None:
        if op in ("projects", "activity"):
            key = "pid" if op == "projects" else "project"
            data = {**data, "items": [i for i in data.get("items", []) if isinstance(i, dict) and i.get(key) in allowed]}
        elif op == "state":
            return without_overlay(data)
    return data


def bridge_engine(selected, project, row, existing, android):
    if row is not None:
        if project not in (None, row["project"]):
            raise ValueError(404, "not_found", "чат не найден")
        if selected is not None and selected != row["engine"]:
            raise ValueError(409, "engine", "чат принадлежит другому помощнику")
        selected = row["engine"]
    if android and (selected != "studio" or existing and row is None):
        raise ValueError(409, "unsupported", "На телефоне нужен чат Studio CLI")
    return selected or "claude"


def engine_error(hello, engine):
    if engine == "studio" and (hello is None or hello.get("studio") is not True):
        return "Для Studio CLI нужен подключённый мост версии 0.65.0 или новее"
    if hello is not None and engine not in hello:
        name = {"codex": "Codex", "opencode": "OpenCode", "deepseek": "DeepSeek Harness",
                "antigravity": "Antigravity", "pi": "Pi Coding Agent"}[engine]
        return f"обновите мост и установите {name} на компьютере"


def usage_options(hello, engine, model, links, models):
    if engine not in links:
        raise ValueError(422, "engine", "неверный помощник")
    if model is not None and (engine not in models or not models[engine][0].fullmatch(model)):
        raise ValueError(422, "model", "неверная модель")
    if hello is not None and not hello.get("subscription_usage"):
        raise ValueError(409, "unsupported", "обновите мост для просмотра лимитов")
    if engine == "antigravity" and hello is not None and not hello.get("antigravity_usage"):
        raise ValueError(409, "unsupported", "обновите мост для просмотра лимитов Antigravity")
    return {"model": model} if model and hello is not None and hello.get(models[engine][1]) else {}


def software_options(tool, installation, programs, pattern):
    if tool not in (*programs, "all"):
        raise ValueError("неизвестная программа")
    if installation is not None and (tool == "all" or not pattern.fullmatch(installation)):
        raise ValueError("неизвестная установка")
    required = ("software_installations" if installation is not None or tool in ("vscode", "vscode-insiders") else
                "software_update_all" if tool == "all" else None)
    return required, ({"installation": installation} if installation is not None else {})
