"""Выдача файлов и переходы по билетам с проверкой срока и области."""
import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    expected = getattr(reference, name)(*args)
    actual = getattr(core, name)(*args)
    assert actual == expected, name
    return actual


def invalid(name, *args):
    for api in (reference, core):
        with pytest.raises(ValueError):
            getattr(api, name)(*args)


def test_ticket_owner_service_kind_and_cutoff():
    lid = "0" * 32
    for kind in ("file", "preview", "zip"):
        fields = [7, 9, "stamp", kind, 12.5, ["x"]]
        same("personal_ticket", fields, 7, 9, 17.5, 5)
        invalid("personal_ticket", fields, 7, 9, 12., 5)
        invalid("personal_ticket", fields, 7, 9, 17.6, 5)
        invalid("personal_ticket", fields, 8, 9, 13., 5)
        invalid("personal_ticket", fields, 7, 8, 13., 5)
    fields = [7, 9, "stamp", "jobs", "file", 12., "abc", "video/mp4"]
    same("section_ticket", fields, 7, "jobs", "file", 17., 5)
    for owner, section, kind in [(8, "jobs", "file"), (7, "jobs", "preview"), (7, "video", "file")]:
        invalid("section_ticket", fields, owner, section, kind, 12., 5)
    cookie = ["read", lid, 12., "file", None]
    same("personal_cookie", cookie, "read", 16.9, 5)
    invalid("personal_cookie", cookie, "read", 17., 5)
    invalid("personal_cookie", cookie, "other", 13., 5)
    invalid("personal_cookie", ["read", "A"*32, 12.], "read", 13., 5)
    for value in (None, "/тест/文.txt", [lid, "архив"], ["../", "bad"]):
        for kind in ("file", "zip"):
            same("personal_download", kind, value)
    same("personal_upload_headers", "путь", "bytes 0-1/2", {"X-Studio-Upload-Id": "id", "Range": "ignore"})


def test_response_length_encoding_and_unknown_headers():
    for maximum in (None, 42):
        for status in (200, 206, 416, 404, 502):
            for length in ("", "0", "42", "43", "9"*10, "0"*15, "0"*16, "١", "-1", "3\n"):
                headers = {"content-length": length, "content-range": "bytes 1-2/3", "x-test": "private"}
                out = same("mcp_stream_headers", status, headers, maximum)
                if out:
                    assert "x-test" not in out
                    if status == 416:
                        assert "content-length" not in out
        assert same("mcp_stream_headers", 206, {"content-encoding": "gzip"}, maximum) is None


def test_public_file_range_and_snapshot_retention():
    for size in (0, 3, 10):
        for spec in ("", "bytes=0-1", "bytes=-5", "bytes=9-10", "bytes=10-", "bytes=-", "bad"):
            same("personal_link_range", spec, size, {"Cache-Control": "no-store"}, "attachment")
    cache = {k: (None, k*5, None) for k in range(1, 5)}
    for size in (0, 1, 16, 20, 50):
        same("snapshot_evictions", cache, size, 4, 50)

    def run(api):
        previews = {1: (1., b"x"), 2: (2., b"y"), 3: (3., b"z")}
        saved = api.personal_preview_lookup(previews, 2, 1.)
        api.personal_preview_store(previews, 4, 5., b"d", 2)
        return saved, previews

    assert run(core) == run(reference)
