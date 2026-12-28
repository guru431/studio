"""Контекст после обрезки, режимы MCP и выдача перевода."""
from types import SimpleNamespace

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def test_translation_pieces_repeat_and_mcp_instructions():
    def collect(module, mode):
        if mode == "cut":
            parts = module.TranslationPieces.cut("День.\n\nНочь.\n\nНочь.", "Утро.", 300, 2)
        else:
            parts = module.TranslationPieces.tool([("День.", "\n"), ("Ночь.", " "), ("Ночь.", "")],
                                                  "Утро.", mode == "instructions", 300, 2)
            assert not parts.append("\t\n")
        log = []
        while current := parts.current():
            log.append(current)
            assert parts.append(("Утро. Де\u0308нь. ", "Вечер.", "Сон.")[len(log)-1])
        with pytest.raises(ValueError, match="parts"):
            parts.append("лишний")
        return log, parts.text

    for mode in ("cut", "instructions", "plain"):
        got = collect(core, mode)
        assert got == collect(reference, mode)
        if mode == "instructions":
            assert got[0][-1][1] == "" and got[1] == "Дёнь.\nВечер. Сон."
        elif mode == "plain":
            assert all(context is None for _, context in got[0])
            assert got[1].startswith("Утро. Дёнь.")


def test_language_choice_and_tool_prompt():
    langs = {"ru": ("русский", "Russian"), "en": ("английский", "English")}
    for value in (None, 42, "It is Russian (ru)", "EN", "нет кода"):
        data = {"choices": [{"message": {"content": value}}]}
        assert core.translation_detected(data, langs) == reference.translation_detected(data, langs)
    for value in ({}, {"choices": None}, {"choices": []}, {"choices": [{"message": {}}]}):
        assert core.translation_detected(value, langs) is None
    for source in ("en", "auto"):
        for present in (False, True):
            def render(name, **args):
                return f"{name} {args['source']} {args['lang']}" if present else None

            args = (source, "ru", langs, "{source} → {target}", render, "инструкции")
            assert core.translation_prompt(*args) == reference.translation_prompt(*args)
        row = dict(source_lang=source, source="Страница 1\n\nПривет", scan_id="scan", detected_lang=None, result_lang=None)
        for connected in (False, True):
            assert core.translation_direction(row, "auto", connected) == reference.translation_direction(row, "auto", connected)
    assert core.translation_direction(row, "auto", True) == ("auto", "Привет")


def test_translation_layout_and_rtl_export():
    row = dict(source_lang="auto", detected_lang=None, target_lang="ar", result_lang=None, has_layout=True,
               scan_id=None, source_media_id="f", state="done", kind="file", connection_id=27)
    for fmt in ("bilingual", "layout", "txt", "bilingual_srt"):
        args = (row, "запись", fmt, ".srt", "auto", {"ar"})
        assert core.translation_export(*args) == reference.translation_export(*args)
    assert core.translation_export(row, "имя", "bilingual", "", "auto", {"ar"}) == (
        "имя.und-ar.docx", False, (False, True))
    for module in (core, reference):
        with pytest.raises(ValueError) as error:
            module.translation_export(row, "a", "bilingual_srt", ".pdf", "auto", set())
        assert error.value.args == (422, "ожидаются субтитры SRT")
        assert module.translation_layout("file", False, ".xlsm", False)
        assert not module.translation_layout("file", True, ".docx", True)
        assert module.translation_detail(row, {}, [], SimpleNamespace(live="скрыто"))["live"] == ""
        assert module.translation_preview_ids([row, dict(row, kind="photo", id=2)]) == [2]
        assert module.translation_text_input(" е\u0308\r\nд ", 3) == "ё\nд"
        for text, code in (("  ", "empty"), ("1234", "too_long")):
            with pytest.raises(ValueError, match=code):
                module.translation_text_input(text, 3)
        rows = [SimpleNamespace(term=" a ", translation=" б "), SimpleNamespace(term="", translation="")]
        assert module.translation_glossary_rows(1, rows) == [(1, 1, "a", "б")]
        assert module.translation_preferences([vars(rows[0])], ("plain",)) == (((" a ", " б "),), "plain")
    args = ("До-(2,1),(20,21)м(2,23),(24,40)", 1000, .8, 1.6)
    assert core.translation_blocks(*args) == reference.translation_blocks(*args)
