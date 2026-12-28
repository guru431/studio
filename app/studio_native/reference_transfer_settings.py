"""Записи подключений Диска и параметры сетевого посредника."""
from .reference_broker_policy import broker_proxy_config
from .reference_broker_session import media_cookie_query
from .reference_digests import sha256_hex
from .reference_disk_archive import disk_upload_length
from .reference_disk_resources import disk_account, disk_download_token, disk_upload_path
from .reference_disk_transfers import disk_destination, disk_duplicate
from .reference_disk_wire import disk_account_write
from .reference_media_broker import download_cookies, proxy_address


def disk_commit(db, uid, previous, saved, accounts, credentials, encrypt):
    account_id = previous["id"] if previous is not None else None
    if disk_duplicate(accounts, account_id, saved.login):
        return None
    if previous is None or credentials(previous["secret_enc"]) != saved:
        encrypted = encrypt(saved.model_dump_json())
        written = db.execute(*disk_account_write(uid, previous, encrypted))
        if previous is None:
            account_id = written.lastrowid
    return {"id": account_id, "login": saved.login, "configured": True}


def disk_select(rows, fingerprint, authorize, changed, fail):
    if not rows:
        fail(409, "yandex_disk_settings", "Укажите логин и пароль приложения в настройках учётки")
    row = disk_account(rows, fingerprint)
    if row is None:
        changed()
    return row, authorize(row)


def disk_download_source(downloads, token, uid, now, lifetime, status, callbacks):
    account, changed, fail = callbacks
    held = disk_download_token(downloads, token, uid, now, lifetime, status)
    if held is None:
        fail(404, "not_found", "Файл не найден")
    row = account(uid, held.account)
    if sha256_hex(row["secret_enc"]) != held.connection:
        changed()
    return held, row


def disk_transfer_headers(body, parts, parent, child, fail):
    if body.action == "delete":
        return {}
    target = child(parent(body.destination), parts[-1])
    headers = disk_destination(parts, target, body.folder)
    if headers is None:
        fail(409, "yandex_disk_conflict", "Проверьте папку назначения и совпадения имён")
    return headers


def disk_upload_fields(headers, max_path, limit, fail):
    parts = disk_upload_path(headers.get("x-studio-filename", ""), max_path)
    if parts is None:
        fail(422, "yandex_disk_path", "Недопустимое имя или путь на Яндекс Диске")
    try:
        length = disk_upload_length(headers.get("content-length"), limit)
    except ValueError as exc:
        if str(exc) == "size":
            fail(413, "yandex_disk_size", "Файл слишком большой для загрузки на Яндекс Диск")
        fail(422, "yandex_disk_input", "Проверьте данные Яндекс Диска")
    return parts, length


def media_proxy_setting(db, key, environment, unseal, proxy):
    row = db.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return broker_proxy_config(row, environment, unseal, proxy)


def media_saved_proxy(db, uid):
    row = db.execute("SELECT media_download_proxy_enc FROM users WHERE id = ?", (uid,)).fetchone()
    return row["media_download_proxy_enc"] if row is not None else None


def media_save_proxy(db, uid, key, url, encrypt):
    if key is not None:
        db.execute("INSERT INTO settings(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                   (key, encrypt(url)))
    else:
        db.execute("UPDATE users SET media_download_proxy_enc = ? WHERE id = ?", (encrypt(url) if url else None, uid))
    return proxy_address(url)


def media_read_cookies(db, uid, unseal):
    row = db.execute(*media_cookie_query(uid, "read")).fetchone()
    return unseal(row[0]) if row else ""


def media_save_cookies(db, uid, data, encrypt):
    value = download_cookies(data)
    if not value:
        return False
    db.execute(*media_cookie_query(uid, "save", encrypt(value)))
    return True
