"""Проверки выдачи файлов, ссылок, предпросмотра и снимков."""
import json

from .reference_download_tickets import personal_cookie, personal_ticket
from .reference_link_delivery import (file_link_snapshot, file_link_write, folder_link_audience,
                                      folder_link_query, folder_link_write)
from .reference_media_ledger import file_link_quota
from .reference_personal_files import personal_servers, personal_upload
from .reference_project_delivery import project_link_cards, project_link_charge, project_link_limit
from .reference_storage import storage_size

SELECT = ("SELECT l.*, f.name, f.project_id, f.media_id FROM project_links l JOIN users u ON u.id=l.user_id"
          " JOIN chat_project_files f ON f.id=l.item_id JOIN chat_projects p ON p.id=f.project_id"
          " WHERE p.user_id=u.id AND f.user_id=u.id AND u.disabled=0 AND l.expires>?"
          " AND (f.expires_at IS NULL OR f.expires_at>?1)")
AVAILABLE = " AND coalesce(l.remaining,1)>0"


def personal_preview_file(path, limit):
    with open(path, "rb") as file:
        data = file.read(limit + 1)
    return data if len(data) <= limit else None


def personal_inventory(db, uid, declared, local, sections, catalog):
    source, names, chunk = catalog
    rows = [(item["id"], item["name"], item["protected"], files) for item, files in declared]
    found = None
    if local and sections:
        found = {row[0] for row in db.execute(source +
                 " SELECT DISTINCT f.section FROM section_files f JOIN media m ON m.id = f.id WHERE m.user_id = :uid",
                 {"uid": uid})}
    return personal_servers(rows, chunk, local, names, found)


def personal_issue_ticket(session, kind, value, stamp, now, encrypt):
    raw = json.dumps([session.uid, session.sid, stamp(session.stamp), kind, now(), value], ensure_ascii=False)
    return f"/api/my-files/{session.sid}/download/{encrypt(raw).decode()}"


def personal_redeem_ticket(uid, sid, encoded, limits, checks):
    if len(encoded) > limits[0]:
        raise ValueError
    decrypt, now, lookup, stamp = checks
    fields = json.loads(decrypt(encoded.encode()))
    signature, kind, value = personal_ticket(fields, uid, sid, now(), limits[1])
    item = lookup(uid, sid)
    if not item["enabled"] or signature != stamp(item["secret_enc"]):
        raise ValueError
    return item, kind, value


def personal_stream_live(request, session, stream_live, lookup):
    digest = getattr(getattr(request, "state", None), "digest", None)
    if digest and not stream_live(digest, session.uid):
        return False
    item = lookup(session.uid, session.sid)
    return bool(item["enabled"] and item["secret_enc"] == session.stamp)


def personal_upload_reply(code, reply, http, failed):
    if code == 409 and isinstance(reply, dict) and type(reply.get("size")) is int:
        raise http(409, {"code": "gap", "message": "Продолжите загрузку с принятого места",
                         "size": storage_size(reply["size"])})
    if code != 200:
        raise failed(code, reply)
    return personal_upload(reply)


def personal_archive_reply(session, reply, name, ticket):
    import re
    zid = reply.get("id")
    if not isinstance(zid, str) or not re.fullmatch(r"[0-9a-f]{32}", zid):
        return None
    return {"url": ticket(session, "zip", [zid, name]), "size": storage_size(reply.get("size"))}


def personal_link_issue(db, scope, content, limits, callbacks, source):
    uid, sid, stamp = scope
    path, entry, digest, size = content
    security, now, generate, uuid = callbacks
    lookup, stamp_of, refused = source
    item = lookup(uid, sid)
    if not item["enabled"] or item["protected"] or stamp_of(item["secret_enc"]) != stamp:
        raise refused("Файл MCP недоступен")
    if not file_link_quota(db, uid, now(), limits[0]):
        raise refused("Слишком много действующих ссылок — отзовите ненужные", "links", 409)
    token, lid, issued = generate(32), uuid().hex, now()
    fields = security.encrypt(path), security.encrypt(entry["name"]), security.encrypt(digest)
    db.execute(*file_link_write((lid, security.digest(token), uid, sid), stamp, fields,
                                size, entry["mtime"], issued, limits[1]))
    return token, lid, issued + limits[1]


def personal_link_source(row, lookup, http):
    if row is not None:
        try:
            item = lookup(row["user_id"], row["server_id"])
        except http:
            return None
        if item["enabled"] and not item["protected"]:
            return item


def personal_link_target(row, item, plain, stamp):
    path, name = plain(row["path_enc"]), plain(row["name_enc"])
    if stamp(item["secret_enc"]) == row["stamp"] and path and name:
        return path, name


def personal_open_cookie(opened, cookie, now, lifetime, decrypt):
    if not opened or len(opened) > 512:
        raise ValueError
    fields = json.loads(decrypt(opened.encode("ascii")))
    return personal_cookie(fields, cookie, now(), lifetime)


def personal_take_snapshot(cache, key, close):
    if saved := cache.pop(key, None):
        snapshot, _, timer = saved
        timer.cancel()
        if close:
            snapshot.close()
        else:
            return snapshot


def personal_return_snapshot(cache, key, snapshot, verified, timing, bounds, schedule):
    size, maximum, budget = bounds
    keep = file_link_snapshot(cache, verified, *timing, size, maximum, budget)
    if keep:
        ttl, stale = keep
        for old in stale:
            personal_take_snapshot(cache, old, True)
        current_loop, drop = schedule
        timer = current_loop().call_later(ttl, drop, key)
        cache[key] = (snapshot, size, timer)
    else:
        snapshot.close()


def folder_issue(db, uid, body, names, password, policy, providers):
    entries, now, limit, recipients = policy
    digest, encrypt, generate, uuid = providers
    available = project_link_limit(db, uid, body.item, entries, now, limit)
    if available is None:
        return None
    issued, full = available
    if full:
        raise ValueError("links")
    token, lid = generate(32), uuid().hex
    ids = lid, digest(token), encrypt(token), uid
    expires, write = folder_link_write(ids, body, recipients(names), password, issued)
    db.execute(*write)
    return token, lid, expires


def folder_links(db, request, now, url, decrypt, invalid):
    rows = db.execute(SELECT + AVAILABLE + " AND l.user_id=? ORDER BY l.created DESC", (now, request.state.user.id))
    return project_link_cards(rows, request, url, decrypt, invalid)


def folder_live(db, request, now, digest, lid, streaming, checks):
    decrypt, invalid, auth, confirmed = checks
    row = db.execute(*folder_link_query(SELECT, AVAILABLE, now, digest, lid, streaming)).fetchone()
    if not row:
        return None
    try:
        decrypt(row["token_enc"])
    except invalid:
        return None
    if row["audience"] != "public":
        session = auth._live(request.cookies.get(auth.COOKIE), renew=False)
        if not folder_link_audience(row, session, confirmed):
            return None
    return row


def folder_download_check(db, request, lid, item, choice, status, callbacks):
    live, select = callbacks
    current = live(request, lid=lid, **({"streaming": True} if status is None else {}))
    if select(current, item) != choice:
        return False
    return status is None or project_link_charge(db, lid, status, current["remaining"])
