"""Режим обработки, отложенная подстановка полей и результаты в памяти."""
from io import BytesIO
from xml.etree import ElementTree
from zipfile import ZipFile

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def _same(function, *args):
    value = getattr(core, function)(*args)
    assert value == getattr(reference, function)(*args)
    return value


def test_file_modes_and_embedded_program():
    for action in ("python", "pack", "slides", "write", "convert", "convert_docx", "converter", "djvu_layer"):
        _same("file_upload_count", action)
        _same("file_action_valid", action, [("x.txt", b"body")], {})
        for target in ("docx", "txt", "pdf", "xlsx", "pptx", "unknown"):
            _same("file_workflow", action, "source.TXT", {"target": target}, ((".txt", ".pdf"),))
    inputs = [("in.txt", b"abc"), ("main.py", b"\xef\xbb\xbfpass")]
    _same("isolated_python_packet", inputs, {"confirmed": True}, str)
    for api in (core, reference):
        for confirmed in (False, None, 1, "true"):
            with pytest.raises(ValueError):
                api.isolated_python_packet(inputs, {"confirmed": confirmed}, str)


def test_fill_nodes_split_fields_and_merge_is_lazy():
    for api in (core, reference):
        writer = api.TemplateWriter({"Что": "мир"}, False)
        nodes = [ElementTree.fromstring(s) for s in ("<r>Ну {{Ч</r>", "<r>то}}!</r>")]
        writer(nodes, "Ну {{Что}}!")
        assert "".join(n.text or "" for n in nodes) == "Ну мир!"
        assert writer.finish(b"doc") == b"doc"

        seen = []

        def build(template, row):
            seen.append(row["Что"])
            return template

        rows = [{"Что": "убрать/"}, {"Что": "дом"}]
        items = api.TemplateMerge(b"doc", rows, "{{Что}}", build, 6, ValueError)
        assert not seen
        assert next(items) == ("убрать_.docx", b"doc")
        assert seen == ["убрать/"]
        assert list(items) == [("дом.docx", b"doc")]
        with pytest.raises(ValueError):
            api.TemplateMerge(b"doc", rows, "", build, 5, ValueError)


def test_workbook_revision_and_subtitle_outputs():
    _same("file_markdown", "Текст", {"format": "pdf"}, 9, ValueError)
    subs = "WEBVTT\n\n00:01.000 --> 00:01.500\nHi\n\n00:01.600 --> 00:04.000\nthere"
    _same("file_subtitles", subs, ".txt", {"summary": True}, lambda files: {"items": files}, ValueError)
    _same("file_subtitles", subs, ".vtt", {}, None, ValueError)

    def members(api):
        report = api.office_workbook([["Header", "Value"], ["Код", 4]], False, 2, "Отчёт", None, 12, ValueError)
        assert api.office_tab_names(".xlsx", report, bytes) == {"sheets": ["Отчёт"]}
        changes, n, pairs = api.office_revisions("ABC", "DEF", ValueError)
        slides = api.office_presentation("# Title\n## Body\nExample", "", [], None, 256, ValueError)
        with ZipFile(BytesIO(report)) as book, ZipFile(BytesIO(changes)) as doc, ZipFile(BytesIO(slides)) as deck:
            return (book.read("xl/worksheets/sheet1.xml"), doc.read("word/document.xml"),
                    deck.read("ppt/slides/slide1.xml"), n, pairs)

    assert members(core) == members(reference)
