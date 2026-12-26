"""Сверка растров OCR, поиска изображений и размещения страниц PDF."""
import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    expected = getattr(reference, name)(*args)
    actual = getattr(core, name)(*args)
    assert actual == expected
    return actual


def test_image_search_nested_forms_and_broken_resources():
    def objects(resources):
        return iter(resources)

    tree = [{"/Subtype": "/Image"}]
    for level in range(5):
        assert same("pdf_has_image", tree, 0, objects) is (level <= 3)
        tree = [{"/Subtype": "/Form", "/Resources": tree}]
    for resources in [None, [], [{}], [{"/Subtype": "/Form"}]]:
        assert not same("pdf_has_image", resources, 0, objects)
    assert same("pdf_has_image", [{"/Subtype": "/Form", "/Resources": 42}], 0, objects)
    assert not same("pdf_has_image", [{"/Subtype": "/Form", "/Resources": 42}], 3, objects)
    def interrupt(resources):
        raise KeyboardInterrupt

    for backend in [reference, core]:
        with pytest.raises(KeyboardInterrupt):
            backend.pdf_has_image([], 0, interrupt)


def test_scan_scale_and_photo_limits():
    for size in [(0, 0), (144, 72), (612., 792.), (1599.5, 800.)]:
        same("scan_scale", size, 300, 2200)
    formats = ("PNG", "JPEG", "WEBP")
    for fmt in [None, "GIF", *formats]:
        for size in [(5000, 10_000), (5001, 10_000), (2**32, 2**32)]:
            same("scan_photo_status", fmt, size, formats, 50_000_000)


def test_mask_avoids_histogram_below_threshold():
    for deskew, minimum in [(True, 180), (False, 100)]:
        assert same("scan_mask", (500, minimum - 1), deskew, None) is None
        for value in (95, 96):
            histogram = [0] * 256
            histogram[value] = 1
            invert, table = same("scan_mask", (minimum, 500), deskew, lambda: histogram)
            assert invert is (value == 95)
            assert table[17:19] == [0, 255]


def test_heading_contrast_and_rounding():
    for size in [(1, 1), (100, 8), (4400, 1), (4400, 5), (4400, 7), (15, 1100)]:
        same("heading_crop", size)
        for extrema in [(22, 33), (22, 34), (0, 255)]:
            same("heading_size", size, extrema, 2200)


def test_picture_modes_and_pdf_draw_commands():
    assert same("pdf_picture_mode", True, True, True) == "source"
    assert same("pdf_picture_mode", False, False, True) == "blank"
    assert same("pdf_picture_mode", False, True, True) == "flate"
    assert same("pdf_picture_mode", False, True, False) == "jpeg"
    for size in [None, (123.125, 456.375), (595, 842)]:
        for w, h in [(153, 279), (567, 111)]:
            same("pdf_picture", w, h, 842, size)
