from types import SimpleNamespace

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    result = getattr(core, name)(*args)
    assert result == getattr(reference, name)(*args), (name, args)
    return result


def test_office_protocol_bounds_and_minimal_environment():
    pairs = [(".docx", ".pdf"), (".xls", ".xlsx")]
    for size in (0, 1, 200, 201):
        header = same("office_request", ".xls", ".xlsx", size, pairs, 200)
        if header is not None:
            assert same("office_header", header, 2, 200) == (1, size)
            assert same("office_header", header, 1, 200) is None
            same("office_size", header[4:], 100)
    for data in (b"", b"bad", b"%PDF-1.6", bytes(8)):
        same("office_header", data, 1, 200)
        same("office_size", data, 1)
        same("office_result", data, ".pdf", 8)
    env = same("document_environment", "path", "temp", {"TEMP": "tmp", "unrelated": "omit"})
    assert "unrelated" not in env
    same("office_environment", "path", "temp")


def test_pdf_parts_and_form_names():
    for operation in ("merge", "png"):
        for count in range(3):
            same("pdf_inputs", operation, count)
    same("pdf_png_names", "часть", [0, 12, 1])
    same("pdf_crops", SimpleNamespace(get_text_bounded=lambda *box: box), [(1, 2, 3, 4), (5, 6, 7, 8)])
    for lib in (core, reference):
        event = []
        writer = SimpleNamespace(append=lambda doc: event.append("add"))
        readers = [SimpleNamespace(get_fields=lambda: {}), SimpleNamespace(get_fields=lambda: {"k": 1},
                                                                          add_form_topname=event.append)]
        lib.pdf_merge(writer, readers)
        assert event == ["add", "document2", "add"]


def test_chart_and_slide_contents_agree():
    from openpyxl import Workbook
    from openpyxl.chart import LineChart, Reference
    from pptx import Presentation
    from pptx.util import Inches, Pt
    results = []
    for lib in (core, reference):
        book, deck = Workbook(), Presentation()
        tab = book.active
        for row in [["x", "value"], ["А", 1], ["Б", 2]]:
            tab.append(row)
        lib.sheet_conditions(book, [("условие", 3)])
        lib.sheet_chart(tab, LineChart(), Reference, (2, 3, "D4"), 2)
        slide = lib.slide_content(deck, (False, "Title", "Примечание", [(0, "A"), (1, "B")], "a"), Inches, Pt)
        area = slide.placeholders[1]
        results.append((list(book["Условия"].values), tab._charts[0].series[0].val.numRef.f,
                        slide.shapes.title.text, slide.notes_slide.notes_text_frame.text, area.width,
                        [(p.text, p.level, p.font.size) for p in area.text_frame.paragraphs]))
    assert results[0] == results[1]
