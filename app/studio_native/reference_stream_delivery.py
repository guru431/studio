"""Эталон выдачи и промежуточного сохранения ответа модели."""
from .reference_dialog_output import request_size
from .reference_dialog_rules import dialog_mcp_usage, dialog_end_round
from .reference_mcp_attachments import mcp_skipped_steps
from .reference_response import token_report, chat_step
from .reference_stream_round import mcp_thought, mcp_delta, summary_layout_fits
from .reference_streaming import accumulate_usage, thought_fragment, reply_calls
from .reference_turn_controls import turn_cleaner_piece, turn_checkpoint, turn_scan_progress, turn_retain_queries
from .reference_turn_cycles import round_history
from .reference_turn_text import turn_scan_failure


def stream_report(task, usage):
    total = token_report(task.usage, usage, task.reported_tokens)
    if total is not None:
        task.reported_tokens = total
        task.put("usage", {"tokens": total})


def stream_delta(db, task, text, now, every):
    task.answer.append(text)
    task.fresh = True
    task.put("delta", text)
    if query := turn_checkpoint(task, now(), every):
        db.execute(*query)


def stream_think(task, piece, now, limits, local):
    action, shown = thought_fragment(task, piece, now, limits, local)
    if action == "pulse" or shown:
        task.fresh = True
        task.put("think", shown)
    if action in ("save", "cut"):
        task._save()
    return action


def stream_step(db, task, step):
    encoded, source = chat_step(task.steps, task._encoded_steps, step, task.part)
    db.execute("UPDATE messages SET tools = ? WHERE id = ? AND status = 'streaming'", (encoded, task.message_id))
    if source is not None:
        task.put("source", source)
    return "ошибка" if "error" in step else "заметка" if "note" in step else "ok"


def stream_notes(task, failed, notes, uploads):
    if task.resume is None:
        for event, step in mcp_skipped_steps(failed, notes, uploads):
            task.put("tool", event)
            task._step(step)


def stream_start_rounds(task, now, limits, controls):
    task.deadline = now() + limits.STREAM_TOTAL_SEC
    key = (task.conn.id, task.model) if task.conn is not None else None
    if key is None:
        task.builtin_off = not controls(task.mcp_model_tool)["mcp_ok"]
    elif now() - limits.NO_TOOLS.get(key, -float("inf")) < limits.NO_TOOLS_SEC:
        task.builtin_off = True
    round_history(task)
    return key


def stream_cleaner_update(db, task, kind, data, limits):
    raw, error = turn_cleaner_piece(task, kind, data, limits)
    if raw is not None:
        db.execute("UPDATE messages SET cleaner_raw = ? WHERE id = ?", (raw, task.message_id))
        task.put("cleaner", {"raw": raw})
    return error


def stream_round_result(task, stream, usage, sent, silent, calls, handlers):
    note, tool_call, aborted = handlers
    if usage:
        if not silent:
            accumulate_usage(task.usage, usage)
        if (chars := request_size(sent)) is not None:
            note(task.conn, task.model, chars, usage)
    if stream.ending == "abort":
        return aborted, None, [], stream.text
    return dialog_end_round(stream.ending, calls.finish(), stream.text, None, tool_call)


def stream_mcp_result(task, response, mode, calls, limits, handlers):
    text, ending, usage, reply = response
    silent, part, started = mode
    now, tool_call, long_thought = handlers
    text = dialog_mcp_usage(task, text, usage, reply, silent, started, now)
    too_long, thought = mcp_thought(reply, silent, part, limits.REASONING_MAX)
    if too_long:
        return long_thought, None, [], ""
    if thought is not None:
        error = task._think(thought)
        task._think_end()
        if error is not None:
            return error, None, [], ""
    delta, error = mcp_delta(text, len(task.answer), silent, part, limits)
    if delta:
        task._delta(delta)
    if error is not None:
        return error, None, [], ""
    if ending == "abort":
        return limits.MODEL_ABORTED, None, [], text
    if not reply_calls(calls, reply):
        return None
    return dialog_end_round(ending, calls.finish(), text, task.recovery == "continue", tool_call)


def stream_scan_status(db, task, query, deadline, ocr, now, limits):
    rows = db.execute(*query).fetchall()
    failure = turn_scan_failure(rows, len(task.scans), limits.SCAN_FAILED)
    if failure is not None:
        task.content = failure
        return "failed", deadline
    deadline, ready = turn_scan_progress(task, ocr.progress(task.scans), rows, deadline, ocr.idle,
                                          now, limits.SCAN_IDLE_SEC)
    if ready:
        return "ready", deadline
    if now() >= deadline:
        task.content = f"{limits.SCAN_FAILED}: истекло время ожидания распознавания"
        return "timeout", deadline
    return "wait", deadline


def stream_retain_summary(db, task, summary, seed, turns, tokens, handlers):
    layout, document, human, retain = handlers
    if task.protected or task.conn and task.conn.routed:
        return summary
    limit = int(tokens * task.ratio)
    if task.mcp_model_tool and not summary_layout_fits(layout(task.mcp_model_tool), limit):
        return summary
    row = db.execute("SELECT protected_used FROM chats WHERE id=? AND user_id=?", (task.chat_id, task.user_id)).fetchone()
    if row is None or row[0]:
        return summary
    attachments, first = turn_retain_queries(task.chat_id, task.user_id)
    docs = {document(file, None).rstrip("\n") for file in db.execute(*attachments)}
    first_user = db.execute(*first).fetchone()
    opening = human(first_user) if first_user is not None else ""
    return retain(summary, seed, turns, limit, docs, opening)
