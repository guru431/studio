"""Лимиты передачи и проверка многостатусного ответа WebDAV."""
from xml.etree import ElementTree as XML

from studio_native import core


def test_transfer_limits_without_partial_accounting():
    budget = core.TransferBudget(5, 2)
    assert budget.accept(b"abc") and budget.size == 3 and budget.fits(5) and not budget.fits(4)
    assert not budget.accept(b"def") and budget.size == 3
    assert budget.accept(b"de") and budget.size == 5
    assert budget.accept(b"") and not budget.accept(b"f")
    assert not core.TransferBudget(-1).accept(b"")


def test_upload_path_bytes_and_archive_names(golden):
    for encoded in ("a/b%20c", "%D0%90%2F%C3%A5", "%ff", "x%2F../b", "x%5cf", "a" * 256, "%"):
        golden(core.disk_upload_path, encoded, 512)
    items = [(("parent", "x"), True), (("parent", "x", "z"), False)]
    names = core.disk_archive_names(items)
    assert names == [(('parent', 'x'), True, 'x/'), (('parent', 'x', 'z'), False, 'x/z')]
    assert [row[-1] for row in names] == ["x/", "x/z"]
    for single in (True, False):
        golden(core.disk_download_headers, "имя файла.txt", single)
        golden(core.disk_resource_properties, ("a#b",), single, int(single), b"details", b"basic")
    golden(core.disk_put_headers, 0)


def test_check_root_folder_file_and_public_url(golden):
    tree = XML.fromstring("""<multistatus xmlns="DAV:">
        <response><href>/</href><propstat><status>HTTP/1.1 200 OK</status><prop>
            <resourcetype><collection/></resourcetype></prop></propstat></response>
        <response><href>/file</href><propstat><status>HTTP/1.1 200 OK</status><prop>
            <resourcetype/><link>https://disk.example/d/ab_1</link></prop></propstat></response>
        </multistatus>""")
    for status in (200, 207, 401, 403, 404, 502):
        golden(core.disk_root_error, status, tree)
    assert core.disk_collections(tree) == [()]
    assert golden(core.disk_folder, tree, ())["items"][0]["kind"] == "file"
    for path in (("file",), ("missing",), ()):
        golden(core.disk_folder, tree, path)
        golden(core.disk_matches, tree, path, False)
        golden(core.disk_public, tree, path, "{DAV:}link", {"disk.example"})


def test_download_owner_expiry_and_account_identity():
    rows = [{"secret_enc": b"data"}, {"secret_enc": b"different"}]
    import hashlib
    assert core.disk_account(rows, hashlib.sha256(b"data").hexdigest()) is rows[0]
    held = core.DiskDownload(2., 1, 2, "c", [(("f",), False)])
    tokens = {"token": held}
    held.begin(4.)
    assert core.disk_download_token(tokens, "token", 1, 5., 2., True) is held
    assert core.disk_download_token(tokens, "token", 1, 5., 2., False) is None
    assert core.disk_download_token(tokens, "token", 2, 5., 2., True) is None
