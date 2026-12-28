"""Эталон формирования сообщений и снимков из видимой части диалога."""
import base64

from .reference_dialog_rows import message_parts
from .reference_dialogs import message_view, with_variants
from .reference_snapshots import shared_message


def chat_browser_alive(row, now, timeout):
    return (row["via"] == "browser" and row["status"] == "streaming" and row["alive_at"] is not None
            and now() - row["alive_at"] < timeout)


def chat_answer_busy(rows, now, timeout):
    browser = False
    for row in rows:
        if row["via"] == "server":
            return "server"
        if not browser and chat_browser_alive(row, now, timeout):
            browser = True
    return "browser" if browser else None


def dialog_message_batch(rows, atts, views, pending, file_step, streams, settings):
    now, timeout, scan_failed, card = settings
    out = []
    for row in rows:
        task = streams.get(row["id"])
        files = atts.get(row["id"], [])
        attachments, steps, live = message_parts(row, files, views, task, file_step, None, card)
        out.append(message_view(row, attachments, steps, pending, chat_browser_alive(row, now, timeout), live, scan_failed))
    return with_variants(rows, out)


def dialog_snapshot(title, rows, atts, reasoning, show, permitted):
    files, messages = [], []
    for row in rows:
        shown = show(row, [])
        attachments = []
        for item in atts.get(row["id"], []):
            if permitted(item["media_id"]):
                files.append(item["media_id"])
                attachments.append(item)
        messages.append(shared_message(row, shown, attachments, reasoning))
    return {"title": title or "", "messages": messages}, files


def dialog_prior_queries(chat, start):
    args = chat, start["created"], start["rowid"]
    return (("SELECT unchosen, role, usage, tools, status FROM messages WHERE chat_id = ?"
             " AND (created, rowid) < (?, ?) ORDER BY created, rowid", args),
            ("SELECT a.name, s.id, s.state FROM attachments a JOIN messages m ON m.id = a.message_id"
             " LEFT JOIN scans s ON s.attachment_id = a.id AND s.user_id = a.user_id AND s.deleted IS NULL"
             " AND a.kind = 'document' AND a.text IS NULL"
             " WHERE m.chat_id = ? AND (m.created, m.rowid) < (?, ?) AND m.unchosen = 0"
             " ORDER BY m.created, m.rowid, a.created, a.rowid", args))


def dialog_variant_choice(chat, message, user):
    if user is None:
        return None
    args = message, chat, user["created"], user["rowid"]
    return (("SELECT 1 FROM messages WHERE id = ? AND chat_id = ? AND role = 'assistant' AND (created, rowid) > (?, ?)", args),
            ("UPDATE messages SET unchosen = (id != ?) WHERE chat_id = ? AND role = 'assistant' AND (created, rowid) > (?, ?)", args))


def dialog_web_controls(out, controls, item, conn, tools):
    out["model_protected"] = item is not None and bool(item["protected"])
    out["web_tools"] = [] if out["cleaner"] or out["model_protected"] else tools(conn, mcp_model=controls["mcp_ok"])


def dialog_controls(out, row, controls, settings, consent, role, web_consent):
    out["external_web"] = False
    out.update(settings)
    out["mcp_ok"] = controls["mcp_ok"] or (out["proxied"] and not out["cleaner"])
    out["mcp_file_consent"] = consent
    if (out["web"] and "search" in out["web_tools"]) or (out["mcp_ids"] and out["mcp_ok"]):
        out["external_web"] = web_consent(row["id"], row["web_consent"])
    out["role"] = {"id": role["id"], "name": role["name"]} if role else None
    return out


def chat_photo_url(data, mime):
    return f"data:{mime};base64," + base64.b64encode(data).decode()


def turn_cancelled(shutdown, gave_up, words):
    return ("error" if shutdown or gave_up else "stopped"), (words if gave_up and not shutdown else None)


def turn_dispatch_result(status, error, seconds, metrics):
    if error is not None:
        return "error", error
    from .reference_streaming import chat_done
    return "done", chat_done(status, seconds, metrics)
