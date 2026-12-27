"""Приём кадров, уведомления, подписки и напоминания канала моста."""
import json
import re

from pydantic_core import from_json

from .reference_events import bridge_event, event_place, event_words


def agent_welcome(aid, name, login, hello, apk, version, info):
    mobile = {"android_v1": True, "android_release": apk} if hello.get("android_v1") else {}
    return {"t": "welcome", "agent_id": aid, "name": name, "login": login, **mobile,
            "studio_version": version, "completions": True, "pending_asks": True,
            "open_asks": True, "completion_turn": True,
            **({"studio_info": info} if "studio_install" in hello else {})}


def bridge_frame_json(text, maximum):
    from .reference import frame_within_budget
    if not frame_within_budget(text, maximum):
        raise ValueError("frame")
    try:
        if len(text) >= 65536:
            try:
                frame = from_json(text, cache_strings=False)
            except ValueError:
                frame = json.loads(text)
        else:
            frame = json.loads(text)
    except (ValueError, RecursionError):
        raise ValueError("json") from None
    if not isinstance(frame, dict):
        raise ValueError("json")
    return frame


def bridge_frame_kind(frame, hello):
    kind = frame.get("t")
    if kind in ("ev", "res"):
        return kind
    if kind == "studio_check" and "studio_install" in hello:
        rid = frame.get("id")
        return kind if isinstance(rid, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", rid) else None
    if kind == "studio_status" and "studio_install" in hello and not hello.get("android_v1"):
        if frame.get("state") in ("installing", "ready", "error"):
            hello["studio_install"] = frame["state"]
            hello["studio"] = frame["state"] == "ready"
            return kind
        return None
    if kind == "studio_api" and hello.get("studio") is True or kind == "completions" and hello.get("completions"):
        return kind
    raise ValueError("t")


def bridge_event_done(frame, kinds):
    if not bridge_event(frame, kinds):
        return None
    return frame["e"]["k"] == "done" and frame["e"].get("status") in ("done", "stopped", "error")


def bridge_event_targets(watchers, aid, frame, attention):
    if attention is not None:
        frame = {**frame, "e": {**frame["e"], "attention": attention}}
    return frame, [q for q in watchers.get((aid, frame["chat"]), ()) if q.project in (None, frame["project"])]


def bridge_watchers(watchers, aid):
    return [q for (agent, _), queues in watchers.items() if agent == aid for q in queues]


def bridge_unsubscribe(watchers, session):
    closed = []
    for key, queues in list(watchers.items()):
        for q in list(queues):
            if q.session == session:
                queues.discard(q)
                closed.append(q)
        if not queues:
            del watchers[key]
    return closed


def bridge_close_targets(links, uid, session, computers):
    targets = []
    for link in links.values():
        if link.user_id == uid and (computers or link.hello.get("desktop")):
            targets.append((link, {"t": "close" if computers else "desktop_close", "session": session}))
    return targets


def bridge_push_body(frame, name, android, ask, done):
    words = event_words(frame["e"], ask, done)
    if not words:
        return None
    place = event_place(name, android, frame.get("project_name"))
    return {lang: f"{place}: {text}" for lang, text in words.items()}


def bridge_reminders(cards, links, now, timeout):
    active = []
    for key, card in list(cards.items()):
        link = links.get(key[0])
        if link is None:
            continue
        if "check" in card:
            if now - card["check"] >= timeout:
                del cards[key]
        else:
            active.append((key, card, link))
    return active


def bridge_prune_cards(cards, aid, hello, received, maximum):
    if hello.get("open_asks") is True and received < maximum:
        for key in [key for key, card in cards.items() if key[0] == aid and "check" in card]:
            del cards[key]


def bridge_unread(rows, since):
    return [r for r in rows if since is None or (r["project"] in since and r["finished"] >= since[r["project"]])]
