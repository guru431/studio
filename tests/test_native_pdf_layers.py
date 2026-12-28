"""Слой PDF, распределение шрифтов и освобождение объектов PDFium."""
from io import BytesIO
from types import SimpleNamespace

import pytest
from PIL import Image
from pypdf import PdfReader, PdfWriter

import ocr_pdf
from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def test_overlay_preserves_bytes_and_checks_both_raster_modes():
    source = BytesIO()
    original = PdfWriter()
    original.add_blank_page(190, 140).rotate(90)
    original.write(source)
    raw = BytesIO()
    Image.new("RGBA", (4, 5), (255, 0, 0, 85)).save(raw, "PNG")
    lines = ocr_pdf.flow("Пример 🙂 " + "".join(chr(i) for i in range(0x410, 0x560)))
    pages = [ocr_pdf.Page(index=0, lines=lines), ocr_pdf.Page(), ocr_pdf.Page(image=raw.getvalue(), lines=lines),
             ocr_pdf.Page(image=raw.getvalue(), size=(12, 14), lines=lines)]
    def render(module):
        writer, sizes = PdfWriter(), []
        module.pdf_overlay(writer, PdfReader(BytesIO(source.getvalue())), iter(pages), SimpleNamespace(check_size=sizes.append),
                           ocr_pdf._raster, (842, 1000, 0.2, 500))
        output = BytesIO()
        writer.write(output)
        assert len(sizes) == 2 and sizes[1] > sizes[0] > 0
        return output.getvalue(), sizes
    assert render(core) == render(reference)


def test_pdfium_closes_every_object_on_failure():
    for module in (core, reference):
        closed = []
        def fail(*args):
            raise ValueError("unreadable")

        bitmap = SimpleNamespace(to_pil=fail, close=lambda: closed.append("bitmap"))
        layer = SimpleNamespace(close=lambda: closed.append("layer"))
        page = SimpleNamespace(get_size=lambda: (1, 1), render=lambda **kw: bitmap,
                               get_textpage=lambda: layer, close=lambda: closed.append("page"))
        assert module.pdf_bitmap([page], -1, 72, 300) is None
        with pytest.raises(ValueError, match="unreadable"):
            module.pdf_bitmap([page], 0, 72, 300)
        with pytest.raises(ValueError, match="unreadable"):
            module.pdf_layout_pages([page], SimpleNamespace(page=fail), None, None, None)
        assert closed == ["bitmap", "page", "layer", "page"]


def test_output_limits_and_order_in_archives():
    for module in (core, reference):
        files = [("a", b"12"), ("b", b"34")]
        assert module.pdf_combine(files, bytes, 4) == files
        assert module.pdf_combine(files, bytes, 3) is None
        entries = {}
        archive = SimpleNamespace(writestr=entries.__setitem__)
        module.pdf_archive(archive, [("subset.pdf", [(0, 2), (0, 1)])], list, False)
        module.pdf_archive(archive, [(4, "page.png")], str, True)
        assert entries == {"subset.pdf": [2, 1], "page.png": "4"}
        assert module.pdf_table_parts([("A", 3, "Название")]) == (["A"], [(3, "Название")])
        writer = PdfWriter()
        writer.add_blank_page(13, 9)
        module.pdf_rotation(writer, [0], 180)
        assert writer.pages[0].rotation == 180
