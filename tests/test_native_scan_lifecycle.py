"""Очередь OCR, подготовка страниц и действия при отмене."""
from types import SimpleNamespace

from studio_native import core


def test_scan_selection_and_layers(golden):
    words = ("broken", "long")
    golden(core.scan_document_plan, [("текст", False), ("", True)], 1, 10, words, ValueError)
    for pages in ([], [("длинный", False)], [("", True)] * 2):
        golden(core.scan_document_plan, pages, 1, 4, words, ValueError)
    page = dict(n=3, state="done", detail="warning", text="a"*2000, media_id="m", recognized=None, boxes=None)
    golden(core.scan_excerpt, [page], True, 1100)
    for source in (False, True):
        for row in (page, dict(page, state="failed", media_id=None)):
            golden.check("render_page", core.scan_render_page(row, source, (1000, 50, 25, 9)))
    assert core.document_model({"x-studio-model-encoded": "m%3A1"}) == 'm:1'
    assert core.scan_header({"first-page": "2"}, "first-page", ValueError) == 2
    golden(core.scan_header, {"first-page": "1!"}, "first-page", ValueError)
    files = [("a", b"raw")]
    golden(core.scan_file_pages, "photos", files, None, None, lambda b: "PNG", ValueError, words)
    assert core.scan_file_pages("pdf", files, lambda n: list(range(n)), len, None, ValueError, words) == ([0, 1, 2], [])
    golden(core.scan_file_pages, "pdf", files * 2, None, None, None, ValueError, words)
    images = files.copy()
    expected = [("out", b"png")]
    assert core.scan_tiff_files(images, expected, [1], ValueError, words) == ([1], ["PNG"])
    assert images == expected


def test_lifecycle_and_release(golden):
    for translation in (False, True):
        golden(core.document_queue_limit, 8, 8, translation, ValueError)
    golden(core.scan_terminal, {"state": "working"}, ("done",), ValueError)
    golden(core.scan_editable, {"state": "failed"}, ValueError)
    golden(core.scan_editable, None, ValueError)
    active = SimpleNamespace(done=lambda: False)
    done = SimpleNamespace(done=lambda: True)
    tasks = {1: active, 2: done}
    assert core.document_pending_tasks(tasks, [done, active]) == [active, active]
    assert not golden(core.scan_runners_idle, tasks, 2, [active])
    conn = SimpleNamespace(owner_id=4, base_url="https://example.test")
    leases = {conn.base_url: conn}
    assert core.scan_leased(leases, 4)
    assert core.scan_release_answer(SimpleNamespace(status_code=409), conn, leases, lambda _: "", None)["state"] == "busy"
    assert core.scan_leased(leases, 4)
    assert core.scan_release_answer(SimpleNamespace(status_code=200), conn, leases, None, None)["state"] == "released"
    assert not leases
    job = SimpleNamespace(stage="страница", cancel=False)
    assert core.document_pause(job, (1., 1.), 4., True, 2) == ("страница", (1., 4.))
    assert job.stage_at == 1.
    assert core.document_cancel("s", job, "done", "cancel", False) is None and not job.cancel
    assert core.document_cancel("s", job, "working", "cancel", False)[1] == ("cancel", "s") and job.cancel
