"""Очередь OCR, подготовка страниц и действия при отмене."""
from types import SimpleNamespace

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def _same(function, *args):
    value = getattr(core, function)(*args)
    assert value == getattr(reference, function)(*args)
    return value


def _error(function, *args):
    with pytest.raises(ValueError) as expected:
        getattr(reference, function)(*args)
    with pytest.raises(ValueError) as actual:
        getattr(core, function)(*args)
    assert actual.value.args == expected.value.args


def test_scan_selection_and_layers():
    words = ("broken", "long")
    _same("scan_document_plan", [("текст", False), ("", True)], 1, 10, words, ValueError)
    for pages in ([], [("длинный", False)], [("", True)] * 2):
        _error("scan_document_plan", pages, 1, 4, words, ValueError)
    page = dict(n=3, state="done", detail="warning", text="a"*2000, media_id="m", recognized=None, boxes=None)
    _same("scan_excerpt", [page], True, 1100)
    for source in (False, True):
        for row in (page, dict(page, state="failed", media_id=None)):
            _same("scan_render_page", row, source, (1000, 50, 25, 9))
    _same("document_model", {"x-studio-model-encoded": "m%3A1"})
    _same("scan_header", {"first-page": "2"}, "first-page", ValueError)
    _error("scan_header", {"first-page": "1!"}, "first-page", ValueError)
    files = [("a", b"raw")]
    _same("scan_file_pages", "photos", files, None, None, lambda b: "PNG", ValueError, words)
    _same("scan_file_pages", "pdf", files, lambda n: list(range(n)), len, None, ValueError, words)
    _error("scan_file_pages", "pdf", files * 2, None, None, None, ValueError, words)
    for api in (core, reference):
        images = files.copy()
        expected = [("out", b"png")]
        assert api.scan_tiff_files(images, expected, [1], ValueError, words) == ([1], ["PNG"])
        assert images == expected


def test_lifecycle_and_release():
    for translation in (False, True):
        _error("document_queue_limit", 8, 8, translation, ValueError)
    _error("scan_terminal", {"state": "working"}, ("done",), ValueError)
    _error("scan_editable", {"state": "failed"}, ValueError)
    _error("scan_editable", None, ValueError)
    active = SimpleNamespace(done=lambda: False)
    done = SimpleNamespace(done=lambda: True)
    tasks = {1: active, 2: done}
    _same("document_pending_tasks", tasks, [done, active])
    assert not _same("scan_runners_idle", tasks, 2, [active])
    conn = SimpleNamespace(owner_id=4, base_url="https://example.test")
    for api in (core, reference):
        leases = {conn.base_url: conn}
        assert api.scan_leased(leases, 4)
        assert api.scan_release_answer(SimpleNamespace(status_code=409), conn, leases, lambda _: "", None)["state"] == "busy"
        assert api.scan_leased(leases, 4)
        assert api.scan_release_answer(SimpleNamespace(status_code=200), conn, leases, None, None)["state"] == "released"
        assert not leases
        job = SimpleNamespace(stage="страница", cancel=False)
        assert api.document_pause(job, (1., 1.), 4., True, 2) == ("страница", (1., 4.))
        assert job.stage_at == 1.
        assert api.document_cancel("s", job, "done", "cancel", False) is None and not job.cancel
        assert api.document_cancel("s", job, "working", "cancel", False)[1] == ("cancel", "s") and job.cancel
