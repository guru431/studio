"""Сверка группировки, порядка блоков, сохранения разметки и выборок."""
from types import SimpleNamespace

import pytest

from studio_native import core
from translate_spot import Line


def test_spot_boxes_and_revisions(golden):
    content = 'Вы- (1,9),(20,21) ход(3,24),(49,39) "B"\n?(1200,919),(8,555)'
    lines = golden(core.scan_spot_lines, content, 1000, Line)
    golden(core.scan_spot_groups, lines, 0.8, 1.6)
    golden(core.scan_saved_boxes, content, 1000)
    assert core.scan_saved_boxes("", 1000) == "[]"
    pages = [dict(n=5, state="done", detail="warning", recognized=None, text="word")]
    golden(core.scan_revision_rows, "scan", pages, {5}, (), "warning")
    assert core.translation_scan_notice("Страница 5\n\nword", {"pages": 2}, pages, "{} / {}", "{} of {}") == '1 / 2'
    assert core.scan_waiting_count(pages + [{"state": "waiting"}]) == 1


def test_batch_order_and_subtitle_budget(golden):
    batch = [dict(n=2, source="один\nдва", box='{"budget": 2}'), dict(n=6, source="три", box='{"budget": 5}')]
    assert core.translation_numbered(batch, 7) == (2, 6, 'перевожу · 2–6 из 7', '[1] один два\n[2] три')
    assert core.translation_numbered_result(batch, "[2] b\n[1] a") == [(2, "a"), (6, "b")]
    assert core.translation_numbered_result(batch, "[1] a") is None
    golden(core.translation_subtitle_updates, batch, [2, 2], [{"n": 2, "text": "В настоящее время"}], "ru")
    body = SimpleNamespace(glossary=[SimpleNamespace(term=" а ", translation=" b ")], tone="formal")
    golden(core.translation_set_glossary, 7, body)


def test_selections_and_expiry(golden):
    for flag in (True, False):
        golden(core.scan_coordinates_query, "x", "boxes IS NULL", flag)
        sql, params = golden(core.document_visible_query, 7, "x", "id, user_id", flag)
        assert "deleted IS NULL" in sql and params == ("x", 7)
    for ids in (["x", "б"], []):
        golden(core.translation_previews_query, ids)
        golden(core.translation_restore_query, 7, ids, "trashed_with_translation = 1")
    for omit in ("", "SELECT id FROM closed"):
        golden(core.document_list_filter, omit)
    for time in (None, 2, 3):
        golden(core.translation_expired_scan, {"state": "done", "deleted": 2}, time, ("done",), ValueError)
    with pytest.raises(ValueError) as err:
        core.translation_expired_scan({"state": "working", "deleted": 2}, 3, ("done",), ValueError)
    assert err.value.args[0] == 409
