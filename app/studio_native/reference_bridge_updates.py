"""Приём кадров и досылка пропущенных событий моста."""
from .reference_agent_turns import sync_intent
from .reference_bridge_events import bridge_recover_batch
from .reference_bridge_inbox import incoming_frame, bridge_notification
from .reference_channel import bridge_runtime
from .reference_hello import bridge_hello


def bridge_handshake(frame, flags, catalogs, features, reasons, engines, errors):
    version, protocol = errors
    try:
        result = bridge_hello(frame, flags, catalogs, features, reasons, version)
        return bridge_runtime(frame, result, engines)
    except ValueError:
        raise protocol("hello") from None


def bridge_socket_frame(message, link, limits, disconnect, protocol):
    if message.get("type") == "websocket.disconnect":
        raise disconnect(message.get("code", 1000))
    try:
        return incoming_frame(message, link.pending, *limits)
    except ValueError as exc:
        raise protocol(str(exc)) from None


def bridge_reconnected(link, frame, state, words, callbacks, now, limits):
    links, cards = state
    if links.get(link.agent_id) is not link:
        return None
    items = frame.get("items")
    if not bridge_recover_batch(link, items, cards, words, callbacks, now, limits):
        return False, 0
    return True, len(items)


def bridge_turn_finished(link, frame, recovered, records, kind, hooks, age):
    finish, place = hooks
    finish(link.agent_id, frame.get("turn"), completed=(frame["project"], frame["chat"]))
    request = sync_intent(records, kind, link.agent_id, frame, recovered)
    if request is not None:
        return request, frame["project"], place(link, frame), recovered and frame["ago"] >= age


def bridge_push_event(link, frame, notify, words, state, handlers):
    recipient, watching, clock, push = handlers
    notice = bridge_notification(link, frame, notify, words, state, recipient, watching, clock)
    if notice is not None:
        uid, body, href, tag, kind = notice
        push(uid, body, href, tag, kind=kind)
