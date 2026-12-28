"""Совместимость окна модели, памяти и поиска в документах с эталоном."""
from types import SimpleNamespace as Record

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    expected = getattr(reference, name)(*args)
    result = getattr(core, name)(*args)
    assert result == expected, name
    return result


def test_window_fallback_cache_and_observed_ratio():
    for listed in (None, 1024):
        for manual in (None, 800):
            for rotating in (False, True):
                for known in (None, (None,), (1024,), (4096,)):
                    same("chat_window_result", manual, 512, listed, False, rotating, known)
    for ratio in (None, (None, .1), ((3.1,), .2)):
        same("chat_fact_write", 1, "m", 100, 4, ratio)
    for api in (core, reference):
        cache = {1: (1, {})}
        assert api.chat_window_store(cache, 2, "m", None, False, 1, None) == (False, None)
        assert cache == {1: (1, {})}
        assert api.chat_window_store(cache, 2, "m", {"m": 10}, True, 1, lambda: 5) == (True, 10)
        assert cache == {2: (5, {"m": 10})}


def test_memory_scope_and_unreadable_values():
    for pid in (None, "p"):
        for op in ("list", "ids", "enabled", "count"):
            same("chat_memory_query", 2, pid, op)
        for entry in (None, (b"secret", 3)):
            same("chat_memory_write", 2, pid, "i", entry)
    rows = [dict(id="a", created=1, text_enc="2"), dict(id="b", created=2, text_enc="x")]
    assert same("chat_memory_items", rows, int, (ValueError,), "hidden")[-1]["text"] == "hidden"
    for api in (core, reference):
        with pytest.raises(ValueError):
            api.chat_memory_items(rows, int, (TypeError,), "")


def test_attachment_ownership_and_internal_only_vectors():
    conn = Record(routed=False, proxied=True)
    for protected in (False, True):
        for trusted in (False, True):
            same("knowledge_source_ready", conn, protected, lambda c: False, lambda c: trusted)
            same("knowledge_vector_access", conn, protected, lambda: ({}, conn), lambda c: trusted)
            row = dict(id="d", user_id=1, media_id="m", attachment_id="a", protected_used=protected, kb_id=None)
            same("knowledge_private", row, lambda a: False, lambda uid, mid: protected)
            same("knowledge_linked", [row])
            assert same("knowledge_chunk_query", 2, "c", row, 1, None) is None
            same("knowledge_chunk_query", 1, "c", row, 1, None)
            same("knowledge_chunk_query", 2, "c", dict(row, kb_id="k"), 1, lambda uid, ids: trusted)


def test_knowledge_document_and_rank_bindings():
    for original in (None, (b"x", b"y", 1)):
        same("knowledge_document_writes", "d", "p", 1, "doc", "🙂текст", 2, original)
    same("knowledge_quota_query", 1)
    same("knowledge_intro_query", {"x": "name", "y": "two"})
    for words, similar in (([], []), ([5, 6, 8], [6, 5, 8]), ([9, 3], [3])):
        same("knowledge_ranked_query", words, similar, 60, 2)
    same("knowledge_deadline", [{"key": "x"}], "y")
    same("knowledge_verify_bases", 2, [{"id": "k"}], lambda uid, ids: ids)
