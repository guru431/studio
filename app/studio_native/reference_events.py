"""Проверки событий канала и состояние подтверждений."""
import re
import unicodedata

PID = re.compile(r"[0-9a-f]{16}")
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
REQUEST_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")


def chat_id(chat):
    return isinstance(chat, str) and UUID.fullmatch(chat) is not None


def project_path(path, limit):
    return (isinstance(path, str) and len(path) <= limit and "\\" not in path
            and not any(unicodedata.category(c) in ("Cc", "Cs") for c in path)
            and (path == "" or all(p not in ("", ".", "..") for p in path.split("/"))))


def bridge_event(frame, kinds):
    project, chat, e = frame.get("project"), frame.get("chat"), frame.get("e")
    return (isinstance(project, str) and PID.fullmatch(project) is not None and chat_id(chat)
            and isinstance(e, dict) and isinstance(e.get("k"), str) and e["k"] in kinds)


def completion_batch(items, limit, done, ask):
    return isinstance(items, list) and len(items) <= limit and all(
        isinstance(i, dict) and isinstance(i.get("status"), str) and (i["status"] in done or i["status"] in ask)
        and type(i.get("ago")) is int and i["ago"] >= 0
        and bridge_event({"project": i.get("project"), "chat": i.get("chat"), "e": {"k": "done"}}, {"done"})
        and ("request_id" not in i or isinstance(i["request_id"], str) and REQUEST_ID.fullmatch(i["request_id"]))
        and ("turn" not in i or isinstance(i["turn"], str) and REQUEST_ID.fullmatch(i["turn"]))
        and type(i.get("known", False)) is bool and (not i.get("known") or i["status"] in ask)
        for i in items)


def event_place(name, android, project_name):
    if android:
        return "Android"
    valid = (isinstance(project_name, str) and 0 < len(project_name) <= 255
             and project_name not in (".", "..") and not any(c in '/\\' or ord(c) < 32
             or 0xD800 <= ord(c) <= 0xDFFF or ord(c) == 127 for c in project_name))
    return f"{name} · {project_name}" if valid else name


def event_card(cards, aid, frame, body, now, ask, limit):
    key, e = (aid, frame["project"], frame["chat"]), frame["e"]
    if e["k"] == "ask" and isinstance(e.get("kind"), str) and e["kind"] in ask:
        cards.pop(key, None)
        cards[key] = {"project": frame["project"], "request_id": e.get("request_id"), "body": body,
                      "at": now, "seen": 0.0, "sent": {}}
        while len(cards) > limit:
            del cards[next(iter(cards))]
    elif key in cards and (e["k"] == "done" or e["k"] == "snapshot" and e.get("asks") == [] or e["k"] == "asked" and (
            cards[key]["request_id"] in (None, e.get("request_id")))):
        del cards[key]


def check_cards(cards, aid, checks, now):
    for (agent_id, _, _chat), card in cards.items():
        if agent_id == aid:
            if checks:
                card["check"] = now
            else:
                card.pop("check", None)


def event_words(e, ask, done):
    words, value = {"ask": (ask, e.get("kind")), "done": (done, e.get("status"))}.get(e["k"], ({}, None))
    text = words.get(value) if isinstance(value, str) else None
    if e["k"] == "queue" and e.get("paused") is True and e.get("waiting") is True:
        text = {"ru": "очередь ждёт вас", "en": "the queue is waiting for you"}
    return text
