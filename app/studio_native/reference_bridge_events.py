"""Канал компьютера, события хода, повторная передача и напоминания."""
from .reference_agent_exchange import phone_scope
from .reference_bridge_inbox import reminder_targets
from .reference_bridge_lifecycle import (
    bridge_close_targets, bridge_event_done, bridge_event_targets, bridge_prune_cards, bridge_reminders,
    bridge_unsubscribe, bridge_watchers,
)
from .reference_bridge_requests import recovered_event
from .reference_events import completion_batch


def bridge_hello_record(db, link, now):
    hello = link.hello
    previous = db.execute("SELECT platform FROM agents WHERE id=? AND key_hash=?",
                          (link.agent_id, link.key_hash)).fetchone()
    if previous and previous[0] and (previous[0] == "android") != bool(hello.get("android_v1")):
        return "protocol", None
    row = db.execute(
        "UPDATE agents SET has_pin = ?, cc_version = ?, projects_root = ?, last_seen = ?, platform = COALESCE(?, platform)"
        " WHERE id = ? AND key_hash = ? AND user_id IN (SELECT id FROM users WHERE disabled = 0)"
        " RETURNING name, (SELECT login FROM users WHERE users.id = agents.user_id) AS login",
        (int(hello["has_pin"]), hello["cc_version"], hello["projects_root"], now(),
         hello.get("platform"), link.agent_id, link.key_hash)).fetchone()
    if row is not None:
        return "online", row
    owner = db.execute("SELECT a.id, u.disabled FROM agents a JOIN users u ON u.id = a.user_id"
                       " WHERE a.key_hash = ?", (link.key_hash,)).fetchone()
    if owner is not None and not owner["disabled"]:
        return "moved", owner
    return ("disabled" if owner else "revoked"), None


def bridge_announce(watchers, aid, kind):
    for q in bridge_watchers(watchers, aid):
        q.put_nowait((kind, None))


def bridge_remove_link(db, links, link, watchers, now):
    aid = link.agent_id
    if links.get(aid) is not link:
        return False
    del links[aid]
    bridge_announce(watchers, aid, "offline")
    db.execute("UPDATE agents SET last_seen = ? WHERE id = ?", (now(), aid))
    return True


def bridge_forget_session(links, watchers, hooks, uid, session, computers):
    for hook in hooks:
        hook(uid, session)
    for q in bridge_unsubscribe(watchers, session):
        q.put_nowait(("closed", None))
    return bridge_close_targets(links, uid, session, computers)


def bridge_live_event(link, frame, kinds, watchers, callbacks):
    phone, completed, put, push, after = callbacks
    done = bridge_event_done(frame, kinds)
    if done is None:
        return False
    if link.hello.get("android_v1") and not phone(link, frame, done):
        return True
    attention = completed(link.agent_id, frame["project"], frame["chat"]) if done else None
    frame, targets = bridge_event_targets(watchers, link.agent_id, frame, attention)
    for q in targets:
        put(link.agent_id, frame["chat"], q, frame["e"])
    push(link, frame)
    if done:
        after(link, frame)
    return True


def bridge_phone_turn(db, aid, item):
    found = phone_scope(aid, item)
    if found is None:
        return None
    turn, scope = found
    active = db.execute("SELECT turn FROM studio_cli_turns WHERE agent_id=? AND project=? AND chat=?"
                        " ORDER BY rowid DESC LIMIT 1", scope).fetchone()
    return turn, scope[1:], active is not None and active[0] == turn


def bridge_recover_batch(link, items, cards, words, callbacks, now, limits):
    maximum, age = limits
    phone, completed, push, after = callbacks
    if not completion_batch(items, maximum, words[1], words[0]):
        return False
    for item in items:
        event = recovered_event(link, item, cards, words, phone, now, age)
        if event is None:
            continue
        card, notify, finished, turn = event
        if finished is not None:
            completed(link.agent_id, item["project"], item["chat"], finished)
        push(link, card, notify=notify)
        if turn is not None:
            after(link, turn, recovered=True)
    bridge_prune_cards(cards, link.agent_id, link.hello, len(items), maximum)
    return True


def bridge_reminder_pass(cards, links, now, interval, limit, callbacks, settings):
    addressee, watching, notify = callbacks
    for key, card, link in bridge_reminders(cards, links, now, interval):
        uid = addressee(link, {"chat": key[2], "project": card["project"]})
        target = reminder_targets(cards, key, card, uid, watching, settings, now, limit)
        if target is not None:
            href, tag, skip = target
            notify(uid, card["body"], href, tag, kind="ask", skip=skip)


def bridge_watch_scope(db, digest, aid, pid, chat, studio):
    owner = db.execute("SELECT a.user_id = s.user_id FROM agents a JOIN sessions s ON s.digest = ?"
                       " WHERE a.id = ?", (digest, aid)).fetchone()
    access = (aid, pid) if pid and (owner is None or not owner[0]) else None
    studio = studio or db.execute(
        "SELECT 1 FROM code_chats WHERE agent_id=? AND project=? AND session_id=? AND engine='studio'",
        (aid, pid, chat)).fetchone() is not None
    return access, studio


def bridge_can_reopen(agent, uid, error):
    return (error.detail.get("code") == "closed" and getattr(error, "agent_id", None) == agent["id"]
            and not agent["has_pin"] and agent["user_id"] == uid)


def bridge_refusal_http(statuses, aid, error, refuse):
    status = statuses.get(error.code)
    issue = (refuse(502, "bridge", "мост ответил непонятно") if status is None
             else refuse(status, error.code, error.message, **error.extra))
    issue.agent_id = aid
    return issue
