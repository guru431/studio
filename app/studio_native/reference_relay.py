"""Последовательность частей Studio CLI, ограничения и подготовка запроса."""
import re

ID = re.compile("[0-9a-f]{32}")


def cli_part(frame, pending, discarding, free, limits):
    chars, parts, maximum, per_turn = limits
    rid = frame.get("id")
    if not isinstance(rid, str) or not ID.fullmatch(rid):
        return
    if frame.get("cancel") is True:
        discarding.pop(rid, None)
        return rid, "cancel", None, False
    chunk = frame.get("body")
    turn = frame.get("turn")
    if (not isinstance(chunk, str) or len(chunk) > chars or not chunk.isascii()
            or not isinstance(turn, str) or not ID.fullmatch(turn)):
        raise ValueError
    size = len(chunk)
    complete = frame.get("more") is not True
    if rid in discarding:
        # Мост уже отправил остальные части. Не принимать хвост тела за новый запрос.
        previous, count = discarding.pop(rid)
        if previous != turn or count >= parts:
            raise ValueError
        if not complete:
            discarding[rid] = (turn, count + 1)
        return
    request = pending.get(rid)
    purpose = frame.get("purpose")
    if request and purpose != request.purpose:
        raise ValueError
    if request and (request.complete or request.turn != turn or request.parts >= parts):
        return rid, "invalid", None, False
    if size > free or request is None and (len(pending) >= maximum or
                                           sum(r.turn == turn for r in pending.values()) >= per_turn):
        if not complete:
            if len(discarding) >= maximum:
                return rid, "overflow", None, False
            discarding[rid] = (turn, request.parts + 1 if request else 1)
        return rid, "busy", None, False
    first = None
    if request is None:
        path, beta = frame.get("path"), frame.get("beta", "")
        if not isinstance(path, str) or len(path) > 64 or not isinstance(beta, str) or len(beta) > 2048:
            raise ValueError
        first = {"path": path, "turn": turn, "beta": beta, "purpose": purpose}
    return rid, "accept", first, complete


def cli_route(first, paths):
    path, turn, beta = first.get("path"), first.get("turn"), first.get("beta", "")
    if (path not in paths or not isinstance(turn, str) or not ID.fullmatch(turn)
            or not isinstance(beta, str) or not re.fullmatch(r"[a-zA-Z0-9.,_ -]{0,2048}", beta)):
        raise ValueError
    purpose = first.get("purpose")
    return path, turn, beta, purpose


def cli_request(body, path, beta, purpose, initial, config):
    if purpose:
        if (config.model != initial.model or config.api_url != initial.api_url
                or body.get("model") != config.model):
            raise PermissionError
        body["model"] = config.model
    # Пользовательский выбор модели не даёт прав на другие модели этого ключа.
    if not body.get("model") or body["model"] != config.model and body["model"] not in config.aliases.values():
        body["model"] = config.model
    if path == "/v1/messages" and type(body.get("max_tokens")) is int:
        body["max_tokens"] = min(config.output, body["max_tokens"])
    headers = {"anthropic-version": "2023-06-01", "Content-Type": "application/json"}
    if beta:
        headers["anthropic-beta"] = beta
    return headers
