"""Сверка потокового чтения книг, архивов и шагов конвертера."""
from io import BytesIO
from types import SimpleNamespace
from xml.etree import ElementTree
from zipfile import ZipFile

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


class Invalid(Exception):
    pass


def sheet(title, rows):
    return SimpleNamespace(title=title, iter_rows=lambda: iter(rows), reset_dimensions=lambda: None)


def test_rows_share_one_budget_across_sheets_and_count_blank_rows():
    first = sheet("Начало", [[SimpleNamespace(value="a")], []])
    last = sheet("Второй", [[SimpleNamespace(value=42)]])
    book = SimpleNamespace(worksheets=[first, last])
    for module in (core, reference):
        rows = module.WorkbookRows(book, None, "", True, False, 2, Invalid)
        assert next(rows) == ("Начало", 1, ["a"])
        with pytest.raises(Invalid, match="250 000"):
            next(rows)
        rows = module.WorkbookRows(book, None, "", True, False, 3, Invalid)
        assert list(rows) == [("Начало", 1, ["a"]), ("Второй", 1, ["42"])]
        missing = sheet("Лист", [[SimpleNamespace(value=None)]])
        formulas = {"Лист": sheet("Лист", [[SimpleNamespace(data_type="f", coordinate="A3")]])}
        with pytest.raises(Invalid, match="Лист · A3"):
            next(module.WorkbookRows({"Лист": missing}, formulas, "Лист", False, False, 1, Invalid))


def test_archive_checks_names_count_bytes_and_epub_reading_order():
    entries = [("a/b", b"one"), ("two", b"2")]
    for module in (core, reference):
        with ZipFile(BytesIO(), "w") as archive:
            module.office_pack(archive, iter(entries), 2, 4, Invalid)
            assert module.office_unpack(archive, 2, Invalid) == entries
            with pytest.raises(Invalid):
                module.office_unpack(archive, 1, Invalid)
            with pytest.raises(Invalid):
                module.office_pack(archive, [], 2, 4, Invalid)
            with pytest.raises(Invalid):
                module.office_pack(archive, [("x", b"12345")], 2, 4, Invalid)
            with ZipFile(BytesIO(), "w") as copy:
                module.office_copy(archive, copy)
                assert module.office_unpack(copy, 2, Invalid) == entries
        files = {
            "META-INF/container.xml": b'<root><rootfile full-path="Doc/book.opf"/></root>',
            "Doc/book.opf": b'<book><item id="a" href="a.xml"/><item id="b" href="b.xml"/>'
                            b'<itemref idref="b"/><itemref idref="a"/></book>',
            "Doc/a.xml": b"<a>end</a>", "Doc/b.xml": b"<b>begin<em>title</em></b>",
        }
        assert module.office_epub(SimpleNamespace(read=files.__getitem__), ElementTree.fromstring,
                                  False, Invalid) == "begin title\n\nend"


def test_rewrite_touches_only_expected_xml_and_preserves_binary():
    def rewrite(module):
        base = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
        runs = f'<w:p xmlns:w="{base}"><w:r><w:t>Привет</w:t></w:r></w:p>'
        files = {"word/document.xml": runs.encode(), "word/media/image.png": b"\x00\xff\n"}
        output = {}
        def edit(nodes, text):
            nodes[0].text = text + "!"
        module.office_archive(SimpleNamespace(read=files.__getitem__, namelist=files.keys),
                              SimpleNamespace(writestr=output.__setitem__), ".docx", True, edit, "{" + base + "}")
        return output

    result = rewrite(core)
    assert result == rewrite(reference)
    assert "Привет!".encode() in result["word/document.xml"]
    assert result["word/media/image.png"] == b"\x00\xff\n"


def test_worksheet_diagram_and_slide_with_illustration():
    from openpyxl import Workbook
    from PIL import Image
    from pptx import Presentation
    results = []
    for module in (core, reference):
        book, deck = Workbook(), Presentation()
        module.office_sheet(book, [["ключ", "число"], ["=строка", 4]], [13, 14], "pie", 2, "Лист", [("поле", "a")])
        def bitmap(_):
            output = BytesIO()
            size = module.office_slide_image(Image.new("RGB", (4, 9)), output)
            return output, size
        plan = [(False, "Title", "text", [(0, "letter")], "a")]
        module.office_slides(deck, plan, {"a": b""}, bitmap, 1000, Invalid)
        slide = deck.slides[0]
        image = slide.shapes[-1]
        results.append((list(book["Условия"].values), book.active["A2"].data_type,
                        type(book.active._charts[0]), deck.slide_width, deck.slide_height,
                        slide.shapes.title.text, image.width, image.height, image.left, image.top))
    assert results[0] == results[1]


def test_converter_restarts_once_for_entire_command_sequence():
    for module in (core, reference):
        commands = module.OfficeCommands([["first"], ["second"]], ("worker", "--"), 81)
        assert commands.complete(81)
        assert commands.current() == ("worker", "--", "first")
        assert commands.complete(0)
        assert commands.current() == ("worker", "--", "second")
        assert not commands.complete(81)
        assert commands.complete(0) and commands.current() is None
