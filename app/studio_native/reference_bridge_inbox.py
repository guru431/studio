"""Маршрутизация кадра, отставшие очереди и доставка уведомлений моста."""
from .reference_agent_exchange import agent_notice, agent_pending
from .reference_bridge_lifecycle import bridge_frame_json, bridge_frame_kind, bridge_push_body
from .reference_channel import reminder_due
from .reference_events import event_card
from .reference_turn_wire import response_head


def incoming_frame(message, pending, maximum, event, values):
    text = message.get("text")
    rid = response_head(text, maximum, event)
    if rid is not None and agent_pending(pending, rid) is None:
        return None
    return bridge_frame_json(text, values)


def dispatch_frame(link, frame, links):
    kind = bridge_frame_kind(frame, link.hello)
    if kind == "res":
        fut = agent_pending(link.pending, frame.get("id"))
        if fut is not None:
            fut.set_result(frame)
        return None
    if kind == "studio_status":
        link.studio_verified = link.studio_warning = None
        return None
    if kind is None or links.get(link.agent_id) is not link:
        return None
    if kind == "studio_check":
        if link.studio_checks >= 4:
            raise ValueError("studio_check")
        link.studio_checks += 1
    return kind


def stop_pending(pending, offline):
    for fut in pending.values():
        if not fut.done():
            fut.set_exception(offline())
    pending.clear()


def watch_queue(watchers, key, queue, add):
    if add:
        watchers.setdefault(key, set()).add(queue)
    elif (queues := watchers.get(key)) is not None:
        queues.discard(queue)
        if not queues:
            del watchers[key]


def queue_event(watchers, key, queue, event, limit):
    if queue.qsize() < limit:
        queue.put_nowait(("ev", event))
        return True
    watch_queue(watchers, key, queue, False)
    queue.put_nowait(("offline", None))
    return False


def bridge_notification(link, frame, notify, words, state, addressee, watching, now):
    ask, done = words
    initiators, cards, maximum = state
    aid, project, chat = link.agent_id, frame["project"], frame["chat"]
    body = bridge_push_body(frame, link.name, bool(link.hello.get("android_v1")), ask, done)
    finished = frame["e"]["k"] == "done"
    uid = addressee(link, frame) if body is not None else None
    if finished:
        initiators.pop((aid, project, chat), None)
    event_card(cards, aid, frame, body, now(), ask, maximum)
    if notify and body is not None and uid is not None and not watching(aid, chat, uid, project):
        return uid, body, *agent_notice(aid, project, chat), "done" if finished else "ask"


def reminder_targets(cards, key, card, uid, watching, settings, now, limit):
    aid, project, chat = key
    if uid is None:
        del cards[key]
        return None
    if watching(aid, chat, uid, project):
        card["seen"] = now
        return None
    reminders, muted = settings
    intervals = reminders(uid)
    due = reminder_due(card, intervals, muted(uid, "ask"), now, limit)
    if due:
        return *agent_notice(aid, card["project"], chat), frozenset(intervals) - due
