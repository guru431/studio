"""Сверка чтения документов, исходных текстов, правок Word и отчётов XLSX."""
from decimal import Decimal
import html
from io import BytesIO
from types import SimpleNamespace
from xml.etree import ElementTree
from zipfile import ZipFile

import pytest

import documents
import office_preview
import office_tools
from studio_native import core, reference


def same(name, *args):
    expected = getattr(reference, name)(*args)
    result = getattr(core, name)(*args)
    assert result == expected
    return result


def error(name, *args):
    with pytest.raises(ValueError) as expected:
        getattr(reference, name)(*args)
    with pytest.raises(ValueError) as actual:
        getattr(core, name)(*args)
    assert actual.value.args == expected.value.args


def test_revisions_xml_preserves_tabs_and_escapes_text():
    before, after = '\nA\tb   <один> &\r\n\n «✨»\t', '\nA\t\tb   <два> &\n\n «✨»\t'
    body, count, pairs = same("revision_xml", before, after)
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
    error("revision_xml", "word", "a\x00b")
    error("revision_xml", "", "\n"*20001)


def test_decimal_context_and_rectangular_reports():
    for value in [False, None, " １２ \xa0,40", "-0,000", Decimal("3.500"), "-2E-300", "1.1e301",
                  "1E-301", 0.1, 123, "Infinity", "nan", "7.4.2", "1_00"]:
        assert str(core.table_number(value)) == str(reference.table_number(value))
    rows = [[" Имя ", "Σ"], ["✨"], ["a", 9, "ещё"]]
    assert same("report_rows", rows, True, 6)[1] == [["✨", ""], ["a", 9]]
    assert same("report_rows", rows, False, 6) == (rows[0], rows[1:])
    error("report_rows", rows, True, 5)
    error("report_rows", [["A", "A"]], False, 2)
    same("report_settings", {"filters": [{"column": 1, "value": "План"}], "sheet": "Лист", "other": 1},
         {"before": 3, "rows": 2, "skipped": 1, "examples": ["?", "Ё"]})


def test_write_sheet_preserves_literal_strings():
    from openpyxl import Workbook
    rows = [["A", "B", "C"], ["=42", 12, 13], ["#REF!", 11, 12]]
    for implementation in (reference, core):
        tab = Workbook().active
        assert implementation.write_sheet(tab, rows, [13, 14, 15], "pie", 2) == (2, 3, "E2")
        assert tab["A2"].data_type == tab["A3"].data_type == "s" and tab["B3"].data_type == "n"
        assert tab["A2"].value == "=42" and tab.column_dimensions["C"].width == 15
        assert tab.auto_filter.ref == "A1:C3" and tab.freeze_panes == "A2"
        assert implementation.write_sheet(tab, rows, [], "bar", 2) == (3, 3, "E2")
        assert implementation.write_sheet(tab, rows, [], "bar", 4) is None


def test_zip_actual_size_and_pdf_short_circuit():
    for implementation in (reference, core):
        for size, limit, expected in [(0, 0, 0), (70001, 70001, 70001), (70001, 65000, 70001), (7, 9, 8)]:
            data = b"x"*size
            stream = BytesIO(data)
            result = implementation.zip_content(stream, expected, limit)
            assert result == (data if size <= limit and size == expected else None)
            assert stream.tell() <= limit + 1
        pages = [SimpleNamespace(extract_text=lambda value=v: value) for v in (" и\u0306 ", None, " 🎯 ")]
        assert implementation.pdf_content(pages, lambda _, text: text, 2) == ["й", "", "🎯"]
        assert implementation.pdf_content([*pages, object()], lambda _, text: text, 1) is None


def test_text_inputs_and_djvu():
    files = [("1.TXT", "ёж".encode("cp1251")), ("2.txt", "🙂".encode("utf-16"))]
    result = same("joined_files", files, .3, 8, "bad")
    assert result == "ёж🙂".encode() and isinstance(result, bytes)
    error("joined_files", files, .3, 7, "bad")
    error("joined_files", [("1.txt", b"\xff\xfe\x01")], .3, 100, "bad")
    error("joined_files", [("1.pdf", b"pdf")], .3, 100, "bad")
    assert same("djvu_pages", "a\f\fb\f \t", 3) == ["a", "", "b"]
    error("djvu_pages", "\f"*501, 501)
    error("djvu_pages", "a\fb", 1)
    assert "в & г" in same("vtt_to_srt", "WEBVTT\n\n00:04.420 --> 00:08.789\n<b>в &amp; г</b>", html.unescape)
    error("vtt_to_srt", "WEBVTT", html.unescape)


def test_file_conversion_keeps_direct_pairs_and_aliases():
    for name in ("1.docm", "2.xlsm", "3.djv", "4.djvu", "5.prc", "6.fb2.zip", "7.FBZ", "8.doc", "9.htm"):
        for action in ("convert", "extract", "compare"):
            args = (action, name, "." + name.rsplit(".", 1)[1].lower())
            expected, actual = {"target": "pdf"}, {"target": "pdf"}
            routes = office_preview.PAIRS, office_preview.READ_AS
            assert core.file_source(*args, actual, *routes) == reference.file_source(*args, expected, *routes)
            assert actual == expected
