"""Пакеты PDF со страницами по выбору, разбор таблицы до исчерпания бюджета."""
from io import BytesIO
from types import SimpleNamespace
from zipfile import ZipFile

from pypdf import PdfReader, PdfWriter
import pytest

from studio_native import core


def _write(writer):
    out = BytesIO()
    writer.write(out)
    return out.getvalue()


def _output(raw, name):
    if name.endswith(".zip"):
        with ZipFile(BytesIO(raw)) as archive:
            return [(entry, archive.read(entry)) for entry in archive.namelist()]
    return raw, name


def test_pdf_packages(golden):
    writer = PdfWriter()
    writer.add_blank_page(150, 100)
    writer.add_blank_page(100, 150)
    original = _write(writer)
    files = [("Тест.pdf", original)]

    def run(api, selection):
        result = api.pdf_batch("split", files, selection, (5, 8000), None, ValueError, ("pw", "broken", "bad", "many"))
        _, readers, count, stem, plan = result
        data = api.pdf_split_result(readers[0], plan["parts"], stem, _write, BytesIO)
        return count, stem, plan, _output(*data)

    for selection in ("", "2,1", "2;1"):
        golden.check("run", run(core, selection))
    with pytest.raises(ValueError, match="bad"):
        run(core, "3")
    pages = [SimpleNamespace(index=0, lines=[], image=None, size=None)]
    result = core.pdf_document(original, pages, None, None, (842, 1000, 0.2, 500))
    assert PdfReader(BytesIO(result)).pages[0].cropbox.width == 150
    assert core.pdf_result_type("result.xlsx").endswith("spreadsheetml.sheet")
    for name, suffix in ((".pdf", ""), ("document.abc", ".abc"), ("folder.zip/file", "")):
        with pytest.raises(KeyError) as err:
            core.pdf_result_type(name)
        assert err.value.args == (suffix,)


def test_png_order_and_single_image(golden):
    def render(data, index, dpi):
        return data + f"{index}/{dpi}".encode()

    def run(api, indexes, single):
        return _output(*api.pdf_png_result(b"png", "page", indexes, "pages.zip", (288, single), render, BytesIO))

    for picks in ([0], [1, 0]):
        for single in (True, False):
            golden.check("run", run(core, picks, single))


def test_page_archive_releases_its_buffer_on_success_and_failure():
    buffers = []

    def output():
        buffers.append(BytesIO())
        return buffers[-1]

    def render(data, index, dpi):
        if index:
            raise ValueError("page")
        return data

    core.pdf_png_result(b"png", "page", [0], "pages.zip", (288, False), render, output)
    with pytest.raises(ValueError, match="page"):
        core.pdf_png_result(b"png", "page", [0, 1], "pages.zip", (288, False), render, output)
    assert len(buffers) == 2 and all(b.closed for b in buffers)


def test_pdf_row_stream_and_budget():
    def read(**options):
        assert options == {"extraction_mode": "layout", "layout_mode_space_vertically": False}
        return "Item  10\nOther  2"

    first = SimpleNamespace(extract_text=read)
    reader = SimpleNamespace(pages=[first, object()])
    assert core.pdf_table_rows(reader, [0], 12, int, ValueError) == [['Страница', 1, 2], [1, 'Item', 10], [1, 'Other', 2]]
    with pytest.raises(ValueError, match="Слишком большая"):
        core.pdf_table_rows(reader, [0, 1], 3, int, ValueError)
