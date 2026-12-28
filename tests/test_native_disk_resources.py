"""Лимиты передачи и проверка многостатусного ответа WebDAV."""
from xml.etree import ElementTree as XML

from studio_native import core, reference


def same(fn, *args):
    actual = getattr(core, fn)(*args)
    assert actual == getattr(reference, fn)(*args)
    return actual


def test_transfer_limits_without_partial_accounting():
    for lib in (core, reference):
        budget = lib.TransferBudget(5, 2)
        assert budget.accept(b"abc") and budget.size == 3 and budget.fits(5) and not budget.fits(4)
        assert not budget.accept(b"def") and budget.size == 3
        assert budget.accept(b"de") and budget.size == 5
        assert budget.accept(b"") and not budget.accept(b"f")
        assert not lib.TransferBudget(-1).accept(b"")


def test_upload_path_bytes_and_archive_names():
    for encoded in ("a/b%20c", "%D0%90%2F%C3%A5", "%ff", "x%2F../b", "x%5cf", "a" * 256, "%"):
        same("disk_upload_path", encoded, 512)
    items = [(("parent", "x"), True), (("parent", "x", "z"), False)]
    names = same("disk_archive_names", items)
    assert [row[-1] for row in names] == ["x/", "x/z"]
    for single in (True, False):
        same("disk_download_headers", "имя файла.txt", single)
        same("disk_resource_properties", ("a#b",), single, int(single), b"details", b"basic")
    same("disk_put_headers", 0)


def test_check_root_folder_file_and_public_url():
    tree = XML.fromstring("""<multistatus xmlns="DAV:">
        <response><href>/</href><propstat><status>HTTP/1.1 200 OK</status><prop>
            <resourcetype><collection/></resourcetype></prop></propstat></response>
        <response><href>/file</href><propstat><status>HTTP/1.1 200 OK</status><prop>
            <resourcetype/><link>https://disk.example/d/ab_1</link></prop></propstat></response>
        </multistatus>""")
    for status in (200, 207, 401, 403, 404, 502):
        same("disk_root_error", status, tree)
    assert same("disk_collections", tree) == [()]
    assert same("disk_folder", tree, ())["items"][0]["kind"] == "file"
    for path in (("file",), ("missing",), ()):
        same("disk_folder", tree, path)
        same("disk_matches", tree, path, False)
        same("disk_public", tree, path, "{DAV:}link", {"disk.example"})


def test_download_owner_expiry_and_account_identity():
    rows = [{"secret_enc": b"data"}, {"secret_enc": b"different"}]
    assert same("disk_account", rows, reference.sha256_hex(b"data")) is rows[0]
    for lib in (core, reference):
        held = lib.DiskDownload(2., 1, 2, "c", [(("f",), False)])
        tokens = {"token": held}
        held.begin(4.)
        assert lib.disk_download_token(tokens, "token", 1, 5., 2., True) is held
        assert lib.disk_download_token(tokens, "token", 1, 5., 2., False) is None
        assert lib.disk_download_token(tokens, "token", 2, 5., 2., True) is None
