from types import SimpleNamespace

from studio_native import core


def test_office_protocol_bounds_and_minimal_environment(golden):
    pairs = [(".docx", ".pdf"), (".xls", ".xlsx")]
    for size in (0, 1, 200, 201):
        header = golden(core.office_request, ".xls", ".xlsx", size, pairs, 200)
        if header is not None:
            assert core.office_header(header, 2, 200) == (1, size)
            assert core.office_header(header, 1, 200) is None
            golden(core.office_size, header[4:], 100)
    for data in (b"", b"bad", b"%PDF-1.6", bytes(8)):
        assert core.office_header(data, 1, 200) is None
        assert core.office_size(data, 1) is None
        golden(core.office_result, data, ".pdf", 8)
    env = golden(core.document_environment, "path", "temp", {"TEMP": "tmp", "unrelated": "omit"})
    assert "unrelated" not in env
    golden(core.office_environment, "path", "temp")


def test_pdf_parts_and_form_names(golden):
    for operation in ("merge", "png"):
        for count in range(3):
            golden(core.pdf_inputs, operation, count)
    assert core.pdf_png_names("часть", [0, 12, 1]) == [(0, 'часть-01.png'), (12, 'часть-13.png'), (1, 'часть-02.png')]
    assert core.pdf_crops(SimpleNamespace(get_text_bounded=lambda *box: box), [(1, 2, 3, 4), (5, 6, 7, 8)]) == [(1, 2, 3, 4), (5, 6, 7, 8)]
    event = []
    writer = SimpleNamespace(append=lambda doc: event.append("add"))
    readers = [SimpleNamespace(get_fields=lambda: {}), SimpleNamespace(get_fields=lambda: {"k": 1},
                                                                      add_form_topname=event.append)]
    core.pdf_merge(writer, readers)
    assert event == ["add", "document2", "add"]


def test_chart_and_slide_contents_agree(golden):
    from openpyxl import Workbook
    from openpyxl.chart import LineChart, Reference
    from pptx import Presentation
    from pptx.util import Inches, Pt
    book, deck = Workbook(), Presentation()
    tab = book.active
    for row in [["x", "value"], ["А", 1], ["Б", 2]]:
        tab.append(row)
    core.sheet_conditions(book, [("условие", 3)])
    core.sheet_chart(tab, LineChart(), Reference, (2, 3, "D4"), 2)
    slide = core.slide_content(deck, (False, "Title", "Примечание", [(0, "A"), (1, "B")], "a"), Inches, Pt)
    area = slide.placeholders[1]
    golden.check("contents", (list(book["Условия"].values), tab._charts[0].series[0].val.numRef.f,
                    slide.shapes.title.text, slide.notes_slide.notes_text_frame.text, area.width,
                    [(p.text, p.level, p.font.size) for p in area.text_frame.paragraphs]))
