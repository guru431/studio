"""План файлов WebDAV, проверка ограничений и параметры потокового ZIP."""
import re
from datetime import datetime
from urllib.parse import urlsplit

from .reference_webdav import disk_child


def disk_export(batch, root):
    base = root.rpartition("/")[0]
    items = [{"path": item["path"].removeprefix(base + "/" if base else ""),
              "id": key if item["size"] is not None else None, "size": item["size"]}
             for key, item in batch.items()]
    items.sort(key=lambda i: (i["path"].count("/"), i["id"] is not None, i["path"]))
    return items


def disk_failure(status):
    if status in (401, 403):
        return (403, "yandex_disk_refused", "Яндекс Диск отказал в доступе. Проверьте пароль приложения, тариф и права на папку")
    if status == 404:
        return (404, "yandex_disk_missing", "Папка на Яндекс Диске не найдена")
    if status in (405, 409, 412):
        return (409, "yandex_disk_conflict", "Имя уже занято или папка назначения изменилась")
    if status == 413:
        return (413, "yandex_disk_size", "Файл слишком большой для загрузки на Яндекс Диск")
    if status == 507:
        return (507, "yandex_disk_quota", "На Яндекс Диске недостаточно места")
    return (502, "yandex_disk_upstream", "Яндекс Диск не выполнил запрос")


def disk_link(value, hosts):
    try:
        link = urlsplit(value)
    except ValueError:
        return None
    if (link.scheme not in {"http", "https"} or link.netloc.lower() not in hosts
            or not re.fullmatch(r"/(?:d|i)/[^/\s]+/?", link.path)):
        return None
    return link._replace(scheme="https").geturl()


def disk_upload_length(length, limit):
    if length is None:
        return None
    if not re.fullmatch(r"[0-9]{1,20}", length):
        raise ValueError("input")
    if int(length) > limit:
        raise ValueError("size")
    return int(length)


def disk_selection(parent, items, path_max):
    paths = [(disk_child(parent, item.path, path_max), item.folder) for item in items]
    if any(parts is None for parts, _ in paths):
        raise ValueError("path")
    if len({parts for parts, _ in paths}) != len(paths):
        raise ValueError("input")
    return paths


class DiskArchive:
    """Обход в глубину. Вызывающая сторона читает только запрошенную папку."""

    def __init__(self, items, listing, base_depth, max_items, max_depth, max_bytes, path_max):
        sizes = {item["name"]: item["size"] for item in listing}
        self.pending = [(parts, folder, sizes.get(parts[-1])) for parts, folder in reversed(items)]
        self.plan = []
        self.remaining = max_bytes
        self.max_items = max_items
        self.max_depth = base_depth + max_depth
        self.path_max = path_max

    def next_folder(self, children):
        if children:
            if len(self.plan) + len(self.pending) + len(children) > self.max_items:
                raise ValueError("count")
            for item in reversed(children):
                parts = disk_child(self.plan[-1][0], item["name"], self.path_max)
                if parts is None:
                    raise ValueError("path")
                self.pending.append((parts, item["kind"] == "folder", item["size"]))
        while self.pending:
            parts, folder, length = self.pending.pop()
            if len(self.plan) >= self.max_items or len(parts) > self.max_depth:
                raise ValueError("count")
            self.plan.append((parts, folder))
            if folder:
                return parts
            self.remaining -= length or 0
            if self.remaining < 0:
                raise ValueError("size")
        return None


def archive_ids(media_ids, limit):
    ids = list(dict.fromkeys(media_ids))
    if 0 < len(ids) <= limit and all(re.fullmatch(r"[0-9a-f]{32}", i) for i in ids):
        return ids


def zip_time(created, zone):
    if created <= datetime(1980, 1, 1, tzinfo=zone).timestamp():
        return 0, 33
    if created >= datetime(2108, 1, 1, tzinfo=zone).timestamp():
        return (23 << 11) | (59 << 5) | 29, (127 << 9) | (12 << 5) | 31
    t = datetime.fromtimestamp(created, zone)
    return (t.hour << 11 | t.minute << 5 | t.second // 2,
            (t.year - 1980) << 9 | t.month << 5 | t.day)
