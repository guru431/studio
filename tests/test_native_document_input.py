"""Сверка чтения документов, исходных текстов, правок Word и отчётов XLSX."""
from decimal import Decimal
import html
from io import BytesIO
from types import SimpleNamespace
from xml.etree import ElementTree
from zipfile import ZipFile


import documents
import office_preview
import office_tools
from studio_native import core


def test_revisions_xml_preserves_tabs_and_escapes_text(golden):
    before, after = '\nA\tb   <один> &\r\n\n «✨»\t', '\nA\t\tb   <два> &\n\n «✨»\t'
    body, count, pairs = golden(core.revision_xml, before, after)
    assert "w:tab" in body and "xml:space" in body and "&lt;" in body
    data, actual_count, actual_pairs = office_tools.redline(before, after)
    assert (actual_count, actual_pairs) == (count, pairs)
    with ZipFile(BytesIO(data)) as archive:
        main = ElementTree.fromstring(archive.read("word/document.xml"))
    paragraphs = main.find(documents.W + "body")
    assert paragraphs[-1].tag == documents.W + "sectPr"
    assert [ElementTree.tostring(p) for p in paragraphs[:-1]] == [ElementTree.tostring(p) for p in ElementTree.fromstring(body)]
    marks = [int(el.get(documents.W + "id")) for el in main.iter() if el.tag in (documents.W + "del", documents.W + "ins")]
    assert len(marks) >= 2 and marks == list(range(len(marks)))
    golden(core.revision_xml, "word", "a\x00b")
    golden(core.revision_xml, "", "\n"*20001)


def test_decimal_context_and_rectangular_reports(golden):
    for value in [False, None, " １２ \xa0,40", "-0,000", Decimal("3.500"), "-2E-300", "1.1e301",
                  "1E-301", 0.1, 123, "Infinity", "nan", "7.4.2", "1_00"]:
        golden.check("table_number", str(core.table_number(value)))
    rows = [[" Имя ", "Σ"], ["✨"], ["a", 9, "ещё"]]
    assert golden(core.report_rows, rows, True, 6)[1] == [["✨", ""], ["a", 9]]
    assert core.report_rows(rows, False, 6) == (rows[0], rows[1:])
    golden(core.report_rows, rows, True, 5)
    golden(core.report_rows, [["A", "A"]], False, 2)
    golden(core.report_settings, {"filters": [{"column": 1, "value": "План"}], "sheet": "Лист", "other": 1},
         {"before": 3, "rows": 2, "skipped": 1, "examples": ["?", "Ё"]})


def test_write_sheet_preserves_literal_strings():
    from openpyxl import Workbook
    rows = [["A", "B", "C"], ["=42", 12, 13], ["#REF!", 11, 12]]
    tab = Workbook().active
    assert core.write_sheet(tab, rows, [13, 14, 15], "pie", 2) == (2, 3, "E2")
    assert tab["A2"].data_type == tab["A3"].data_type == "s" and tab["B3"].data_type == "n"
    assert tab["A2"].value == "=42" and tab.column_dimensions["C"].width == 15
    assert tab.auto_filter.ref == "A1:C3" and tab.freeze_panes == "A2"
    assert core.write_sheet(tab, rows, [], "bar", 2) == (3, 3, "E2")
    assert core.write_sheet(tab, rows, [], "bar", 4) is None


def test_zip_actual_size_and_pdf_short_circuit():
    for size, limit, expected in [(0, 0, 0), (70001, 70001, 70001), (70001, 65000, 70001), (7, 9, 8)]:
        data = b"x"*size
        stream = BytesIO(data)
        result = core.zip_content(stream, expected, limit)
        assert result == (data if size <= limit and size == expected else None)
        assert stream.tell() <= limit + 1
    pages = [SimpleNamespace(extract_text=lambda value=v: value) for v in (" и\u0306 ", None, " 🎯 ")]
    assert core.pdf_content(pages, lambda _, text: text, 2) == ["й", "", "🎯"]
    assert core.pdf_content([*pages, object()], lambda _, text: text, 1) is None


def test_text_inputs_and_djvu(golden):
    files = [("1.TXT", "ёж".encode("cp1251")), ("2.txt", "🙂".encode("utf-16"))]
    result = core.joined_files(files, .3, 8, "bad")
    assert result == b'\xd1\x91\xd0\xb6\xf0\x9f\x99\x82'
    assert result == "ёж🙂".encode() and isinstance(result, bytes)
    golden(core.joined_files, files, .3, 7, "bad")
    golden(core.joined_files, [("1.txt", b"\xff\xfe\x01")], .3, 100, "bad")
    golden(core.joined_files, [("1.pdf", b"pdf")], .3, 100, "bad")
    assert core.djvu_pages("a\f\fb\f \t", 3) == ["a", "", "b"]
    golden(core.djvu_pages, "\f"*501, 501)
    golden(core.djvu_pages, "a\fb", 1)
    assert "в & г" in golden(core.vtt_to_srt, "WEBVTT\n\n00:04.420 --> 00:08.789\n<b>в &amp; г</b>", html.unescape)
    golden(core.vtt_to_srt, "WEBVTT", html.unescape)


def test_file_conversion_keeps_direct_pairs_and_aliases(golden):
    for name in ("1.docm", "2.xlsm", "3.djv", "4.djvu", "5.prc", "6.fb2.zip", "7.FBZ", "8.doc", "9.htm"):
        for action in ("convert", "extract", "compare"):
            args = (action, name, "." + name.rsplit(".", 1)[1].lower())
            actual = {"target": "pdf"}
            routes = office_preview.PAIRS, office_preview.READ_AS
            golden.check("file_source", core.file_source(*args, actual, *routes))
            golden.check("source_format", actual)
