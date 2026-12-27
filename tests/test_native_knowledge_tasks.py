from datetime import date
import hashlib
from types import SimpleNamespace

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    result = getattr(core, name)(*args)
    assert result == getattr(reference, name)(*args), (name, args)
    return result


def test_only_exact_document_hits_are_followed():
    steps = [{"kind": "other", "hits": [{"id": "skip", "n": 2}]},
             {"kind": "knowledge", "hits": [None, {"id": "x", "n": True}, {"id": "ok", "n": 1}]}]
    for step in (-1, 0, 1, 2, 1 << 64):
        for index in (-1, 0, 1, 2, 3):
            assert same("knowledge_source", steps, step, index) == (("ok", 1) if (step, index) == (1, 2) else None)


def test_overlapping_sources_match_the_original_text_and_count():
    for text in ("А", "🌿 абвг", "мечта\nещё два", "слово слово " * 3):
        rows = same("knowledge_rows", "id", text, 6, 2)
        same("knowledge_complete", (len(text), len(rows), 1, len(rows)), 6, 2)
        record = {"name": "doc", "text": text}
        for _, n, piece in rows:
            digest = hashlib.sha256(piece.encode()).hexdigest()
            assert same("knowledge_attached", record, n, digest, 6, 2)["text"] == piece
            assert same("knowledge_attached", record, n, "0"*64, 6, 2) is None
        same("knowledge_attached", record, len(rows) + 1, "0"*64, 6, 2)
    for row in (None, (10, 0, None, None), (10, 2, 1, 3), (10, 2, 2, 2)):
        assert not same("knowledge_complete", row, 6, 2)


def test_embedding_batches_and_fallback_order():
    same("knowledge_embeds", ["x", "y", "z"], "model", 2)
    same("knowledge_vectors", [{"id": 3}, {"id": 4}], [b"a", b"b"])
    rows = [{"text": "аб", "n": 2}, {"text": "в", "n": 3}]
    same("knowledge_head", rows, "doc", "file", lambda *args: args)
    for src in (None, ({}, None), ({"rerank_model": "m"}, None)):
        for down in (True, False):
            same("knowledge_rerank", [(r, 1) for r in rows], src, {"down": down})
    same("knowledge_title", " x\nпроба\x1cтекста ")


def test_period_and_cache_eviction():
    for mode in ("mentions", "person", "connections", "meetings", "deadlines"):
        same("lookup_name", mode, " \t ")
    for lib in (core, reference):
        body = SimpleNamespace(mode="deadlines", days=2, start=None, end=None)
        assert lib.lookup_period(body, date(2026, 2, 1))
        assert (body.start, body.end) == (date(2026, 1, 2), date(2026, 2, 3))
        bases = [{"documents": [{"created": 4}]}]
        lib.lookup_uploads(bases, lambda n: n * 2)
        assert bases[0]["documents"][0]["uploaded"] == 8
        cache = {}
        lib.deadline_keys(cache, (("d", i) for i in (0, 1, 0, 2)), 2)
        assert list(cache) == [("d", 1), ("d", 2)]
