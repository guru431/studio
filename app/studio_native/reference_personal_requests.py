"""Проверка прав и метаданных «Моих файлов» между чтениями HTTP."""
from .reference_download_tickets import mcp_stream_headers, personal_upload_headers
from .reference_link_delivery import file_link_slot, file_source_valid
from .reference_media_ledger import file_link_find
from .reference_personal_delivery import personal_link_target, personal_redeem_ticket, personal_take_snapshot
from .reference_personal_files import personal_entry, personal_range


def personal_post_reply(code, reply, failed):
    if code != 200:
        raise failed(code, reply)
    return reply if isinstance(reply, (dict, list)) else {}


def personal_lookup_entry(reply, name, maximum, missing):
    entry = personal_entry(reply, name, maximum)
    if entry is None:
        raise missing("Файла нет на сервере MCP")
    return entry


def personal_get_ticket(session, path, preview, kind_of, ticket, refuse):
    if not preview:
        return {"url": ticket(session, "file", path)}
    kind = kind_of(path)
    if not kind:
        raise refuse("Для этого формата нет предпросмотра", "invalid", 422)
    return {"url": ticket(session, "preview", path), "kind": kind}


def personal_ticket_session(uid, sid, encoded, limits, checks, session, failures):
    errors, missing = failures
    try:
        item, kind, value = personal_redeem_ticket(uid, sid, encoded, limits, checks)
    except errors:
        raise missing() from None
    return session(item, uid=uid), kind, value


def personal_stream_response(reply, name, inline, missing, refuse, disposition):
    outgoing = mcp_stream_headers(reply.status_code, reply.headers, None)
    if reply.status_code == 416:
        return outgoing
    if reply.status_code == 404:
        raise missing()
    if outgoing is None:
        raise refuse("Файл MCP недоступен")
    if inline is None:
        outgoing["Content-Disposition"] = disposition(name)
    return outgoing


def personal_local_entries(uid, path, after, section, order, actions):
    valid, entries, missing = actions
    if path or (after and not valid.fullmatch(after)):
        raise missing()
    return entries(uid, after, section, sort=order[0], direction=order[1])


def personal_preview_item(uid, mid, valid, files, missing):
    rows = files(uid, mid=mid, limit=1) if valid.fullmatch(mid) else []
    if not rows:
        raise missing()
    return rows[0]["download_name"]


def personal_preview_options(name, kind, preview, limits, missing):
    kind = kind or preview(name)
    if kind not in ("pdf", "text", "html", "svg", "office"):
        raise missing()
    web = kind in ("html", "svg")
    return kind, web, limits[0] if web else limits[1]


def personal_utf8_preview(content, refuse):
    try:
        return content.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise refuse("Не удалось открыть предпросмотр файла", "invalid", 422) from None


def personal_request_range(header, maximum, refuse):
    try:
        return personal_range(header, maximum)
    except ValueError as exc:
        if str(exc) == "limit":
            raise refuse("Кусок больше предела", "too_big", 413) from None
        if str(exc) == "range":
            raise refuse("Неверный Content-Range", "invalid", 422) from None
        raise refuse("Нужен Content-Range: bytes a-b/total", "invalid", 422) from None


def personal_chunk_request(path, header, headers, sizes, files, timeout, refuse):
    total, length = sizes
    if total > files["max_upload"]:
        raise refuse("Файл больше предела сервера MCP", "too_big", 413)
    outgoing = personal_upload_headers(path, header, headers)
    return outgoing, timeout + (length + (512 << 10) - 1) // (512 << 10)


def personal_reply_field(reply, key):
    value = reply.get(key)
    return {key: value if isinstance(value, str) else ""}


def personal_copy_body(body, validate):
    data = {"path": validate(body.path), "destination": validate(body.destination, root=True)}
    if body.artifact_id:
        data["artifact_id"] = body.artifact_id
    return data


def personal_link_session(row, source, plain, stamp, session, gone):
    item = source(row)
    target = personal_link_target(row, item, plain, stamp)
    if target is None:
        raise gone()
    return session(item, uid=row["user_id"]), *target


def personal_live_link(db, lid, session, now, source, gone):
    item = source(file_link_find(db, False, lid, now()))
    if not file_source_valid(item, session.stamp, session.url):
        raise gone()


def personal_open_slot(sets, lid, ip, maximum, headers, error):
    if not file_link_slot(*sets, lid, ip, maximum):
        raise error(429, {"code": "file_busy", "message": "Подождите, пока завершится скачивание"},
                    headers=headers | {"Retry-After": "2"})


def personal_snapshot_file(cache, key, temp, directory, gone):
    snapshot = personal_take_snapshot(cache, key, False)
    if snapshot is not None:
        return snapshot, True
    try:
        return temp(dir=directory), False
    except OSError:
        raise gone() from None


def personal_snapshot_chunk(digest, chunk, snapshot, directory, reserve, usage, gone):
    digest.update(chunk)
    if snapshot is None:
        return False
    if usage(directory).free < reserve + len(chunk):
        raise gone()
    return True


def personal_link_token(db, token, pattern, digest, now, gone):
    if not pattern.fullmatch(token):
        raise gone()
    return file_link_find(db, True, digest(token), now())


def personal_link_response(reply, gone):
    if reply.status_code != 200 or reply.headers.get("content-encoding", "identity") != "identity":
        raise gone()


def personal_snapshot_open(row, cached, digest, plain, session, live, gone):
    if not cached and digest != plain(row["content_digest"]):
        raise gone()
    live(row["id"], session)
