"""Представление учёток и состояние потоковых загрузок WebDAV."""
import json
import re

from .reference_webdav import disk_url


def disk_login(login, password):
    bad = re.compile(r'[\x00-\x1f\x7f\\\ud800-\udfff]')
    login = login.strip()
    if (login and ":" not in login and not any(c.isspace() for c in login)
            and not bad.search(login) and password.strip() and not bad.search(password)):
        return login


def disk_accounts(rows, credentials, connection_id, media):
    result = []
    for row in rows:
        saved = credentials(row["secret_enc"])
        if saved is not None:
            item = {"id": row["id"], "login": saved.login}
            if media:
                item["connection"] = connection_id(row["secret_enc"])
            result.append(item)
    return result


def disk_duplicate(accounts, account_id, login):
    return any(item["id"] != account_id and item["login"].casefold() == login.casefold() for item in accounts)


def disk_settings(items, upload_max):
    if upload_max is None:
        return {"login": items[0]["login"] if items else "", "configured": bool(items), "accounts": items}
    return {"configured": bool(items), "connection": items[0]["connection"] if items else "",
            "accounts": items, "upload_max": upload_max}


def disk_destination(parts, target, folder):
    if target == parts or folder and target[:len(parts)] == parts:
        return None
    return {"Destination": disk_url(target, folder), "Overwrite": "F"}


class DiskDownload:
    def __init__(self, created, uid, account, connection, items):
        self.created = created
        self.uid = uid
        self.account = account
        self.connection = connection
        self.items = items
        self.status = "ready"
        self.error = ""
        self.touched = None

    def expired(self, now, ttl, status=False):
        since = self.touched if status and self.touched is not None else self.created
        return now - since > ttl

    def begin(self, now):
        single = len(self.items) == 1 and not self.items[0][1]
        name = self.items[0][0][-1] if single else "yandex-disk.zip"
        self.status, self.error = "streaming", ""
        self.touched = now
        return single, name

    def finish(self, now):
        self.touched = now
        if self.status == "streaming":
            self.status, self.error = "error", "Скачивание прервано"

    def response(self):
        return {"state": self.status, "message": self.error}


def disk_issue(downloads, token, download, ttl, keep):
    for key, held in list(downloads.items()):
        if held.expired(download.created, ttl, status=True):
            del downloads[key]
    downloads[token] = download
    for old in [key for key, held in downloads.items() if held.uid == download.uid][:-keep]:
        del downloads[old]


class DiskZipBuffer:
    def __init__(self):
        self.data = bytearray()

    def write(self, data):
        self.data.extend(data)
        return len(data)

    def flush(self):
        pass

    def take(self):
        data = bytes(self.data)
        self.data.clear()
        return data


def disk_upload_event(sent, size, error):
    if error is not None:
        return f"event: error\ndata: {json.dumps(error)}\n\n"
    if sent is None:
        return "event: done\ndata: 100\n\n"
    return f"event: progress\ndata: {min(99, sent * 100 // max(1, size))}\n\n"
