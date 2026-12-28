"""Сравнение редактирования PDF, порядка половин, предварительных изображений и ошибок чтения."""
from io import BytesIO

import pytest
from PIL import Image
from pypdf import PdfReader, PdfWriter

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def _write(writer):
    out = BytesIO()
    writer.write(out)
    return out.getvalue()


def _edit(mod, original, op):
    files = [("Тест. .pdf", original)] * (2 if op == "merge" else 1)
    _, readers, count, stem, plan = mod.pdf_batch(op, files, "1" if op in ("rotate", "delete") else "",
                                                  (8, 20000), bytes, ValueError, ("locked", "empty", "pages", "many"))
    details = mod.pdf_describe(readers[0], [("", True), ("Текст", False)], len(original), True)
    _, size, boxes = mod.pdf_upright(readers[0].pages[0], _write)
    result = mod.pdf_edit(op, readers, plan, 90, "lossless", original, _write)
    pages = [(p.rotation, p.cropbox.width) for p in PdfReader(BytesIO(result)).pages]
    return count, stem, details, size, boxes, pages


def test_read_write_and_errors():
    writer = PdfWriter()
    writer.add_blank_page(150, 100).rotate(90)
    writer.add_blank_page(130, 100)
    original = _write(writer)
    for op in ("merge", "delete", "rotate", "compress"):
        assert _edit(core, original, op) == _edit(reference, original, op)
    for raw, message in [(b"", "Выберите файл PDF"), (_write(PdfWriter()), "empty")]:
        for mod in (core, reference):
            with pytest.raises(ValueError) as exc:
                mod.pdf_batch("info", [("test.pdf", raw)], "", (5, 8000), bytes, ValueError,
                              ("locked", "empty", "pages", "many"))
            assert exc.value.args[0] == message


def test_odd_crop_order():
    image = Image.new("RGB", (81, 24), "white")
    image.paste("red", (0, 0, 40, 24))
    for right in (True, False):
        assert core.pdf_halves(image, ["l", "r"], right) == reference.pdf_halves(image, ["l", "r"], right)
    for side in (True, False, None):
        assert core.pdf_thumbnail(image.copy(), side) == reference.pdf_thumbnail(image.copy(), side)
    for mod in (core, reference):
        raw = mod.pdf_photo(image, BytesIO(), ValueError)
        assert len(PdfReader(BytesIO(raw)).pages) == 1
