"""Состояние сокета Open WebUI и доставка событий наблюдателям."""
from .reference_owui_delivery import owui_untrack
from .reference_owui_events import owui_settle
from .reference_owui_flow import owui_silence
from .reference_owui_session import owui_link_update, owui_rekey, owui_waiting
from .reference_owui_socket import (
    owui_drop_waiting, owui_link_failure, owui_signal, owui_transfer_link, owui_watcher_close,
)


def owui_start_link(link, acc, now, offline, silence, event):
    link.acc = acc
    link.watchers = []
    link.turns = {}
    link.started = {}
    link.inactive = {}
    link.since = now
    link.state = "connecting"
    link.shown = link.sid = link.transport = link.sent_token = None
    link.refusal = 503, offline
    link.silence = silence
    link.settled = event()
    link.wake = event()


def owui_switch_link(link, state):
    link.state = state
    if event := owui_link_update(state, link.shown):
        link.shown = event["state"]
        link.publish(event)


def owui_refuse_link(link, error, closed):
    stage, code = owui_link_failure(error.status_code, error.detail)
    link.refusal = error.status_code, error.detail
    if stage == "closed":
        for watcher in link.watchers:
            owui_watcher_close(watcher, closed)
    else:
        link._set(stage)
    return stage, code


def owui_settled(link, event):
    settled, link.settled = link.settled, event()
    settled.set()


def owui_open_frame(opening, low, high, default):
    if opening.startswith("0"):
        return owui_silence(opening[1:], low, high, default)


def owui_release_event(link, waiting, event, now, push):
    owui_waiting(waiting, event, link.acc.id, link.acc.user_id, now)
    released, notice = owui_settle(event, link.turns, link.started, link.inactive, now)
    if not released:
        return
    if notice:
        signal = owui_signal(link.acc.id, event, notice, push.DECISION_NOTICE, push.CHAT_NOTICES)
        push.notify_later(link.acc.user_id, *signal, title=push.OWUI_TITLE, quiet=True, kind=notice)
    link._released()


def owui_publish_events(link, events):
    for event in events:
        link._release(event)
        link.publish(event)


def owui_await_link(link, now):
    link.since = max(link.since, now)
    if link.state == "up" and link.sid:
        return link.sid, None
    if link.state != "relogin":
        settled = link.settled
        link.hurry()
        return None, settled
    return None, None


def owui_set_chat(link, message, chat):
    if link is not None and owui_rekey(link.turns, link.started, link.inactive, message, chat):
        owui_untrack(link, message)


def owui_detach_link(links, waiting, aid):
    owui_drop_waiting(waiting, aid)
    return links.pop(aid, None)


def owui_replace_link(links, acc, create):
    previous = links.get(acc.id)
    if previous is not None:
        replacement = links[acc.id] = create(acc)
        owui_transfer_link(previous, replacement)
        replacement._set("down")
    return previous
