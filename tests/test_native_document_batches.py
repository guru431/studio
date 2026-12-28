"""Сверка группировки, порядка блоков, сохранения разметки и выборок."""
from types import SimpleNamespace

import pytest

from studio_native import core, reference
from translate_spot import Line

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def _same(function, *args):
    value = getattr(core, function)(*args)
    assert value == getattr(reference, function)(*args)
    return value


def test_spot_boxes_and_revisions():
    content = 'Вы- (1,9),(20,21) ход(3,24),(49,39) "B"\n?(1200,919),(8,555)'
    lines = _same("scan_spot_lines", content, 1000, Line)
    _same("scan_spot_groups", lines, 0.8, 1.6)
    _same("scan_saved_boxes", content, 1000)
    assert _same("scan_saved_boxes", "", 1000) == "[]"
    pages = [dict(n=5, state="done", detail="warning", recognized=None, text="word")]
    _same("scan_revision_rows", "scan", pages, {5}, (), "warning")
    _same("translation_scan_notice", "Страница 5\n\nword", {"pages": 2}, pages, "{} / {}", "{} of {}")
    _same("scan_waiting_count", pages + [{"state": "waiting"}])


def test_batch_order_and_subtitle_budget():
    batch = [dict(n=2, source="один\nдва", box='{"budget": 2}'), dict(n=6, source="три", box='{"budget": 5}')]
    _same("translation_numbered", batch, 7)
    assert _same("translation_numbered_result", batch, "[2] b\n[1] a") == [(2, "a"), (6, "b")]
    assert _same("translation_numbered_result", batch, "[1] a") is None
    _same("translation_subtitle_updates", batch, [2, 2], [{"n": 2, "text": "В настоящее время"}], "ru")
    body = SimpleNamespace(glossary=[SimpleNamespace(term=" а ", translation=" b ")], tone="formal")
    _same("translation_set_glossary", 7, body)


def test_selections_and_expiry():
    for flag in (True, False):
        _same("scan_coordinates_query", "x", "boxes IS NULL", flag)
        sql, params = _same("document_visible_query", 7, "x", "id, user_id", flag)
        assert "deleted IS NULL" in sql and params == ("x", 7)
    for ids in (["x", "б"], []):
        _same("translation_previews_query", ids)
        _same("translation_restore_query", 7, ids, "trashed_with_translation = 1")
    for omit in ("", "SELECT id FROM closed"):
        _same("document_list_filter", omit)
    for time in (None, 2, 3):
        _same("translation_expired_scan", {"state": "done", "deleted": 2}, time, ("done",), ValueError)
    for api in (core, reference):
        with pytest.raises(ValueError) as err:
            api.translation_expired_scan({"state": "working", "deleted": 2}, 3, ("done",), ValueError)
        assert err.value.args[0] == 409
