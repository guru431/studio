"""Растр для распознавания и сохранения страниц."""
import pytest
from PIL import Image, ImageDraw

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def test_scan_image_pipeline():
    for side in (36, 210, 681):
        image = Image.new("RGBA", (side, 253), "white")
        for is_empty in (True, False):
            if not is_empty:
                draw = ImageDraw.Draw(image)
                for y in range(10, 230, 15):
                    for x in range(0, side, 9):
                        draw.rectangle((x, y+x//18, x+4, y+6+x//18), fill=(24, 28, 36, 190))
            gray = image.convert("L")
            assert core.scan_png(image.copy()) == reference.scan_png(image.copy())
            assert core.scan_empty(gray, 2.) == reference.scan_empty(gray, 2.)
            assert core.scan_estimate(gray.copy()) == reference.scan_estimate(gray.copy())
            assert core.scan_variant(gray) == reference.scan_variant(gray)
            assert core.scan_heading_image(image, 300) == reference.scan_heading_image(image, 300)
            assert core.scan_straighten(image, b"input", 300) == reference.scan_straighten(image, b"input", 300)
            assert core.scan_thumbnail(image.copy(), 100) == reference.scan_thumbnail(image.copy(), 100)
            for flate in (False, True):
                assert core.scan_raster(image, flate, 80) == reference.scan_raster(image, flate, 80)
