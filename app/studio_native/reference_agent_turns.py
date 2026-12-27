"""Сборка хода, квитанции, список чатов и привязка синхронизации к принятому ходу."""
import hashlib
import json
import re

from .reference_computers import agent_hits


def agent_actions(saved, defaults, legacy):
    if saved is None:
        return defaults
    try:
        actions = json.loads(saved)
    except (ValueError, RecursionError):
        return defaults
    if not isinstance(actions, list) or not all(isinstance(a, dict) and isinstance(a.get("title"), str)
                                               and isinstance(a.get("text"), str) for a in actions):
        return defaults
    return [action for action in actions if action != legacy]


def agent_search_page(agent, data, status, engines):
    out = {"aid": agent["id"], "name": agent["name"], "items": [], "complete": False}
    if data is None:
        code = status.get("code") if isinstance(status, dict) else None
        return {**out, "state": status if status in ("offline", "unsupported")
                else code if code in ("closed", "offline", "timeout", "busy") else "error"}
    return {**out, "state": "ok", "items": agent_hits(data, False, engines), "complete": data.get("complete") is True}


def chat_quota(recent, now, maximum):
    while recent and now - recent[0] >= 60:
        recent.popleft()
    return len(recent) < maximum


def studio_session(listed, chat):
    return any(isinstance(i, dict) and i.get("chat") == chat and i.get("tag") == "studio"
               for i in (listed if isinstance(listed, list) else []))


def recovered_ids(items):
    return all(re.fullmatch(r"[0-9a-f]{16}", item) for item in items)


def agent_turn_request(op, body, settings, hello, key, images, attachments):
    android = bool(hello and hello.get("android_v1"))
    if android and not key:
        raise ValueError("Для телефона нужен идентификатор отправки")
    args = {"text": body.text}
    if op == "steer":
        if key and hello and hello.get("steer_receipts"):
            args["receipt"] = hashlib.sha256(json.dumps(key).encode()).hexdigest()
        if body.mode == "queue":
            args["mode"] = "queue"
    else:
        args.update(model=body.model, effort=body.effort, **settings)
        if android:
            args["turn_receipt"] = hashlib.sha256(json.dumps(key).encode()).hexdigest()
        if body.replace_message_id:
            args["replace_message_id"] = body.replace_message_id
        if body.access is not None:
            args["access"] = body.access
    if attachments:
        args["attachments"] = attachments
    if images:
        args["images"] = images
    return args


def reserve_turn(records, key, mine, maximum):
    previous = records.pop(key, None)
    records[key] = mine
    while len(records) > maximum:
        del records[next(iter(records))]
    return previous


def restore_turn(records, key, mine, previous):
    if records.get(key) is mine:
        del records[key]
        if previous is not None:
            records[key] = previous


def sync_intent(records, kind, aid, frame, recovered):
    key = (aid, frame["project"], frame["chat"])
    intent = records.get(key)
    if not isinstance(intent, kind) or intent.project != frame["project"]:
        return None
    turn = frame.get("turn")
    if recovered and (not turn or intent.turn != turn):
        return None
    if not recovered and turn and intent.turn and intent.turn != turn:
        return None
    del records[key]
    return intent.request if frame["e"].get("status") == "done" else None
