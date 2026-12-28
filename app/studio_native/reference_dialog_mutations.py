"""Эталон состава записи хода, дат и параметров запросов диалога."""
from .reference_agent_json import json_bytes, json_encode
from .reference_digests import sha256_hex


def chat_photo_header(data):
    return data.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff")) or (data[:4] == b"RIFF" and data[8:12] == b"WEBP")


def draft_query(uid, ids, estimate):
    keys = list(dict.fromkeys(ids))
    if not keys:
        return None
    marks = ",".join(["(?,?)"] * len(keys))
    args = [v for i, key in enumerate(keys) for v in (i, key)]
    join = "JOIN" if estimate else "LEFT JOIN"
    condition = " WHERE a.kind != 'document' OR a.text IS NOT NULL" if estimate else ""
    return (f"WITH chosen(pos, aid) AS (VALUES {marks}) SELECT a.* FROM chosen {join} attachments a"
            " ON a.id = chosen.aid AND a.user_id = ? AND a.message_id IS NULL" + condition + " ORDER BY chosen.pos",
            [*args, uid])


def cleaner_documents(rows):
    docs = []
    for row in rows:
        if row["kind"] == "document":
            if row["text"] is None:
                return None
            docs.append(row)
    return docs


def dialog_last_query(chat, user):
    condition = " AND role = 'user'" if user else ""
    return ("SELECT id FROM messages WHERE chat_id = ? AND unchosen = 0" + condition
            + " ORDER BY created DESC, rowid DESC LIMIT 1", [chat])


def dialog_history_query(chat, variants):
    where = "" if variants else " AND unchosen = 0"
    return "SELECT * FROM messages WHERE chat_id = ?" + where + " ORDER BY created, rowid", [chat]


def dialog_skill_query(chat, target):
    where, args = "", [chat]
    if target is not None:
        where = " AND (created, rowid) <= (?, ?)"
        args.extend([target["created"], target["rowid"]])
    return ("SELECT id, content, skill FROM messages WHERE chat_id = ? AND unchosen = 0"
            " AND skill IS NOT NULL" + where + " ORDER BY created DESC, rowid DESC LIMIT 1", args)


def dialog_variant_writes(chat, user):
    args = (chat, user["created"], user["rowid"])
    return [("DELETE FROM messages WHERE chat_id = ? AND role = 'assistant' AND content = ''"
             " AND (created, rowid) > (?, ?)", args),
            ("UPDATE messages SET unchosen = 1 WHERE chat_id = ? AND role = 'assistant'"
             " AND (created, rowid) > (?, ?)", args)]


def dialog_delete_query(chat, start, following):
    sql = "DELETE FROM messages WHERE chat_id = ? AND (created, rowid) >= (?, ?)"
    args = [chat, *start]
    if following is not None:
        sql += " AND (created, rowid) < (?, ?)"
        args.extend(following)
    return sql, args


def dialog_user_writes(chat, mid, content, mark, route, now, edit):
    via, model = route
    if edit is None:
        return [("DELETE FROM messages WHERE chat_id = ? AND unchosen = 1", (chat,)),
                ("INSERT INTO messages(id, chat_id, role, content, skill, status, via, model, created)"
                 " VALUES (?, ?, 'user', ?, ?, 'done', ?, ?, ?)", (mid, chat, content, mark, via, model, now))]
    target, removed = edit
    return [("DELETE FROM messages WHERE chat_id = ? AND (created, rowid) > (?, ?)",
             (chat, target["created"], target["rowid"])),
            *(("DELETE FROM attachments WHERE message_id = ? AND id = ?", (mid, aid)) for aid in removed),
            ("UPDATE messages SET content = ?, skill = ?, via = ?, model = ? WHERE id = ?",
             (content, mark, via, model, mid))]


def dialog_answer_writes(chat, message_ids, route, now, consent, update, receipt):
    user, answer = message_ids
    via, model = route
    title, protected = update
    queries = [
        ("INSERT INTO messages(id, chat_id, role, content, status, via, model, created, alive_at,"
         " transcript_consent) VALUES (?, ?, 'assistant', '', 'streaming', ?, ?, ?, ?, ?)",
         (answer, chat, via, model, now, now, consent)),
        ("UPDATE chats SET title = ?, updated = ?, protected_used = max(protected_used, ?),"
         " web = CASE WHEN protected_used OR ? THEN 0 ELSE web END WHERE id = ?",
         (title, now, protected, protected, chat))]
    if receipt is not None:
        queries.append(("INSERT INTO chat_turn_requests(chat_id,request_id,fingerprint,user_message_id,assistant_message_id)"
                        " VALUES (?, ?, ?, ?, ?)", (chat, *receipt, user, answer)))
    return queries


def dialog_consent_query(chat, endpoint, model, last):
    recipient = sha256_hex(json_bytes(endpoint))
    query = ("SELECT 1 FROM messages WHERE chat_id = ? AND role = 'assistant' AND model = ? AND transcript_consent = ?"
             " AND (created, rowid) > (?, ?) LIMIT 1", (chat, model, recipient, last[0], last[1]))
    return recipient, query


def dialog_finish_query(mid, content, status, thought, error, metrics):
    usage, gen, total, params = metrics
    return ("UPDATE messages SET content = ?, status = ?, reasoning = ?, reasoning_sec = ?, error = ?,"
            " usage = ?, gen_ms = ?, total_ms = ?, applied_parameters = ? WHERE id = ? AND status = 'streaming'",
            (content, status, *thought, error, json_encode(usage) if usage else None, gen, total,
             json_encode(params) if params else None, mid))


def dialog_patch_query(chat, fields):
    allowed = {"title", "pinned", "connection_id", "model", "mcp_model_sid", "mcp_ids", "mcp_off", "mcp_tools_off",
               "web_consent", "thinking", "effort", "sampling", "web", "role_id", "project_id"}
    if set(fields) - allowed:
        raise ValueError("dialog field")
    cols = ", ".join(f"{key} = ?" for key in fields)
    return f"UPDATE chats SET {cols} WHERE id = ?", [*fields.values(), chat]


def dialog_move_query(uid, conn, model, rows, trusted, present):
    ids = [r["id"] for r in rows if (trusted or not r["protected_used"])
           and (conn.proxied and not conn.cleaner or not present(uid, r["mcp_ids"]))]
    query = None
    if ids:
        marks = ",".join("?" * len(ids))
        query = (f"UPDATE chats SET connection_id = ?, model = ? WHERE user_id = ? AND id IN ({marks})",
                 [conn.id, model, uid, *ids])
    return {"moved": len(ids), "kept": len(rows) - len(ids)}, query


def dialog_streams(streams, chat, uid, message, waiting):
    selected = []
    for st in streams.values():
        if chat is not None and st.chat_id != chat:
            continue
        if uid is not None and st.user_id != uid:
            continue
        if message is not None and st.message_id != message:
            continue
        if waiting:
            if st.card_wait is None:
                continue
            st.gave_up = True
        selected.append(st)
    return selected
