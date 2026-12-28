"""Потоковый ZIP с неизвестными размерами записей и обмен с WebDAV."""
import zipfile

from .reference_disk_transfers import DiskZipBuffer


class DiskZip:
    def __init__(self, maximum):
        self.left = maximum
        self.buffer = DiskZipBuffer()
        self.archive = zipfile.ZipFile(self.buffer, "w")
        self.entry = None

    def folder(self, name, dos):
        time, date = dos
        stamp = ((date >> 9) + 1980, (date >> 5) & 15, date & 31, time >> 11, (time >> 5) & 63, (time & 31) * 2)
        info = zipfile.ZipInfo(name, stamp)
        info.external_attr = (0o40775 << 16) | 0x10
        self.archive.writestr(info, b"")
        return self.buffer.take()

    def begin(self, name):
        self.entry = self.archive.open(name, "w", force_zip64=True)

    def push(self, data):
        if len(data) > self.left:
            return None
        self.left -= len(data)
        self.entry.write(data)
        return self.buffer.take()

    def finish(self):
        self.entry.close()
        self.entry = None
        return self.buffer.take()

    def close(self):
        complete = self.entry is None
        if self.entry is not None:
            self.entry.close()
            self.entry = None
        self.archive.close()
        return self.buffer.take() if complete else b""


def disk_connection_query(uid, account):
    if account is None:
        return "SELECT id, secret_enc FROM yandex_disk_connections WHERE user_id = ? ORDER BY id", (uid,)
    return "SELECT id, secret_enc FROM yandex_disk_connections WHERE user_id = ? AND id = ?", (uid, account)


def disk_account_write(uid, previous, encrypted):
    if previous is None:
        return "INSERT INTO yandex_disk_connections(user_id, secret_enc) VALUES (?, ?)", (uid, encrypted)
    return ("UPDATE yandex_disk_connections SET secret_enc = ? WHERE user_id = ? AND id = ?",
            (encrypted, uid, previous["id"]))


def disk_archive_error(error, selecting):
    if str(error) == "path" or isinstance(error, UnicodeEncodeError):
        return 422, "yandex_disk_path", "Недопустимое имя или путь на Яндекс Диске"
    if selecting:
        return 422, "yandex_disk_input", "Проверьте данные Яндекс Диска"
    if str(error) == "size":
        return 413, "yandex_disk_size", "Общий размер файлов архива превышает 2 ГиБ"
    return 413, "yandex_disk_size", "Слишком много файлов или уровней папок для архива"


def disk_download_error(held, detail, cancelled):
    held.status = "error"
    if cancelled:
        held.error = "Скачивание прервано"
    elif detail is not None:
        held.error = detail["message"]
    else:
        held.error = "Яндекс Диск не выполнил запрос"


def disk_upload_slot(uploads, uid):
    if uid in uploads or len(uploads) >= 8:
        return False
    uploads.add(uid)
    return True


def disk_archive_listing(items):
    return any(not folder for _, folder in items)


def disk_archive_needed(items):
    return len(items) > 1 or items[0][1]
