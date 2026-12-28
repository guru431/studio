"""Проверки доставки файлов MCP, счётчики скачиваний и снимки ссылок."""
import json
import re

from .reference_download_tickets import snapshot_evictions
from .reference_personal_files import personal_link_card


def file_request_headers(base, extra, value):
    headers = {**base, **extra, "Accept-Encoding": "identity"}
    if value:
        if len(value) > 64 or not re.fullmatch(r"bytes=(\d*)-(\d*)", value):
            return None
        headers["Range"] = value
    return headers


def file_source_valid(item, stamp, url):
    return bool(item["enabled"] and not item["protected"] and item["secret_enc"] == stamp and item["url"] == url)


def file_link_write(ids, stamp, fields, size, mtime, now, lifetime):
    lid, digest, uid, sid = ids
    path, name, content = fields
    return ("INSERT INTO file_links(id, token_hash, user_id, server_id, stamp, path_enc, name_enc, size,"
            " mtime, created, expires, content_digest) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (lid, digest, uid, sid, stamp, path.decode(), name.decode(), size, mtime, now, now + lifetime, content.decode()))


def file_link_cards(rows, plain, projects):
    result = [personal_link_card(row["id"], row["server_id"], row["server"], plain(row["name_enc"]),
                                 row["size"], row["created"], row["expires"]) for row in rows]
    return sorted([*result, *projects], key=lambda r: r["created"], reverse=True)


def file_link_slot(ids, ips, lid, ip, maximum):
    if lid in ids or ip in ips or len(ids) >= maximum:
        return False
    ids.add(lid)
    ips.add(ip)
    return True


def file_link_matches(entry, row):
    return entry["size"] in (None, row["size"]) and entry["mtime"] == row["mtime"]


def file_link_snapshot(cache, verified, expires, now, size, maximum, budget):
    ttl = expires - now
    if verified and ttl > 0 and size <= budget:
        return ttl, snapshot_evictions(cache, size, maximum, budget)


def file_link_open(scope, row, now, entries, item, session):
    ticket = [scope, row["id"], now]
    if isinstance(entries, dict):
        if item not in entries:
            return None
        ticket.extend((item, session() if row["audience"] != "public" else None))
    return json.dumps(ticket)


def folder_link_write(ids, body, recipients, password, now):
    lid, hashed, sealed, uid = ids
    expires = now + 3600 * body.hours
    query = ("INSERT INTO project_links(id,token_hash,token_enc,user_id,item_id,audience,recipients,password_hash,"
             " remaining,created,expires) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
             (lid, hashed, sealed, uid, body.item, body.audience, json.dumps(recipients), password, body.limit, now, expires))
    return expires, query


def folder_link_query(select, available, now, digest, lid, streaming):
    sql = select + ("" if streaming else available)
    if digest is not None:
        return sql + " AND l.token_hash=?", (now, digest)
    return sql + " AND l.id=?", (now, lid)


def folder_link_audience(row, session, confirmed):
    if not session or session[3] or not confirmed(session[0].id):
        return False
    return row["audience"] != "selected" or session[0].id in json.loads(row["recipients"])
