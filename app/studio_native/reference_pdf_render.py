"""Параметры перевода PDF, разрезание разворотов и сжатие картинок."""


def pdf_translation_scale(size, pixels):
    w, h = size
    scale = min(1.7, 1800 / max(w, h))
    pixels += w * h * scale ** 2
    if pixels > 90_000_000:
        raise ValueError("для перевода с макетом разделите PDF на части")
    return scale, pixels


def pdf_translation_rect(rect, replacement, measure):
    left, bottom, right, top = rect
    text = " ".join(replacement.split())
    size = min(top - bottom, (right - left) / max(0.1, measure(text, "Studio", 1)))
    baseline = bottom + (top - bottom - size) / 2 + size * .2
    return left, bottom, right-left, top-bottom, size, baseline, text


def spread_boxes(crop):
    x0, y0, x1, y1 = crop
    mid = (x0 + x1) / 2
    return (mid - x0, y1 - y0), [(x0, y0, mid, y1), (mid, y0, x1, y1)]


def spread_crop(size, right):
    w, h = size
    mid = w // 2
    return mid if right else 0, 0, w if right else mid, h


def pdf_details(width, height, metadata):
    return {"width_mm": round(float(width) * 25.4 / 72, 1),
            "height_mm": round(float(height) * 25.4 / 72, 1),
            "metadata": {k: v[:500] for k, v in (metadata or {}).items() if isinstance(v, str)}}


def pdf_compress(pages, quality, resample):
    seen = set()
    for page in pages:
        page.compress_content_streams()
        if quality != "lossless":
            side, jpeg = {"screen": (1024, 55), "ebook": (1600, 72), "printer": (2400, 85),
                          "prepress": (3600, 93)}[quality]
            for picture in page.images:
                ref = picture.indirect_reference
                if not ref or ref.idnum in seen or "/SMask" in ref.get_object() or "/Mask" in ref.get_object():
                    continue
                seen.add(ref.idnum)
                if picture.image and picture.image.mode in ("RGB", "L") and len(picture.data) > 32768:
                    image = picture.image.copy()
                    image.thumbnail((side, side), resample)
                    picture.replace(image, quality=jpeg)
