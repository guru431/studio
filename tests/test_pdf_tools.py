import io
import zipfile

from PIL import Image
from pypdf import PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject
import pytest

from conftest import make_user, signin
import ocr_render
from scans import scan_pdf


BASE = "/api/ocr/pdf-tools/"


def pdf(*widths, drawing=b""):
    writer = PdfWriter()
    for width in widths:
        page = writer.add_blank_page(width=width, height=100)
        if drawing:
            stream = DecodedStreamObject()
            stream.set_data(drawing)
            page.replace_contents(stream)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def run(studio, op, *data, **params):
    files = [("file", (f"Документ {i}.pdf", raw, "application/pdf")) for i, raw in enumerate(data, 1)]
    return studio.c.post(BASE + op, params=params, files=files)


def pages(response):
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "application/pdf"
    assert response.headers["content-disposition"].startswith("attachment;")
    assert response.headers["cache-control"] == "no-store"
    return PdfReader(io.BytesIO(response.content)).pages


def test_info_classifies_pages_without_registering_an_ocr_job(studio):
    make_user(studio, "owner")
    signin(studio, "owner")
    original = scan_pdf("ink", "ink")
    info = run(studio, "info", original)
    assert info.status_code == 200
    assert info.json() == {"pages": 2, "size": len(original), "text_pages": 0, "scan_pages": 2, "other_pages": 0}
    assert studio.c.get("/api/ocr").json()["items"] == []


def test_merge_and_extract_preserve_order_and_split_to_archive(studio):
    make_user(studio, "owner")
    signin(studio, "owner")
    assert [p.mediabox.width for p in pages(run(studio, "merge", pdf(200, 201), pdf(202)))] == [200, 201, 202]
    original = pdf(201, 202, 203)
    picked = run(studio, "split", original, pages="3,1")
    assert [p.mediabox.width for p in pages(picked)] == [203, 201]
    split = run(studio, "split", original, pages="1-2;3")
    assert split.status_code == 200 and split.headers["content-type"] == "application/zip"
    with zipfile.ZipFile(io.BytesIO(split.content)) as archive:
        parts = [PdfReader(io.BytesIO(archive.read(name))).pages for name in archive.namelist()]
        assert [[p.mediabox.width for p in part] for part in parts] == [[201, 202], [203]]


def test_rotation_removal_and_invalid_selection(studio):
    make_user(studio, "owner")
    signin(studio, "owner")
    original = pdf(200, 210, 220)
    assert [p.rotation for p in pages(run(studio, "rotate", original, pages="2", angle=270))] == [0, 270, 0]
    assert [p.mediabox.width for p in pages(run(studio, "delete", original, pages="1–2"))] == [220]
    assert run(studio, "delete", original, pages="1-3").status_code == 422
    assert run(studio, "split", original, pages="1-300").status_code == 422
    assert run(studio, "rotate", original, angle=45).status_code == 422
    assert run(studio, "merge", original).status_code == 422
    assert run(studio, "info", b"not pdf").status_code == 415


