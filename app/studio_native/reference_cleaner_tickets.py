"""Эталон одноразовых предпросмотров и очереди удаления Cleaner."""
import re


def cleaner_ticket_space(tickets, preview, now, per_user, maximum):
    for key, old in list(tickets.items()):
        if old.expires <= now() or (old.user_id, old.item_id) == (preview.user_id, preview.item_id):
            tickets.pop(key, None)
    own = [key for key, old in tickets.items() if old.user_id == preview.user_id]     # старые — первыми
    for key in own[:max(0, len(own) - per_user + 1)]:
        tickets.pop(key)
    return len(tickets) < maximum


def cleaner_ticket_forget(tickets, user_id, item_id):
    for ticket, preview in list(tickets.items()):
        if preview.user_id == user_id and (item_id is None or preview.item_id == item_id):
            tickets.pop(ticket, None)


def cleaner_ticket_expire(tickets, now):
    for ticket, preview in list(tickets.items()):
        if preview.expires <= now():
            tickets.pop(ticket, None)


def cleaner_ticket_take(tickets, ticket, conn, item_id, request, now, snapshot):
    model, messages = request
    preview = tickets.get(ticket)
    if preview is not None and preview.expires <= now():
        tickets.pop(ticket, None)
        preview = None
    if (preview is None or preview.user_id != conn.user_id or preview.item_id != item_id
            or preview.conn.id != conn.id or preview.model != model or preview.messages != messages
            or preview.expires <= now() or preview.snapshot != snapshot(conn)):
        return None
    tickets.pop(ticket)
    return preview


def cleaner_retry_queries(ids, route, retry):
    out = []
    for start in range(0, len(ids), 500):
        part = ids[start:start + 500]
        marks = ",".join("?" * len(part))
        if route:
            out.append((f"DELETE FROM cleaner_deletions WHERE id IN ({marks})", part))
        else:
            out.append((f"UPDATE cleaner_deletions SET retry_at = MAX(retry_at, ?) WHERE id IN ({marks})", [retry, *part]))
    return out


def cleaner_cleanup_status(status, route):
    if status in (204, 404):
        return "done"
    if status == 401 or route and status == 403:
        return "key"
    return "throttle" if status in (403, 429) else "retry"


def cleaner_cleanup_request(row, token):
    key = {"X-Cleaner-Key": token} if row["route"] else {"Authorization": f"Bearer {token}"}
    return f'{row["base_url"]}/api/v1/chats/{row["remote_id"]}', key


def cleaner_identifier(value, maximum):
    return isinstance(value, str) and value.isascii() and value.isalnum() and len(value) <= maximum


def cleaner_journal(value, shared):
    remote, rid, *mark = value.split("/") + [""]
    if (not all(re.fullmatch(r"[0-9A-Za-z]{1,128}", s) for s in (remote, rid))
            or mark not in ([""], [shared, ""])):
        return None
    return remote, rid, mark[0] == shared


def cleaner_changed_settings(previous, base, submitted, forced, web):
    key = submitted
    if key is None:
        if base == previous["base_url"]:
            key = previous["key"]
        elif base and previous["key"]:
            return None, "address"
    if forced and not (base and key):
        return None, "forced"
    if web and not (base and key):
        return None, "web"
    web = web if web is not None else bool(previous["web"] and base and key)
    return {"base_url": base, "key": key, "forced": forced, "web": web}, None


def cleaner_manual_owner(result):
    owner = result.get("owner")
    if isinstance(owner, str) and 0 < len(owner) <= 128:
        return owner
