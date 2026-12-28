"""Растровые страницы и текстовый слой сканов."""
import io

from PIL import Image

from .reference_page_images import heading_crop, heading_size
from .reference_pages import deskew_angle, scan_glyphs
from .reference_scan_review import scan_ink, scan_levels, scan_rgb
from .reference_scans import blank_scan


def scan_png(image):
    image.info.clear()
    out = io.BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()


def scan_thumbnail(image, side):
    image.thumbnail((side, side))
    return scan_png(image)


def scan_empty(gray, threshold):
    return blank_scan(gray.histogram(), threshold, lambda: gray.reduce(2).histogram())


def scan_estimate(gray):
    gray.thumbnail((1100, 1100), Image.Resampling.LANCZOS)
    mask = scan_ink(gray.tobytes(), gray.size, False)
    return 0 if mask is None else scan_glyphs(mask, *gray.size)


def scan_straighten(image, original, side):
    gray = image.convert("L")
    gray.thumbnail((640, 640), Image.Resampling.LANCZOS)
    mask = scan_ink(gray.tobytes(), gray.size, True)
    angle = 0 if mask is None else deskew_angle(mask, *gray.size)
    if not angle:
        return original
    level = image.rotate(angle, resample=Image.Resampling.BICUBIC, expand=True, fillcolor="white")
    level.thumbnail((side, side), Image.Resampling.LANCZOS)
    return scan_png(level)


def scan_heading_image(image, maximum):
    top = image.crop(heading_crop(image.size))
    size = heading_size(top.size, top.convert("L").getextrema(), maximum)
    if size is None:
        return None
    return scan_png(top.resize(size, Image.Resampling.LANCZOS) if size != top.size else top)


def scan_variant(gray):
    rgb = scan_levels(gray)
    return None if rgb is None else scan_png(rgb)


def scan_raster(image, flate, quality):
    if flate:
        return image.convert("RGB").tobytes(), image.width, image.height
    rgb = scan_rgb(image, None)
    out = io.BytesIO()
    rgb.save(out, format="JPEG", quality=quality)
    return out.getvalue(), rgb.width, rgb.height
