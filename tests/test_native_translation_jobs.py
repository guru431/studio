"""Проверка поведения переводов, контекста и размещения текста в PDF."""
from types import SimpleNamespace

import pytest

import translate_text
from studio_native import core


def test_normalized_fragments_and_target_languages(golden):
    assert core.translation_normalize("  и\u0306\r\n1\r2\t ") == "й\n1\n2"
    assert core.translation_name("а🙂   б\nВ", 4) == "а🙂…"
    assert core.translation_answer("~~~~ А\n", "a", "") == "~~~~ А"
    fence = chr(96)*3
    assert core.translation_answer(fence + "md\nТекст. и\u0306\n" + fence, "x", "Текст.") == "й"
    golden(core.translation_languages, translate_text.LANGS)
    for source, target in [("en", "en"), ("fr", "fr"), ("auto", "ja")]:
        golden(core.translation_target, source, target)
    pairs = [(" AI ", "ИИ"), ("straße", "улица"), ("слово", "word")]
    assert core.translation_terms(pairs, "AIM, STRASSE слова", 4) == pairs[1:2]
    golden(core.translation_glossary, pairs, "plain", 100)
    previous = {"source": "a. b.", "text": "один. два."}
    assert not golden(core.translation_context, previous, "b. c.", 50, 1)
    assert core.translation_context(previous, "c.", 50, 1) == "два."
    assert not golden(core.translation_context, None, "c.", 50, 1)


def test_partial_previews_and_translation_rows(golden):
    result = golden(core.translation_rows, "t", "Пример текста. Другой фрагмент.", None, 15)
    assert len(result) > 1
    assert core.translation_rows("t", None, None, 15) == []
    blocks = [{"source": "строка", "box": {"layout": ".srt", "cue": 1}}, {"source": "word", "box": [1, 2, 3, 4]}]
    values = golden(core.translation_rows, "t", None, blocks, 15)
    rows = [dict(n=n, translation_id=tid, source=s, sep=sep, box=box, state="done", detail=None, text="перевод")
            for tid, n, s, sep, box in values]
    assert core.translation_parts(rows, True) == blocks
    rows.extend([dict(rows[-1], source=None, text=None, state="waiting", n=3),
                 dict(rows[0], translation_id="u")])
    assert "source" not in golden(core.translation_parts, rows, False)[2]
    assert golden(core.translation_previews, rows, 100)["t"][1] == "перевод\nперевод"
    assert len(golden(core.translation_pairs, rows)) == 2


def test_mcp_translation_schema_limits(golden):
    text = "первое и второе"
    for constraint in ({}, {"enum": []}, {"const": ""}, {"pattern": "^х$"}):
        schema = {"text": {"maxLength": 8}, "instructions": {"type": "string", "default": "A", **constraint}}
        pieces, free, user = golden(core.translation_mcp, text, schema, {})
        assert len(pieces) > 1 and free == (not constraint) and user == "A"
        with pytest.raises(ValueError):
            core.translation_mcp(text, schema, {"instructions": False})
    for limit in [True, -3, 0, 100, "8", None, 10**120]:
        assert len(golden(core.translation_mcp, text, {"text": {"maxLength": limit}}, {})[0]) == 1
    args = {"instructions": "текст", "source_lang": "fr"}
    values = golden(core.translation_values, args, "слово", "ru", "de", "текст", "правила")
    assert values["instructions"] == "текст\n\nправила" and args["source_lang"] == "fr"


def test_pdf_spread_and_layout(golden):
    for right in (True, False):
        golden(core.spread_crop, (1001, 524), right)
    assert core.spread_boxes((-5, -12, 424.25, 238)) == ((214.625, 250), [(-5, -12, 209.625, 238), (209.625, -12, 424.25, 238)])
    assert golden(core.pdf_details, 600, 450, {"/Title": "📚"*501, "data": b"bin"})["metadata"] == {"/Title": "📚"*500}
    assert core.pdf_translation_scale((1800, 1000), 900) == (1.0, 1800900.0)
    with pytest.raises(ValueError):
        core.pdf_translation_scale((100, 100), 90_000_000)
    rect = (2, 3, 52, 23)
    assert golden(core.pdf_translation_rect, rect, "  много\n слов ", lambda value, *_: len(value))[-1] == "много слов"


def test_pdf_compression_skips_duplicates_and_masked_pictures():
    changes = []

    def picture(i, mask=None, size=32769, mode="RGB"):
        image = SimpleNamespace(mode=mode, copy=lambda: SimpleNamespace(thumbnail=lambda *args: changes.append(args)))
        ref = SimpleNamespace(idnum=i, get_object=lambda: mask or {})
        return SimpleNamespace(indirect_reference=ref, data=b"x"*size, image=image,
                               replace=lambda _, quality: changes.append((i, quality)))

    pages = [SimpleNamespace(compress_content_streams=lambda: changes.append("page"),
                             images=[picture(1), picture(2, {"/Mask": 0}), picture(3, size=32768)]),
             SimpleNamespace(compress_content_streams=lambda: changes.append("page"),
                             images=[picture(1), picture(4, mode="P"), picture(5, {"/SMask": 0})])]
    core.pdf_compress(pages, "ebook", "filter")
    assert changes == ["page", ((1600, 1600), "filter"), (1, 72), "page"]
