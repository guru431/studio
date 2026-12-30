"""Рендер страниц для распознавания (app/ocr_render.py): PDF и фото в PNG, слой, пустые страницы."""
import io

import pytest
from PIL import Image, ImageDraw

import documents
import ocr_render
from ocr_render import ScanError
from scans import photo, png_header, scan_pdf


def size(png: bytes) -> tuple[int, int]:
    with Image.open(io.BytesIO(png)) as img:
        assert img.format == "PNG"
        return img.size


def test_pages_render_at_300_dpi_capped_at_2200():
    png = ocr_render.render_page(scan_pdf("ink"), 0)                 # 612×792 pt: 300 DPI дало бы 3300
    assert size(png) == (1700, 2200)
    assert ocr_render.pdf_page_count(scan_pdf("ink", "Payment is due in 30 days", "blank")) == 3


def test_small_page_renders_at_300_dpi():
    from pypdf import PdfWriter
    w = PdfWriter()
    w.add_blank_page(144, 72)                                        # 2×1 дюйма
    out = io.BytesIO()
    w.write(out)
    assert size(ocr_render.render_page(out.getvalue(), 0)) == (600, 300)


def test_layer_needs_forty_letters():
    assert not ocr_render.has_layer("Scanned with CamScanner")
    assert not ocr_render.has_layer("x " * 39 + "\n\t")
    assert ocr_render.has_layer("x" * 40)
    assert not ocr_render.has_layer("Scanned with CamScanner - Please visit to get a copy")
    assert ocr_render.has_layer("This PDF also contains a readable, useful text layer.\nScanned with CamScanner")
    assert not ocr_render.has_layer("\ufffd" * 45 + " decodable characters")


def test_blank_page_is_detected():
    assert ocr_render.is_blank(ocr_render.render_page(scan_pdf("blank"), 0))
    assert not ocr_render.is_blank(ocr_render.render_page(scan_pdf("ink"), 0))


def test_transparency_is_flattened_and_sparse_ink_is_not_blank():
    image = Image.new("RGBA", (500, 500), (0, 0, 0, 0))
    out = io.BytesIO()
    image.save(out, "PNG")
    assert ocr_render.is_blank(ocr_render.photo_png(out.getvalue()))
    draw = ImageDraw.Draw(image)
    draw.rectangle((15, 30, 48, 33), fill=(220, 220, 220, 255))
    out = io.BytesIO()
    image.save(out, "PNG")
    png = ocr_render.photo_png(out.getvalue())
    assert not ocr_render.is_blank(png)
    with Image.open(io.BytesIO(png)) as raster:
        assert raster.getpixel((0, 0)) == (255, 255, 255)


def test_negative_scan_can_be_reread_in_positive_without_changing_geometry():
    image = Image.new("RGB", (150, 250), (25,) * 3)
    ImageDraw.Draw(image).rectangle((20, 30, 100, 44), fill=(230,) * 3)
    out = io.BytesIO()
    image.save(out, "PNG")
    with Image.open(io.BytesIO(ocr_render.contrast_variant(out.getvalue()))) as candidate:
        assert candidate.size == image.size
        assert candidate.getpixel((0, 0)) == (255, 255, 255)
        assert candidate.getpixel((25, 35)) == (0, 0, 0)


def test_deskew_does_not_rotate_a_page_based_on_a_single_slanted_mark():
    image = Image.new("RGB", (700, 800), "white")
    ImageDraw.Draw(image).line((130, 410, 560, 370), width=15, fill="black")
    out = io.BytesIO()
    image.save(out, "PNG")
    png = out.getvalue()
    assert ocr_render.deskew(png) == png


def test_photo_is_turned_by_exif_and_capped():
    raw = photo("JPEG", (2400, 1800), orientation=6)  # 4:3, длинная сторона всё ещё больше предела
    ocr_render.check_photo(raw)
    assert size(ocr_render.photo_png(raw)) == (1650, 2200)
    assert size(ocr_render.photo_png(photo("WEBP", (800, 600)))) == (800, 600)     # меньшее не растягивается


