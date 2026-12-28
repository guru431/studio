"""Загрузка блоков, получение файла проекта и архивы."""
import re

from .reference_chat_library import project_block_action, project_chat_selection, project_upload_mode
from .reference_dialog_exports import project_block_finish
from .reference_digests import sha256_bytes
from .reference_project_assets import project_archive_chat, project_file_fields
from .reference_project_catalog import project_selection, project_upload_headers
from .reference_project_sharing import dialog_folder_match, dialog_project_media

_INVALID = "Проверьте диапазон и контрольную сумму файла"
_RETRY = "Повторите загрузку файла"


def _chat_row(uid, pid, mid, chats):
    rows = chats(uid, pid, mid=mid, limit=1) if re.fullmatch(r"[a-f0-9]{32}", mid) else []
    return rows[0] if rows else None


def project_locate_media(db, uid, pid, mid, now, folder, checks):
    readable, path, chats, visible = checks
    for row in dialog_project_media(db, pid, mid, now):
        if readable(uid, row["user_id"], mid):
            return path(pid, row)
    row = _chat_row(uid, pid, mid, chats)
    if row and visible(row["user_id"], mid):
        return {"path": f"{folder}/chat-{mid}", "label": row["download_name"]}


def project_resolve_asset(uid, pid, item, checks):
    access, chats, entry, require, readable = checks
    access(uid, pid)
    if item.startswith("chat-"):
        fields = project_file_fields(_chat_row(uid, pid, item[5:], chats), True)
    else:
        fields = project_file_fields(entry(pid, item), False)
    if fields is not None:
        author, mid, _, _ = fields
        require(author, mid)
        if readable(uid, author, mid):
            return fields


def project_new_folder(db, uid, pid, body, checks):
    check, access, folder, validate, insert = checks
    check(uid)
    access(uid, pid, write=True)
    folder(pid, body.parent, mkdir=True)
    name = validate(body.name)
    if body.reuse:
        row = dialog_folder_match(db, pid, body.parent, name.casefold())
        if row is not None:
            return {"id": row["id"]}
    return insert(uid, pid, body.parent, name)


def project_upload_start(uid, pid, headers, maximum, formats, checks):
    check, access, folder, validate, unquote, error = checks
    check(uid)
    access(uid, pid, write=True)
    parent = headers.get("x-studio-folder") or None
    folder(pid, parent)
    try:
        name = validate(unquote(headers.get("x-studio-name", ""), errors="strict"))
    except UnicodeError:
        raise error(422, "invalid", "недопустимое имя файла") from None
    info = project_upload_headers(name, headers.get("content-length", ""), headers.get("x-studio-mtime", ""),
                                  maximum, *formats)
    if info is None:
        raise error(413, "too_large", "файл больше 1 ГиБ")
    return parent, name, *info


def project_discard_upload(partial, uid, item):
    if partial.get(uid) is item:
        del partial[uid]
        item["timer"].cancel()
        if not item["busy"]:
            item["file"].close()


def project_receive_block(partial, uid, key, raw, limits, checks, callbacks):
    start, end, maximum, block = limits
    check, access, folder, error = checks
    temp, directory, current_loop, discard = callbacks
    if len(raw) != end-start+1:
        raise error(422, "upload", _INVALID)
    check(uid)
    access(uid, key[0], write=True)
    folder(key[0], key[1])
    item = partial.get(uid)
    mode = project_upload_mode(partial, uid, key, start, maximum)
    if mode == "busy":
        raise error(409, "upload", "Дождитесь окончания записи файла")
    if mode == "reject":
        raise error(409, "upload", _RETRY)
    if mode == "new":
        if item is not None:
            project_discard_upload(partial, uid, item)
        item = partial[uid] = {"key": key, "file": temp(dir=directory), "offset": 0,
                               "busy": False, "hashes": [], "timer": None}
    if item["timer"]:
        item["timer"].cancel()
    item["timer"] = current_loop().call_later(1800, discard, uid, item)
    action, digest = project_block_action(item, raw, start, block)
    if action == "retry":
        raise error(409, "upload", _RETRY)
    if action == "mismatch":
        raise error(409, "upload", _INVALID)
    if action == "append":
        item["busy"] = True
    return item, digest


