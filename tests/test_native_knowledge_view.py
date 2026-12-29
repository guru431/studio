"""Текст индекса, границы выборки и подготовка данных по доступным базам."""
import pytest

import knowledge
from studio_native import core


def test_settings_and_visible_fields(golden):
    previous = {"connection_id": 8, "embed_model": "one", "rerank_model": "a"}
    assert golden(core.knowledge_settings, previous, 8, " one ", "b")[1] is False
    assert golden(core.knowledge_settings, previous, 8, "two", " ")[1] is True
    assert golden(core.knowledge_settings, previous, 9, "one", None)[1] is True
    assert core.knowledge_settings(previous, None, "", "a") == (None, False)
    with pytest.raises(ValueError):
        core.knowledge_settings(None, 8, " \t ", None)
    ids = core.knowledge_visible(["b", "c", "a", "b"], [("a",), ("b",), ("z",)])
    assert ids == ['b', 'a']
    assert ids == ["b", "a"]
    row = dict(id="1", user_id=None, name="📚", state="done", chars=2, created=3, unrelated="ignored")
    docs = core.knowledge_documents([row])
    assert docs == [{'id': '1', 'name': '📚', 'chars': 2, 'state': 'done', 'created': 3}]
    assert set(docs[0]) == {"id", "name", "state", "chars", "created"}
    assert golden(core.knowledge_base, row, docs, [(3,), (9,)])["groups"] == [3, 9]
    assert "groups" not in golden(core.knowledge_base, row, docs, None)
    assert core.knowledge_pdf(["Один", "", "Три"]) == "[стр. 1]\nОдин\n\n[стр. 3]\nТри"


def test_mask_markers_follow_hidden_columns_and_inline_values(golden):
    sheet = "A [1] Имя\tPassword\nA [2] Пароль: первый\tвторой"
    text, secrets = golden(core.knowledge_mask, sheet, True)
    assert secrets == ["второй", "первый"] and text.endswith("⟦•••• 2⟧\t⟦•••• 1⟧")
    for line in ["PASSWORD: x\nпароль =z", "xpassword: x password=y", "_ПАРОЛЬ:нет", "paſſword :  ✨",
                 "И\u0306пароль:да\tпароль:\tда", "password:\t  \r\nпароль: \n", "password:\t\t\n", "пароль:"]:
        golden(core.knowledge_mask, line, False)


def test_partial_results_keep_rank_and_check_visibility_after_recent_limit(golden):
    docs = {"i": "Файл <1>", "j": "Файл &2"}
    rows = [dict(id=4, doc_id="i", n=4, text="Б"), dict(id=1, doc_id="j", n=3, text="А"),
            dict(id=7, doc_id="j", n=2, text="В")]
    items = golden(core.knowledge_candidates, {7: 0.6, 9: 0.5, 1: 0.4, 4: 0.3}, rows)
    assert [r["id"] for r, _ in items] == [7, 1, 4]
    hits = golden(core.knowledge_hits, items, [-0.0, 0.0, 0.9], docs, 3, knowledge.Hit)
    assert [h.n for h in hits] == [4, 2, 3]
    assert len(golden(core.knowledge_hits, items, None, docs, 2, knowledge.Hit)) == 2
    dates = {"i": "2025-01-02", "j": "2025-01-03"}
    assert not golden(core.knowledge_subset, hits, dates, 2, {"i": 1})
    assert core.knowledge_subset(hits, dates, None, {"i": 1}) == hits[:1]
    assert "&amp;2" in golden(core.knowledge_snippets, hits, False, True)
    assert golden(core.knowledge_snippets, hits, True, False).startswith("[кусок 2]")
    assert core.knowledge_snippets([], False, True) == ""
