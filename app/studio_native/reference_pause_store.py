"""Эталон снятия, продолжения и напоминаний пауз."""
from .reference_agent_json import json_decode, json_encode
from .reference_dialog_store import dialog_stream_limit
from .reference_dialog_turns import pending_signature
from .reference_pending import expire_steps
from .reference_share_activity import pending_prune, pending_targets


def pending_save(db, pid, task, kind, payload, view, handlers):
    encrypt, now, waiting = handlers
    sealed = encrypt(json_encode(payload, ensure_ascii=False)).decode("ascii")
    shown = encrypt(json_encode(view, ensure_ascii=False)).decode("ascii")
    db.execute("INSERT INTO chat_pending(id, chat_id, message_id, kind, payload, view, created)"
               " VALUES (?, ?, ?, ?, ?, ?, ?)", (pid, task.chat_id, task.message_id, kind, sealed, shown, now()))
    task._step(waiting(kind, view))
    task.paused = pid
    task.fresh = True
    task.put("pending", {"id": pid, "kind": kind, **view})


def pending_unanswer(db, mid):
    row = db.execute("SELECT tools FROM messages WHERE id = ?", (mid,)).fetchone()
    steps = json_decode(row["tools"] or "[]") if row is not None else []
    steps = expire_steps(steps)
    if steps is not None:
        db.execute("UPDATE messages SET tools = ? WHERE id = ?", (json_encode(steps, ensure_ascii=False), mid))


def pending_supersede(db, chat, resolve, now):
    for row in db.execute("SELECT id, message_id FROM chat_pending WHERE chat_id = ? AND resolved IS NULL",
                          (chat,)).fetchall():
        db.execute(f"UPDATE chat_pending SET {resolve}, outcome = 'superseded' WHERE id = ?", (now(), row["id"]))
        pending_unanswer(db, row["message_id"])


def pending_reopen(db, uid, chat, pending, body, resolve, controls):
    now, busy, limit = controls
    pid, mid = pending["id"], pending["message_id"]
    if db.execute(f"UPDATE chat_pending SET {resolve}, outcome = ? WHERE id = ? AND resolved IS NULL",
                  (now(), body.action, pid)).rowcount != 1:
        return None
    busy(chat)
    if dialog_stream_limit(db, uid, limit):
        return "streams"
    if db.execute("UPDATE messages SET status = 'streaming', error = NULL WHERE id = ? AND chat_id = ?"
                  " AND status = 'done' AND unchosen = 0", (mid, chat)).rowcount != 1:
        return None
    message = db.execute("SELECT content, reasoning, reasoning_sec, usage, gen_ms, total_ms FROM messages"
                         " WHERE id = ?", (mid,)).fetchone()
    user = db.execute("SELECT id FROM messages WHERE chat_id = ? AND role = 'user'"
                      " ORDER BY created DESC, rowid DESC LIMIT 1", (chat,)).fetchone()
    db.execute("INSERT INTO chat_turn_requests(chat_id,request_id,fingerprint,user_message_id,assistant_message_id)"
               " VALUES (?, ?, ?, ?, ?)", (chat, body.request_id, pending_signature(pid, body),
                                           user["id"] if user else "", mid))
    return mid, message, user["id"] if user else None


def pending_reminders(sent, rows, timing, push):
    pending_prune(sent, rows)
    screen = push.on_screen()
    for row in rows:
        uid = row["user_id"]
        targets = pending_targets(sent, row, push.reminders(uid), push.muted(uid, "ask"), screen, timing)
        if targets:
            path, tag, skip = targets
            push.notify_later(uid, push.DECISION_NOTICE, path, tag,
                              title=push.STUDIO, quiet=True, kind="ask", skip=skip)
