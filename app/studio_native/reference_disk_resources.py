"""Сверка ответов WebDAV, ограничение потоковых записей и план скачивания."""
from urllib.parse import unquote

from .reference_digests import sha256_hex
from .reference_disk_archive import disk_failure, disk_link
from .reference_media_index import media_disposition
from .reference_webdav import dav_resources, dav_kind, dav_listing, dav_text, disk_parts, disk_url


class TransferBudget:
    """Считаем размер последнего принятого блока отдельно для проверки свободного места."""

    def __init__(self, limit, reserve=0):
        self.size = self._last = 0
        self._limit = limit
        self._reserve = reserve

    def accept(self, chunk):
        if self.size + len(chunk) > self._limit:
            return False
        self.size += len(chunk)
        self._last = len(chunk)
        return True

    def fits(self, free):
        return free >= self._reserve + self._last


def disk_account(rows, fingerprint):
    return next((row for row in rows if fingerprint == sha256_hex(row["secret_enc"])), None)


def disk_upload_path(encoded, limit):
    try:
        return disk_parts(unquote(encoded, errors="strict"), False, limit)
    except ValueError:
        return None


def disk_collections(tree):
    return [parts for parts, props in dav_resources(tree) if dav_kind(props) == "folder"]


def disk_root_error(status, tree):
    if status == 401:
        return 403, "yandex_disk_credentials", "Яндекс не принял логин или пароль приложения WebDAV"
    if status == 403:
        return 403, "yandex_disk_access", "Яндекс запретил доступ к Диску по WebDAV. Проверьте тариф Яндекс 360"
    if status != 207:
        return disk_failure(status)
    if () not in disk_collections(tree):
        return 502, "yandex_disk_upstream", "Яндекс Диск не подтвердил доступ к корневой папке"


def disk_folder(tree, parent):
    entries = dict(dav_resources(tree))
    if dav_kind(entries.get(parent, {})) == "folder":
        return dav_listing(entries, parent)


def disk_matches(tree, parts, folder):
    return dav_kind(dict(dav_resources(tree)).get(parts, {})) == ("folder" if folder else "file")


def disk_public(tree, parts, name, hosts):
    props = dict(dav_resources(tree)).get(parts, {})
    status = props.get(name, (0, None))[0]
    return status, disk_link(dav_text(props, name), hosts) if status == 200 else None


def disk_resource_properties(parts, folder, depth, details, basic):
    return disk_url(parts, folder), details if depth else basic, {"Depth": str(depth), "Content-Type": "application/xml"}


def disk_archive_names(items):
    prefix = len(items[0][0]) - 1
    return [(parts, folder, "/".join(parts[prefix:]) + ("/" if folder else "")) for parts, folder in items]


def disk_download_token(downloads, token, uid, now, ttl, status):
    held = downloads.get(token)
    if held and held.uid == uid and not held.expired(now, ttl, status=status):
        return held


def disk_download_headers(name, single):
    kind = "application/octet-stream" if single else "application/zip"
    return kind, {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
                  "Content-Disposition": media_disposition(name)}


def disk_put_headers(size):
    return {"Content-Length": str(size), "Content-Type": "application/octet-stream", "If-None-Match": "*"}
