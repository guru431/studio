"""Подготовка локальных операций и раздельная авторизация запросов каталога."""
import json
from types import SimpleNamespace

import pytest

import documents
from studio_native import core


def test_catalogue_metadata_cookie_does_not_follow_the_download():
    def recall(uid, code):
        assert (uid, code) == (7, "saved")
        return [{"source": "zlib", "_file": "/book/3/abc", "format": "pdf",
                 "url": "https://books.example.test/book/3/abc"}]

    book = core.CatalogueDownload(7, "saved", 1, recall, {"pdf"}, lambda _: "https://books.example.test",
                                  lambda uid: f"account-{uid}")
    path, options = book.step(None, None, 1024)
    assert (path, options) == ("/eapi/book/3/abc/file", {"cookie": "account-7"})
    link = b'{"success":1,"file":{"downloadLink":"/file"}}'
    path, options = book.step(link, lambda source, href: f"{source}{href}", 1024)
    assert (path, options) == ("zlib/file", {"download": True, "limit": 1024})
    assert book.step(b"%PDF-1.6", None, 1024) is None
    assert book.checked(b"%PDF-1.6", None) == ("pdf", b"%PDF-1.6")
    with pytest.raises(ValueError):
        book.checked(b"not a book", None)


def test_face_polling_rechecks_names_and_bounds_retries():
    job = core.FaceSample([("src", b"a"), ("dst", b"b")], {}, lambda: SimpleNamespace(hex="sample"),
                          lambda *_: {"graph": True}, bytes)
    for reply, name in [(None, "source"), ({"name": "studio-sample-source.png"}, "target")]:
        path, options, pause = job.step(reply)
        assert path == "/upload/image" and not pause
        assert options["files"]["image"][0] == f"studio-sample-{name}.png"
    assert job.step({"name": "studio-sample-target.png"})[0] == "/prompt"
    assert job.step({"prompt_id": "job"}) == ("/history/job", {}, False)
    for _ in range(89):
        assert job.step({}) == ("/history/job", {}, True)
    with pytest.raises(TimeoutError):
        job.step({})


def test_python_input_is_only_in_stdin_and_parent_secrets_are_excluded():
    source = [("main.py", b"print('private')")]
    opts = {"confirmed": True, "timeout": 12}
    env = {"HOME": "home", "STUDIO_PYTHON_IMAGE": "image", "PRIVATE": "value"}
    argv, payload, deadline, allowed = core.isolated_python_job(
        source, opts, documents.clean_name, env, lambda *args: args)
    assert argv[0] == "image" and argv[1].startswith("studio-file-") and argv[2] == 12
    assert deadline == 27 and allowed == {"HOME": "home"}
    assert json.loads(payload) == {"code": "print('private')", "files": []}
    with pytest.raises(ValueError):
        core.isolated_python_job(source, {}, documents.clean_name, env, lambda *args: pytest.fail("unconfirmed"))