def project_write_block(file, start, raw):
    file.seek(start)
    if file.write(raw) != len(raw):
        raise OSError()


def project_release_block(partial, uid, item, finished):
    item["busy"] = False
    if partial.get(uid) is not item:
        item["file"].close()
    elif finished:
        project_discard_upload(partial, uid, item)


def project_accept_block(partial, uid, item, digest, bounds, error):
    if partial.get(uid) is not item:
        raise error(409, "upload", _RETRY)
    if not project_block_finish(item, digest, *bounds):
        project_discard_upload(partial, uid, item)
        raise error(409, "upload", _INVALID)


def project_read_block(file, size, digest, error):
    block = file.read(size)
    if sha256_bytes(block) != digest:
        raise error(409, "upload", _INVALID)
    return block


def project_upload_commit(uid, pid, data, staged, checks):
    parent, name, mid, mtime = data
    check, access, folder, insert = checks
    check(uid)
    access(uid, pid, write=True)
    folder(pid, parent)
    result = insert(uid, pid, parent, name, mid, mtime=mtime)
    return {**result, "done": True, "size": staged["offset"]} if staged else result


def project_section_file(uid, pid, body, files, checks, error):
    check, access, folder, require, protected, source, insert = checks
    check(uid)
    access(uid, pid, write=True)
    folder(pid, body.parent)
    if body.section not in files.STUDIO_SECTIONS:
        raise error(422, "invalid", "неизвестный раздел")
    require(uid, body.media_id)
    rows = files.studio_files(uid, section=body.section, mid=body.media_id, limit=1)
    if not rows:
        raise error(404, "gone", "файл не найден")
    if rows[0]["protected"] or protected(uid, body.media_id):
        raise error(409, "protected", files.PROTECTED)
    return insert(uid, pid, body.parent, source(rows[0]["download_name"]), body.media_id, body.section,
                  mtime=rows[0]["created"])


def project_archive_source(assets, row, mid, directory, protected, error):
    author = row["user_id"]
    if protected(author, mid):
        raise error(409, "protected", "в архиве есть файлы с защищённым источником")
    if row["rel_path"] is None:
        raise error(409, "missing", "выбранный файл недоступен в хранилище")
    file = directory / row["rel_path"]
    assets[file] = (author, mid)
    return file


def project_zip_selection(uid, pid, ids, assets, limits, checks):
    chats, require, asset, error = checks
    selection = project_selection(ids, limits[0], True)
    if selection is None:
        raise error(422, "invalid", "неверный список файлов проекта")
    chosen = project_chat_selection(chats(uid, pid, limit=-1), selection)
    entries = []
    if chosen is None or not project_archive_chat(entries, chosen, None, limits[1], assets, require, asset):
        raise error(404, "gone", "файл или папка не найдены")
    return entries


def project_zip_entries(uid, pid, parent, assets, limits, checks):
    folder, children, archive, chats, require, asset, error = checks
    history = parent == limits[0]
    entries = []
    if not history:
        folder(pid, parent)
        entries = archive(uid, pid, assets, children(pid, parent))
    if parent is None or history:
        rows = chats(uid, pid, limit=-1)
        if not project_archive_chat(entries, rows, parent is None, limits[1], assets, require, asset):
            raise error(409, "protected", "в архиве есть файлы диалогов с защищённым источником")
    return entries


def project_zip_live(uid, pid, digest, assets, file, policy, checks):
    access, protected = checks
    if not policy.stream_live(digest, uid, {"chat"}):
        return False
    access(uid, pid)
    return file is None or not (protected(*assets[file]) or
                                policy.media_sections(*assets[file]) & policy.hidden(digest))