@pytest.mark.parametrize("angle,right_first", [(0, True), (180, False)])
def test_spreads_and_png_preserve_visible_content(studio, monkeypatch, angle, right_first):
    monkeypatch.setattr(ocr_render, "MAX_SIDE", 180)
    make_user(studio, "owner")
    signin(studio, "owner")
    drawing = b"1 0 0 rg 0 0 100 100 re f 0 0 1 rg 100 0 100 100 re f"
    original = pdf(200, drawing=drawing)
    if angle:
        rotated = run(studio, "rotate", original, angle=angle)
        assert rotated.status_code == 200
        original = rotated.content
    split = run(studio, "spread", original, right_first=right_first)
    assert [page.cropbox.width for page in pages(split)] == [100, 100]
    pictures = run(studio, "png", split.content)
    assert pictures.status_code == 200
    with zipfile.ZipFile(io.BytesIO(pictures.content)) as archive:
        colors = []
        for name in archive.namelist():
            assert name.endswith(".png")
            with Image.open(io.BytesIO(archive.read(name))) as image:
                x, y = image.size
                assert x == y
                colors.append(image.getpixel((x // 2, y // 2)))
        assert colors == [(0, 0, 255), (255, 0, 0)]


def test_compression_shrinks_uncompressed_stream_without_visual_change(studio, monkeypatch):
    monkeypatch.setattr(ocr_render, "MAX_SIDE", 180)
    make_user(studio, "owner")
    signin(studio, "owner")
    original = pdf(200, drawing=b"q Q\n" * 2000 + b"1 0 0 rg 0 0 100 100 re f")
    packed = run(studio, "compress", original)
    assert len(pages(packed)) == 1 and len(packed.content) < len(original)
    assert ocr_render.render_page(original, 0) == ocr_render.render_page(packed.content, 0)


def test_spread_separates_text_and_previews_parts(studio):
    import ocr_pdf

    make_user(studio, "owner")
    signin(studio, "owner")
    original = ocr_pdf.build(pdf(200), [ocr_pdf.Page(index=0, lines=[
        ("Left", (50, 100, 220, 200)), ("Right", (620, 100, 840, 200))])])
    result = run(studio, "spread", original)
    assert [page.extract_text().strip() for page in pages(result)] == ["Left", "Right"]
    left, right = [run(studio, "spread", original, preview=True, right_first=flag).json()["parts"][0]["images"]
                   for flag in (False, True)]
    assert len(left) == 2 and left[::-1] == right
    plan = run(studio, "delete", result.content, pages="1", preview=True).json()
    assert plan["excluded"] == [1] and plan["parts"][0]["pages"] == ["2"]
    assert plan["parts"][0]["images"]


def test_selected_pdf_pages_and_resolution(studio):
    import ocr_pdf

    make_user(studio, "owner")
    signin(studio, "owner")
    original = ocr_pdf.build(pdf(100, 200, 202), [
        ocr_pdf.Page(index=i, lines=[(title, (50, 100, 400, 200))])
        for i, title in enumerate(("Cover", "Body", "End"))])
    result = run(studio, "text", original, pages="3,1")
    assert result.headers["content-type"].startswith("text/plain")
    assert result.text.split() == ["End", "Cover"]
    plan = run(studio, "spread", original, pages="2", preview=True).json()
    assert plan["parts"][0]["pages"] == ["2"] and plan["kept"] == [1, 3]
    split = run(studio, "spread", original, pages="2")
    assert [p.cropbox.width for p in pages(split)] == [100, 100, 100, 202]
    with zipfile.ZipFile(io.BytesIO(run(studio, "png", original, pages="2", dpi=72).content)) as z:
        assert len(z.namelist()) == 1
        assert Image.open(io.BytesIO(z.read(z.namelist()[0]))).size == (200, 100)
    assert run(studio, "png", original, dpi=0).status_code == 422
    assert run(studio, "text", original, pages="6").status_code == 422
    assert run(studio, "info", original, details=True).json()["width_mm"] == 35.3


def test_screen_compression_reduces_large_images_without_losing_text(studio):
    import hashlib
    import ocr_pdf

    make_user(studio, "owner")
    signin(studio, "owner")
    sample = io.BytesIO()
    Image.frombytes("RGB", (1100, 100), hashlib.shake_128(b"rgb").digest(330000)).save(sample, "PNG")
    original = ocr_pdf.build(None, [ocr_pdf.Page(image=sample.getvalue(), size=(550, 50),
                                                 lines=[("Title", (10, 10, 100, 100))])])
    compressed = run(studio, "compress", original, quality="screen")
    page, = pages(compressed)
    assert len(compressed.content) < len(original)
    assert page.images[0].image.width == 1024 and page.extract_text().strip() == "Title"
