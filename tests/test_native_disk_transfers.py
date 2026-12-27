"""Потоковые выгрузки WebDAV, ограничение времени и изоляция настроек."""
from types import SimpleNamespace
import zipfile

from studio_native import core, reference


def same(name, *args):
    value = getattr(core, name)(*args)
    assert value == getattr(reference, name)(*args)
    return value


def test_settings_hide_secrets_and_reject_invalid_logins():
    for login, secret in ((" имя ", "test"), ("a:b", "test"), ("a b", "test"), ("a\\b", "test"),
                          ("a", " \t "), ("a", "x\x7f"), ("a", "\ud800"), ("юзер", " two words ")):
        same("disk_login", login, secret)

    def decode(blob):
        return SimpleNamespace(login="Straße", password="unused") if blob else None

    for media in (False, True):
        items = same("disk_accounts", [{"id": 1, "secret_enc": b"x"}, {"id": 2, "secret_enc": None}],
                     decode, lambda blob: "tag", media)
        assert len(items) == 1 and set(items[0]) == ({"login", "id", "connection"} if media else {"login", "id"})
        assert same("disk_duplicate", items, 2, "STRASSE")
        assert not same("disk_duplicate", items, 1, "STRASSE")
        same("disk_settings", items, 100 if media else None)
        same("disk_settings", [], 100 if media else None)
    for target in (("a",), ("a", "b"), ("ресурсы", "%", "a")):
        for folder in (True, False):
            same("disk_destination", ("a",), target, folder)


def test_archive_lifetime_and_sse():
    def run(api):
        downloads = {}
        for i, uid in enumerate((1, 2, 1, 1)):
            download = api.DiskDownload(i, uid, 13, "tag", [(("a", "b"), i % 2 == 0)])
            api.disk_issue(downloads, str(i), download, 6, 2)
        assert tuple(downloads) == ("1", "2", "3")
        assert downloads["2"].begin(3) == (False, "yandex-disk.zip")
        assert download.begin(6) == (True, "b") and download.response()["state"] == "streaming"
        assert download.expired(10, 6) and not download.expired(10, 6, status=True)
        download.finish(10)
        interrupted = download.response()
        download.begin(11)
        download.status = "done"
        download.finish(12)
        api.disk_issue(downloads, "4", api.DiskDownload(12, 2, 13, "tag", []), 6, 2)
        return tuple(downloads), interrupted, download.response(), download.touched

    assert run(core) == run(reference)
    for sent, size, error in ((0, 0, None), (21, 100, None), (500, 300, None), (None, 0, None),
                              (None, 2, {"code": "error", "message": "Сбой"})):
        same("disk_upload_event", sent, size, error)


def test_non_seekable_zip_emits_entries_then_central_directory():
    def write(api):
        buffer = api.DiskZipBuffer()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr(zipfile.ZipInfo("Папка/"), b"")
            first = buffer.take()
            with archive.open(zipfile.ZipInfo("Папка/file"), "w", force_zip64=True) as entry:
                entry.write(b"content")
                second = buffer.take()
        end = buffer.take()
        assert end.endswith(b"\0\0") and not buffer.take()
        return first, second, end

    assert write(core) == write(reference)
