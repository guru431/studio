"""Проверка записей WebDAV и данных перед записью или выдачей клиенту."""
from .reference_disk_archive import disk_export, disk_failure
from .reference_disk_resources import disk_folder, disk_matches, disk_public
from .reference_disk_transfers import disk_login
from .reference_disk_wire import disk_connection_query
from .reference_transfer_settings import disk_commit
from .reference_webdav import disk_child, disk_parts


def _reject(error, status, code, message):
    raise error(status, {"code": code, "message": message})


def _missing(error):
    _reject(error, 404, "yandex_disk_account_missing", "Аккаунт Яндекс Диска не найден")


def disk_member(request, group, error):
    uid = request.state.user.id
    if not group(uid, "yandex_disk"):
        _reject(error, 403, "yandex_disk_group", "Выгрузка доступна участникам группы «Яндекс диск»")
    return uid


def disk_account_rows(db, uid):
    return db.execute(*disk_connection_query(uid, None)).fetchall()


def disk_account_row(db, uid, ident, required):
    row = None if ident is None else db.execute(*disk_connection_query(uid, ident)).fetchone()
    if row is None and required is not None:
        _missing(required)
    return row


def disk_remove_account(db, uid, ident, error):
    deleted = db.execute("DELETE FROM yandex_disk_connections WHERE user_id = ? AND id = ?", (uid, ident))
    if not deleted.rowcount:
        _missing(error)


def disk_credentials(blob, decrypt, validate, invalid):
    if blob:
        try:
            return validate(decrypt(blob))
        except (invalid, ValueError):
            pass
    return None


def disk_account_auth(row, credentials, auth, error):
    saved = credentials(row["secret_enc"])
    if saved is None:
        _reject(error, 409, "yandex_disk_settings", "Укажите логин и пароль приложения в настройках учётки")
    return auth(saved.login, saved.password)


def disk_validate_payload(model, raw, invalid, error):
    try:
        return model.model_validate_json(raw)
    except invalid:
        _reject(error, 422, "yandex_disk_input", "Проверьте данные Яндекс Диска")


def disk_account_start(request, saved, ident, add, lookup, error):
    member, require, rows = lookup
    login = disk_login(saved.login, saved.password)
    if login is None:
        _reject(error, 422, "yandex_disk_input", "Проверьте логин и пароль приложения Яндекс Диска")
    saved.login = login
    uid = member(request)
    if ident is not None:
        previous = require(uid, ident)
    else:
        previous = None if add else next(iter(rows(uid)), None)
    return uid, previous


def disk_account_finish(db, uid, request, previous, saved, add, checks, lookup, store, error):
    check, recheck, member = checks
    rows, changed = lookup
    accounts, credentials, encrypt = store
    if previous is not None:
        check(request, previous)
    else:
        recheck(request)
        member(request)
        if not add and rows(uid):
            changed()
    result = disk_commit(db, uid, previous, saved, accounts(uid), credentials, encrypt)
    if result is None:
        _reject(error, 409, "yandex_disk_duplicate", "Аккаунт с таким логином уже добавлен")
    return result


def disk_path(parent, name, empty, maximum, error):
    try:
        parts = disk_parts(name, empty, maximum) if parent is None else disk_child(parent, name, maximum)
    except UnicodeEncodeError:
        parts = None
    if parts is None:
        _reject(error, 422, "yandex_disk_path", "Недопустимое имя или путь на Яндекс Диске")
    return parts


def disk_validate_connection(request, row, recheck, live, member, account, changed):
    recheck(request)
    if request.method == "GET" and not live(request.state.digest, request.state.user.id, {"media"}):
        changed()
    if account(member(request), row["id"]) != row:
        changed()


def disk_check_status(status, expected, error):
    if status not in expected:
        _reject(error, *disk_failure(status))


def disk_multistatus(data, xml, target, error):
    try:
        tree = xml.fromstring(data, parser=xml.XMLParser(target=target()))
        if tree.tag == "{DAV:}multistatus":
            return tree
    except (xml.ParseError, ValueError):
        pass
    _reject(error, 502, "yandex_disk_upstream", "Яндекс Диск не выполнил запрос")


def disk_listing(status, tree, parent, error):
    disk_check_status(status, (207,), error)
    data = disk_folder(tree, parent)
    if data is None:
        _reject(error, 404, "yandex_disk_missing", "Папка на Яндекс Диске не найдена")
    return data


def disk_assert_item(status, tree, parts, folder, error):
    disk_check_status(status, (207,), error)
    if not disk_matches(tree, parts, folder):
        _reject(error, 409, "yandex_disk_conflict", "Содержимое папки изменилось. Обновите список")


def disk_export_selection(entries, ids, library, error):
    try:
        batch = library.selected(entries, ids)
    except (KeyError, library.Conflict):
        _reject(error, 404, "not_found", "Файл не найден")
    return disk_export(batch, entries[ids[0]]["path"])


def disk_public_link(status, tree, parts, name, hosts, error):
    disk_check_status(status, (207,), error)
    code, link = disk_public(tree, parts, name, hosts)
    disk_check_status(code, (200,), error)
    if link is None:
        _reject(error, 502, "yandex_disk_public_link", "Яндекс Диск не вернул публичную ссылку")
    return {"url": link}
