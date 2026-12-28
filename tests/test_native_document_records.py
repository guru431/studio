"""Постановка, хранение частичного результата и удаление перевода с его сканом."""
from types import SimpleNamespace
import sqlite3

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def _same(function, *args):
    value = getattr(core, function)(*args)
    assert value == getattr(reference, function)(*args)
    return value


def test_document_queue_changes():
    ident = ("id", 1, "ожидает", 3.5)
    pages = [{"state": "waiting", "n": 3, "media_id": "image"}, {"state": "layer", "n": 4, "text": "один"}]
    for conn in (None, SimpleNamespace(id=12, cleaner=True, routed=False), SimpleNamespace(id=7, cleaner=False, routed=True)):
        engine = (conn, "модель", None if conn else {"tool": "пример"})
        _same("scan_insert", ident, engine, ("имя", None, "chat", "a"), pages)
        doc = ("file", "имя", "media", "scan")
        for blocks in (None, [{"source": "page", "box": [1, 2, 3, 4]}]):
            _, (_, rows) = _same("translation_insert", ident, engine, doc, ("ru", "en"), "Привет", blocks, 120)
            _same("translation_source", "id", "Привет", rows)
        job = SimpleNamespace(id="id", stage="перевожу", conn=conn)
        for n in (1, 2):
            _same("translation_previous", job, n)
        for flag in (True, False):
            _same("document_begin", job, flag)
            _same("document_outcome", "id", "error", "сбой", 25, None, flag)
            _same("document_restart", flag)
            _same("scan_queue_query", 2, flag)
            _same("scan_attachment_update", "attachment", "я😀", flag)
    row = {"id": "id", "state": "done", "detail": "Текст", "finished": 3.5}
    _, (_, prior, _) = _same("scan_layer_start", row, "очередь")
    assert _same("scan_layer_finish", {"layer_prior": prior}, "id")[1] == ["done", "Текст", 3.5, "id"]
    _same("scan_layer_finish", None, "id")
    _same("scan_store_page", "id", 3, "done", "текст", None, "текст!")
    _same("translation_resume", "id", "queued")
    _same("translation_mcp_entry", 3, "id", {"source": "Заголовок\nТекст", "source_lang": "ru", "target_lang": "en"},
          "Translation", {"server": "test", "model": "", "created": 3}, ("done", 4), 5)
    _same("translation_save_part", "id", 2, "text", None)
    _same("translation_save_part", "id", 2, None, "stopped")


def test_only_last_translation_can_remove_its_scan():
    db = sqlite3.connect(":memory:")
    try:
        db.executescript("""
            CREATE TABLE scans(id, user_id, deleted, source_media_id, state, trashed_with_translation);
            CREATE TABLE translations(id, user_id, scan_id, deleted);
            INSERT INTO scans VALUES('scan', 1, NULL, 'media', 'done', 0);
            INSERT INTO translations VALUES('a', 1, 'scan', 5), ('b', 1, 'scan', NULL);
        """)
        row = dict(id="b", user_id=1, scan_id="scan", source_media_id="media", scan_shared=False)
        assert len(_same("translation_trash", dict(row, scan_shared=True), 5)) == 1
        for query in _same("translation_trash", row, 5):
            db.execute(*query)
        find = _same("translation_remove_scan", 1, "b", "scan")
        assert db.execute(*find).fetchone() is None
        db.execute(*_same("translation_remove", 1, "a")[0])
        assert db.execute(*find).fetchone() == ("scan", "media", "done", 5)
        assert db.execute(*_same("translation_remove_scan", 2, "b", "scan")).fetchone() is None
    finally:
        db.close()
