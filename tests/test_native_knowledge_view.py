"""Текст индекса, границы выборки и подготовка данных по доступным базам."""
import pytest

import knowledge
from studio_native import core, reference


def same(name, *args):
    expected = getattr(reference, name)(*args)
    result = getattr(core, name)(*args)
    assert result == expected
    return result


def test_settings_and_visible_fields():
    previous = {"connection_id": 8, "embed_model": "one", "rerank_model": "a"}
    assert same("knowledge_settings", previous, 8, " one ", "b")[1] is False
    assert same("knowledge_settings", previous, 8, "two", " ")[1] is True
    assert same("knowledge_settings", previous, 9, "one", None)[1] is True
    assert same("knowledge_settings", previous, None, "", "a") == (None, False)
    with pytest.raises(ValueError):
        core.knowledge_settings(None, 8, " \t ", None)
    ids = same("knowledge_visible", ["b", "c", "a", "b"], [("a",), ("b",), ("z",)])
    assert ids == ["b", "a"]
    row = dict(id="1", user_id=None, name="📚", state="done", chars=2, created=3, unrelated="ignored")
    docs = same("knowledge_documents", [row])
    assert set(docs[0]) == {"id", "name", "state", "chars", "created"}
    assert same("knowledge_base", row, docs, [(3,), (9,)])["groups"] == [3, 9]
    assert "groups" not in same("knowledge_base", row, docs, None)
    assert same("knowledge_pdf", ["Один", "", "Три"]) == "[стр. 1]\nОдин\n\n[стр. 3]\nТри"


def test_mask_markers_follow_hidden_columns_and_inline_values():
    sheet = "A [1] Имя\tPassword\nA [2] Пароль: первый\tвторой"
    text, secrets = same("knowledge_mask", sheet, True)
    assert secrets == ["второй", "первый"] and text.endswith("⟦•••• 2⟧\t⟦•••• 1⟧")
    for line in ["PASSWORD: x\nпароль =z", "xpassword: x password=y", "_ПАРОЛЬ:нет", "paſſword :  ✨",
                 "И\u0306пароль:да\tпароль:\tда", "password:\t  \r\nпароль: \n", "password:\t\t\n", "пароль:"]:
        same("knowledge_mask", line, False)


def test_partial_results_keep_rank_and_check_visibility_after_recent_limit():
    docs = {"i": "Файл <1>", "j": "Файл &2"}
    rows = [dict(id=4, doc_id="i", n=4, text="Б"), dict(id=1, doc_id="j", n=3, text="А"),
            dict(id=7, doc_id="j", n=2, text="В")]
    items = same("knowledge_candidates", {7: 0.6, 9: 0.5, 1: 0.4, 4: 0.3}, rows)
    assert [r["id"] for r, _ in items] == [7, 1, 4]
    hits = same("knowledge_hits", items, [-0.0, 0.0, 0.9], docs, 3, knowledge.Hit)
    assert [h.n for h in hits] == [4, 2, 3]
    assert len(same("knowledge_hits", items, None, docs, 2, knowledge.Hit)) == 2
    dates = {"i": "2025-01-02", "j": "2025-01-03"}
    assert not same("knowledge_subset", hits, dates, 2, {"i": 1})
    assert same("knowledge_subset", hits, dates, None, {"i": 1}) == hits[:1]
    assert "&amp;2" in same("knowledge_snippets", hits, False, True)
    assert same("knowledge_snippets", hits, True, False).startswith("[кусок 2]")
    assert same("knowledge_snippets", [], False, True) == ""
