"""Растры сканов и размещение изображений в PDF для сверки с Rust."""
from .reference_documents import _num
from .reference_scans import dark_scan


def _xobjects(resources):
    xobjects = resources.get_object().get("/XObject")
    if xobjects is not None:
        for ref in xobjects.get_object().values():
            yield ref.get_object()


def pdf_has_image(resources, depth, objects):
    if objects is None:
        objects = _xobjects
    if resources is None:
        return False
    try:
        for obj in objects(resources):
            subtype = obj.get("/Subtype")
            if subtype == "/Image":
                return True
            if subtype == "/Form" and depth < 3 and pdf_has_image(obj.get("/Resources"), depth + 1, objects):
                return True
        return False
    except Exception:
        return True


def scan_scale(size, dpi, maximum):
    return min(dpi / 72, maximum / max(*size, 1))


def scan_photo_status(fmt, size, formats, limit):
    if fmt not in formats:
        return 415
    if size[0] * size[1] > limit:
        return 413
    return None


def scan_mask(size, deskew, histogram):
    if min(size) < (180 if deskew else 100):
        return None
    return dark_scan(histogram()), [0] * 18 + [255] * (256 - 18)


def heading_crop(size):
    return 0, 0, size[0], max(1, size[1] // 3)


def heading_size(size, extrema, maximum):
    lo, hi = extrema
    if hi - lo < 12:
        return None
    scale = min(2.0, maximum / max(size))
    return tuple(max(1, round(side * scale)) for side in size)


def pdf_picture_mode(indexed, image, sized):
    if indexed:
        return "source"
    if not image:
        return "blank"
    return "flate" if sized else "jpeg"


def pdf_picture(w, h, side, size):
    if size:
        width, height = size
    else:
        scale = side / max(w, h)
        width, height = w * scale, h * scale
    return width, height, f"q {_num(width)} 0 0 {_num(height)} 0 0 cm /StudioPage Do Q\n"
