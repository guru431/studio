"""Эталон переходов сокета и подтверждения отправки в Open WebUI."""
from .reference_owui_events import owui_session_id
from .reference_owui_flow import owui_frame
from .reference_owui_session import owui_id_valid, owui_wire_refusal


def owui_socket_action(frame, connecting, refusal):
    if frame == "2":
        return "ping", None
    if frame.startswith(("44", "41", "1")):
        return "drop", None
    if connecting and frame.startswith("40"):
        return "connected", owui_session_id(frame[2:])
    if not connecting and frame.startswith("42"):
        callback, events = owui_frame(frame[2:])
        if callback:
            return "refuse", owui_wire_refusal(callback, refusal)
        return "events", events
    return "ignore", None


def owui_link_failure(status, detail):
    code = detail.get("code") if isinstance(detail, dict) else None
    if status == 404 or code == "not_found":
        return "closed", code
    if code in ("relogin", "unsupported"):
        return code, code
    return "down", code


def owui_resume_tasks(turns, started, pending, status, body):
    if status == 404 or status == 200 and body.get("task_ids") == []:
        for mid in pending:
            turns.pop(mid, None)
            started.pop(mid, None)


def owui_transfer_link(previous, replacement):
    replacement.watchers, replacement.turns = previous.watchers, previous.turns
    replacement.since, replacement.shown = previous.since, previous.shown
    replacement.started, replacement.inactive = previous.started, previous.inactive
    previous.started, previous.inactive = {}, {}
    previous.watchers, previous.turns = [], {}


def owui_drop_waiting(waiting, aid):
    for key in [key for key in waiting if key[0] == aid]:
        del waiting[key]


def owui_cached_token(current, now, ahead, force, stale):
    if not force and current and current[1] - now() >= ahead:
        return current[0]
    if stale is not None and current and current[0] != stale:
        return current[0]


def owui_draft_cleanup(aid, items, status):
    if items and status not in (400, 401, 403, 404, 413, 422):
        placeholders = ", ".join("?" for _ in items)
        return (f"DELETE FROM owui_file_drafts WHERE account_id = ? AND file_id IN ({placeholders})",
                [aid, *(item["id"] for item in items)])


def owui_sent(result, chat):
    if result.get("queued") is True:
        return True, chat
    found = result.get("chat_id")
    if chat is None and not owui_id_valid(found, False, False):
        return False, None
    return False, chat or found


def owui_signal(account, event, notice, ask, notices):
    words = ask if notice == "ask" else notices[0 if event["error"] is None else 1]
    return words, f"owui/{account}/{event['chat_id']}", event["message_id"]


def owui_watcher_close(queue, closed):
    while not queue.empty():
        queue.get_nowait()
    queue.put_nowait(closed)
