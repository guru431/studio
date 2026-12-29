"""Защита вложений при распознавании, проверка источника перевода и сборка архива проекта."""
from .reference_dialog_uploads import dialog_flag_upload
from .reference_project_library import project_path_id
from .reference_project_sharing import dialog_has_children
from .reference_project_transfers import project_zip_selection
from .reference_turn import chat_layer


def dialog_layer_output(layer, reader, maximum, unlisted, no_ocr, some):
    wanted, text = chat_layer(layer, maximum)
    if not wanted:
        return text, None
    if wanted == len(layer):
        return None, no_ocr if reader is None else unlisted(reader[0])
    suffix = " — подключите «Сканы» в настройках" if reader is None else f"; {unlisted(reader[0])}"
    return None, some.format(wanted, len(layer)) + suffix


def dialog_scan_route(uid, chat, reader, protected, cleaner):
    if chat is not None:
        protected |= cleaner.dialog_routed(uid, cleaner.chat_connection(uid, chat))
    cleaner.refuse_ocr(reader[0], protected or chat is None)
    return protected


def dialog_create_scan(db, uid, context, reader, upload, ocr, cleaner):
    chat, protected = context
    att_id, media_id, name, scan = upload
    conn, model = reader
    if chat is not None and not protected and cleaner.dialog_routed(uid, cleaner.chat_connection(uid, chat)):
        dialog_flag_upload(db, att_id)
    sid = ocr.create(uid, conn, model, name, origin="chat", source_media_id=media_id, pages=scan, attachment_id=att_id)
    return {"id": sid, "pages": sum(p["state"] == "waiting" for p in scan)}


def dialog_translation_file(db, uid, pid, path, depth, checks, handlers):
    restricted, access, normalize, asset, protected = checks
    error, words = handlers
    if "translate" in restricted():
        raise error(423, "screen_locked", "студия заперта")
    access(uid, pid)
    parent = project_path_id(db, uid, pid, path, depth, normalize)
    if parent is None:
        raise error(404, "gone", "файл не найден")
    _, mid, name, _ = asset(uid, pid, parent)
    if protected(uid, mid):
        raise error(409, "protected", words)
    return parent, mid, name


def dialog_translation_verify(uid, pid, parent, mid, data, maximum, handlers):
    restricted, asset, protected, error = handlers
    if "translate" in restricted():
        raise error(423, "screen_locked", "студия заперта")
    if asset(uid, pid, parent)[1] != mid or protected(uid, mid):
        raise error(404, "gone", "файл не найден")
    if len(data) > maximum:
        raise error(413, "too_large", "файл больше 20 МиБ")


def dialog_project_archive(uid, pid, project, selection, limits, handlers, checks):
    parent, items = selection
    chat_files, maximum, length = limits
    archive, entry, rows, choose = handlers
    assets = {}
    if items:
        if parent == chat_files:
            entries = project_zip_selection(uid, pid, items, assets, (maximum, length), checks)
        else:
            entries = rows(uid, pid, assets, choose(pid, items), selected=True)
        title = project["name"]
    else:
        entries = archive(uid, pid, parent, assets)
        title = entry(pid, parent)["name"] if parent and parent != chat_files else project["name"]
    return entries, assets, title


def dialog_preserve_file(uid, row, protected, visible):
    mid = row["media_id"]
    return bool(mid and row["user_id"] == uid and not protected(uid, mid) and visible(uid, mid))


def dialog_remove_file(db, uid, pid, item, handlers):
    check, access, entry, require, trash, error = handlers
    check(uid)
    access(uid, pid, write=True)
    row = entry(pid, item)
    require(uid, row)
    if row["media_id"] is None and dialog_has_children(db, item):
        raise error(409, "not_empty", "сначала удалите содержимое папки")
    trash(uid, pid, [row])
