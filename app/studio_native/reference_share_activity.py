"""Эталон живых ссылок, выдачи ждущих карточек и повторных уведомлений."""
from .reference_response import paused_view, reminder_plan


def share_live_filter(feeds, record_sql):
    allowed = {t: (f"s.item_id IN (SELECT id FROM {t} WHERE deleted IS NULL AND user_id = s.user_id"
                   f" AND NOT {record_sql(t)})")
               for t in ("transcripts", "scans", "translations", "speeches")}
    for table, feed in feeds.items():
        if table not in ("images", "videos"):
            raise ValueError("gallery")
        allowed[table] = (f"(s.item_id IN (SELECT id FROM {table} WHERE deleted IS NULL AND user_id = s.user_id)"
                          f" OR EXISTS (SELECT 1 FROM ({feed}) v WHERE v.user_id = s.user_id AND v.media_id = s.item_id"
                          " AND EXISTS (SELECT 1 FROM mcp_servers p WHERE p.id = v.server_id AND p.protected = 0)))")
    allowed["speech_chats"] = ("s.item_id IN (SELECT chat_id FROM speeches WHERE deleted IS NULL AND user_id = s.user_id)"
                               " AND NOT EXISTS (SELECT 1 FROM speeches WHERE chat_id = s.item_id AND user_id = s.user_id"
                               f" AND {record_sql('speeches')})")
    allowed["owui"] = ("CAST(substr(s.item_id, 1, instr(s.item_id, ':') - 1) AS INTEGER) IN"
                       " (SELECT id FROM owui_accounts WHERE user_id = s.user_id)")
    live = (" AND (s.chat_id IS NULL OR s.chat_id IN (SELECT id FROM chats WHERE deleted IS NULL"
            " AND protected_used = 0)) AND (s.item_kind IS NULL OR "
            + " OR ".join(f"(s.item_kind = '{kind}' AND {alive})" for kind, alive in allowed.items()) + ")")
    return allowed, live


def share_writes(uid, sid, source, current, sealed, new, files):
    snapshot, placeholder, label = sealed
    queries = []
    if new is None:
        sid = current["id"]
        queries.append(("UPDATE chat_shares SET sealed = ?, snapshot = ?, label = ? WHERE id = ?",
                        (snapshot, placeholder, label, sid)))
        queries.append(("DELETE FROM chat_share_files WHERE share_id = ?", (sid,)))
    else:
        digest, encrypted, pin, now, days = new
        if current:
            queries.append(("DELETE FROM chat_shares WHERE id = ?", (current["id"],)))
        queries.append(("INSERT INTO chat_shares(id,user_id,chat_id,agent_id,project,session_id,engine,token_hash,token_enc,"
                        "pin_hash,snapshot,sealed,created,expires,label,item_kind,item_id)"
                        " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        [sid, uid, source.get("chat_id"), source.get("agent_id"), source.get("project"),
                         source.get("session_id"), source.get("engine"), digest, encrypted, pin, placeholder, snapshot,
                         now, None if days is None else now + days * 86400, label, source.get("item_kind"), source.get("item_id")]))
    return sid, queries, [(sid, mid) for mid in dict.fromkeys(files)]


def share_view_writes(sid, digest, now, lifetime):
    return [("DELETE FROM chat_share_visitors WHERE digest IN (SELECT digest FROM chat_share_visitors"
             " WHERE share_id = ? ORDER BY expires DESC LIMIT -1 OFFSET 99)", (sid,)),
            ("INSERT INTO chat_share_visitors(digest,share_id,expires) VALUES(?,?,?)",
             (digest, sid, now + lifetime))]


def share_visitor_query(live, digest, now, expired):
    fields = "1" if expired else "s.id, s.user_id"
    condition = "" if expired else " AND v.expires > ?"
    return (f"SELECT {fields} FROM chat_share_visitors v JOIN chat_shares s ON s.id = v.share_id"
            f" JOIN users u ON u.id = s.user_id WHERE v.digest = ?{condition} AND u.disabled = 0"
            " AND (s.expires IS NULL OR s.expires > ?)" + live, [digest, now()] if expired else [digest, now(), now()])


def pending_status(pending, action, actions, now, ttl):
    if pending is None or pending["kind"] not in actions:
        return "gone"
    if action not in actions[pending["kind"]]:
        return "invalid"
    if pending["resolved"] is not None:
        return "gone"
    return "expired" if now() - pending["created"] > ttl else "open"


def pending_cards(rows, now, ttl, expire, payload, fields):
    out = {}
    for row in rows:
        if now() - row["created"] > ttl:
            expire(row)
            continue
        view = payload(row, "view")
        if view is not None:
            out[row["message_id"]] = paused_view(row, view, fields)
    return out


def pending_queries(now, ttl):
    return (("SELECT id,message_id FROM chat_pending WHERE resolved IS NULL AND created<?", (now - ttl,)),
            ("SELECT p.id, p.chat_id, p.created, c.user_id, c.seen FROM chat_pending p JOIN chats c ON c.id = p.chat_id"
             " JOIN messages m ON m.id = p.message_id AND m.unchosen = 0"
             " JOIN users u ON u.id = c.user_id WHERE p.resolved IS NULL AND p.created >= ? AND c.deleted IS NULL"
             " AND u.disabled = 0", (now - ttl,)))


def pending_prune(sent, rows):
    for pid in set(sent) - {row["id"] for row in rows}:
        del sent[pid]


def pending_targets(sent, row, intervals, muted, screen, timing):
    now, started, maximum = timing
    times = now, max(row["created"], started), row["seen"] or 0
    due, updates = reminder_plan(intervals, muted, screen, sent.get(row["id"], {}), times, maximum)
    if updates:
        sent.setdefault(row["id"], {}).update(updates)
    if due:
        chat = row["chat_id"]
        return f"chat/{chat}", f"chat-ask-{chat}", frozenset(intervals) - due