def test_heic_and_huge_photos_are_refused_in_words():
    for raw in (b"\x00\x00\x00\x18ftypheic" + b"\x00" * 64, photo("GIF"), b""):
        with pytest.raises(ScanError) as e:
            ocr_render.check_photo(raw)
        assert (e.value.status, str(e.value)) == (415, "нужны PDF или фото PNG, JPEG, WebP")
    with pytest.raises(ScanError) as e:
        ocr_render.check_photo(png_header(8000, 7000))               # 56 Мп > VIDEO_PIXELS
    assert e.value.status == 413 and "50 Мп" in str(e.value)
    with pytest.raises(ScanError) as e:
        ocr_render.photo_png(png_header(8000, 7000))
    assert e.value.status == 413
    ocr_render.check_photo(png_header(5000, 10_000))                 # ровно предел — можно


def test_page_texts_per_page():
    assert documents.pdf_page_texts(scan_pdf("Payment is due in 30 days", "blank")) == \
        ["Payment is due in 30 days", ""]


def test_chat_recognizes_pages_without_text_or_short_text_over_an_image():
    """Чат (6.5): нет текста — распознать; короткий текст без картинки (строка, подписи) — из слоя; короткий
    поверх картинки (водяной знак CamScanner) — распознать; длинный — из слоя, даже поверх картинки."""
    long = "This page has a text layer long enough to be read as it is."
    assert ocr_render.pdf_scan_pages(scan_pdf("Signed: J. Smith", "ink", "blank", "ink+Scanned with CamScanner",
                                              f"ink+{long}", long)) == [
        ("Signed: J. Smith", False), ("", True), ("", True), ("Scanned with CamScanner", True),
        (long, False), (long, False)]
    # чистый оборот (без текста и картинки) — распознавать, только когда в PDF больше читать нечего (05:F8)
    assert ocr_render.pdf_scan_pages(scan_pdf(long, "empty")) == [(long, False), ("", False)]
    assert ocr_render.pdf_scan_pages(scan_pdf("ink", "empty")) == [("", True), ("", True)]
    assert ocr_render.pdf_scan_pages(scan_pdf("empty")) == [("", True)]


def test_unreadable_resources_count_as_an_image():
    from pypdf.generic import DictionaryObject, NameObject, NumberObject
    page = DictionaryObject({NameObject("/Resources"): DictionaryObject({NameObject("/XObject"): NumberObject(5)})})
    assert ocr_render.is_scan(page, "Page 2")
    assert not ocr_render.is_scan(DictionaryObject(), "Page 2")                    # ресурсов нет — картинки нет
    with pytest.raises(documents.DocumentError):
        ocr_render.pdf_scan_pages(b"%PDF-1.4 junk")


def test_page_texts_refuse_broken_and_too_long(monkeypatch):
    with pytest.raises(documents.DocumentError) as e:
        documents.pdf_page_texts(b"%PDF-1.4 junk")
    assert str(e.value) == documents.BROKEN
    monkeypatch.setattr(documents, "TEXT_MAX_CHARS", 30)
    with pytest.raises(documents.DocumentError) as e:
        documents.pdf_page_texts(scan_pdf("Payment is due in 30 days", "Second page"))
    assert str(e.value) == documents.TOO_LONG


def test_broken_pdf_is_words():
    for call in (lambda: ocr_render.pdf_page_count(b"%PDF-1.4 junk"),
                 lambda: ocr_render.render_page(b"%PDF-1.4 junk", 0),
                 lambda: ocr_render.render_page(scan_pdf("ink"), 1)):
        with pytest.raises(ScanError) as e:
            call()
        assert (e.value.status, str(e.value)) == (422, "документ повреждён")


def test_password_pdf_is_words():
    from pypdf import PdfReader, PdfWriter
    w = PdfWriter()
    w.append(PdfReader(io.BytesIO(scan_pdf("ink"))))
    w.encrypt("secret", algorithm="RC4-128")
    out = io.BytesIO()
    w.write(out)
    with pytest.raises(ScanError) as e:
        ocr_render.pdf_page_count(out.getvalue())
    assert (e.value.status, str(e.value)) == (422, "PDF защищён паролем")
