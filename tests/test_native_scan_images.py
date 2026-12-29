"""Растр для распознавания и сохранения страниц."""
from PIL import Image, ImageDraw

from studio_native import core


def test_scan_image_pipeline(golden):
    for side in (36, 210, 681):
        image = Image.new("RGBA", (side, 253), "white")
        for is_empty in (True, False):
            if not is_empty:
                draw = ImageDraw.Draw(image)
                for y in range(10, 230, 15):
                    for x in range(0, side, 9):
                        draw.rectangle((x, y+x//18, x+4, y+6+x//18), fill=(24, 28, 36, 190))
            gray = image.convert("L")
            golden.check("scan_png", core.scan_png(image.copy()))
            golden.check("scan_empty", core.scan_empty(gray, 2.))
            assert core.scan_estimate(gray.copy()) == 0
            assert core.scan_variant(gray) is None
            golden.check("scan_heading_image", core.scan_heading_image(image, 300))
            golden.check("scan_straighten", core.scan_straighten(image, b"input", 300))
            golden.check("scan_thumbnail", core.scan_thumbnail(image.copy(), 100))
            for flate in (False, True):
                golden.check("scan_raster", core.scan_raster(image, flate, 80))
