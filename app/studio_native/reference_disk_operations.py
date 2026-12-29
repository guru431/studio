"""Ограничения передачи данных WebDAV и согласование выдачи с состоянием подключения."""
from .reference_disk_archive import disk_selection
from .reference_disk_requests import disk_assert_item, disk_check_status
from .reference_disk_resources import disk_collections, disk_download_headers, disk_put_headers
from .reference_disk_transfers import disk_issue
from .reference_disk_wire import disk_archive_error, disk_archive_needed, disk_upload_slot


def disk_action_request(body, status, tree, parts, access, url, error):
    request, row, check = access
    disk_assert_item(status, tree, parts, body.folder, error)
    check(request, row)
    return body.action.upper(), url(parts, folder=body.folder)


def disk_download_items(parent, items, path_max, fail):
    try:
        selected = disk_selection(parent, items, path_max)
    except ValueError as exc:
        fail(*disk_archive_error(exc, True))
        raise
    return selected, disk_archive_needed(selected)


def disk_next_folder(plan, children, fail):
    try:
        return plan.next_folder(children)
    except ValueError as exc:
        fail(*disk_archive_error(exc, False))
        raise


def disk_store_download(downloads, uid, row, items, now, actions, limits):
    issue, token_urlsafe, connection = actions
    token = token_urlsafe(18)
    held = issue(now, uid, row["id"], connection(row["secret_enc"]), items)
    disk_issue(downloads, token, held, *limits)
    return {"id": token}


def disk_stream_plan(held, row, request, auth, now, streams):
    file, archive = streams
    items = held.items
    credentials = auth(row)
    single, name = held.begin(now())
    stream = file(request, row, credentials, items[0][0]) if single else archive(request, row, credentials, items)
    return stream, disk_download_headers(name, single)


def disk_folder_created(status, report, response, error):
    if status is not None:
        disk_check_status(status, (201,), error)
    return {"created": status is not None} if report else response(status_code=204)


def disk_move_folder(status, tree, parts, target, access, url, error):
    request, row, check = access
    disk_check_status(status, (207,), error)
    if parts not in disk_collections(tree):
        raise error(404, {"code": "yandex_disk_missing", "message": "Папка на Яндекс Диске не найдена"})
    if parts == target:
        return None
    check(request, row)
    return url(parts, folder=True), {"Destination": url(target, folder=True), "Overwrite": "F"}


def disk_stage_chunk(budget, chunk, directory, usage, fail):
    if not budget.accept(chunk):
        fail(413, "yandex_disk_size", "Файл слишком большой для загрузки на Яндекс Диск")
    if chunk and not budget.fits(usage(directory).free):
        fail(507, "yandex_disk_storage", "На сервере Studio недостаточно места для загрузки")
    return bool(chunk)


def disk_stream_chunk(request, progress, size, live, fail):
    if not live(request.state.digest, request.state.user.id, {"media"}):
        fail(423, "locked", "Раздел заблокирован")
    if progress is not None:
        progress[0] += size


def disk_begin_upload(uploads, uid, fail):
    if not disk_upload_slot(uploads, uid):
        fail(429, "yandex_disk_busy", "Дождитесь завершения текущей выгрузки на Яндекс Диск")


def disk_upload_request(request, stream, progress, size, parts, actions):
    url, chunks = actions
    path = url(parts)
    content = chunks(stream, request, progress) if size else b""
    return path, content, disk_put_headers(size)


def disk_check_library(root, fail):
    folder = root()
    if folder is None:
        fail(503, "media_worker", "Обработчик медиа на сервере недоступен")
    return folder
