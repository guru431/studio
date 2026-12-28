"""Окно, параметры и выдача запросов моста, повторные квитанции и досланные завершения."""
from .reference_agent_dispatch import bridge_arguments, bridge_visible, bridge_window
from .reference_channel import completion_notice


def _rejected(task):
    if task.cancelled():
        return True
    error = task.exception()
    return error is not None and getattr(error, "accepted", None) is None


def receipt_finished(records, key, held, task):
    if _rejected(task) and records.get(key) is held:
        del records[key]


def receipt_retry(records, key, held, error):
    if (reply := getattr(error, "accepted", None)) is not None:
        return held.op, reply
    if records.get(key) is held:
        del records[key]


def receipt_rollback(records, key, error, undo):
    held = records.get(key) if key is not None else None
    if held is None:
        if getattr(error, "accepted", None) is None:
            undo()
    elif held.task.done():
        receipt_rollback_done(undo, held.task)
    else:
        return held.task


def receipt_rollback_done(undo, task):
    if _rejected(task):
        undo()


def agent_request_args(args, request, aid, engine, require, invalid):
    if "chat" in args:
        window = request.headers.get("x-studio-window")
        if window is not None:
            if not bridge_window(window):
                return "неверный идентификатор окна"
            args["window"] = window
        selected = engine(request, aid, args["chat"])
        if selected != "claude":
            require(aid, selected)
            args["engine"] = selected
    if not bridge_arguments(args):
        return invalid


def agent_request_start(link, args, reads, uid, owner, available):
    catalog, metadata = reads
    if catalog and link.hello.get("studio") and available(uid, owner):
        args["include_studio"] = True
    if metadata:
        if link.metadata_reads >= 4:
            return False
        link.metadata_reads += 1
    return True


def agent_request_result(data, op, catalog, scope, identity, available, projects):
    uid, owner, aid = identity
    hide = catalog and isinstance(data.get("items"), list) and not available(uid, owner)
    if scope is not None and op in ("projects", "activity"):
        scope = projects(uid, aid)
    return bridge_visible(data, op, hide, scope)


def recovered_event(link, item, cards, words, phone, now, limit):
    ask, done = words
    if link.hello.get("android_v1") and not phone(link, item, item["status"] in done):
        return None
    question = item["status"] in ask
    held = cards.get((link.agent_id, item["project"], item["chat"]))
    card, notify = completion_notice(item, held, question)
    if card is None:
        return None
    if question:
        return card, notify, None, None
    return card, notify, now() - min(item["ago"], limit), {**item, "e": {"status": item["status"]}}


def agent_session_valid(row, now, while_locked, locked, digest):
    return (row is not None and not row["disabled"] and row["expires"] > now
            and (while_locked or not locked(digest, "code")))
