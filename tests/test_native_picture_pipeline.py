"""Сверка размеров и пикселей после декодирования, масок и подготовки ролика."""
from io import BytesIO
from types import SimpleNamespace as Record

from PIL import Image, ImageFilter, ImageOps

from studio_native import core, reference


def encoded(image, format_="PNG"):
    stream = BytesIO()
    image.save(stream, format=format_)
    return stream.getvalue()


def pixels(value):
    return value.size, value.mode, value.tobytes(), value.info


def test_normalization_and_result_checks():
    def inspect(api, data, limit):
        with Image.open(BytesIO(data)) as img:
            result = api.picture_normalize(img, limit, True, 8, ImageOps.exif_transpose)
        with Image.open(BytesIO(data)) as img:
            meta = api.picture_result(img, {"PNG": "image/png", "JPEG": "image/jpeg"}, limit)
        return pixels(result) if result else None, meta

    for fmt in ("PNG", "JPEG", "BMP", "GIF"):
        data = encoded(Image.new("RGB", (16, 8), "teal"), fmt)
        for limit in (127, 128):
            assert inspect(core, data, limit) == inspect(reference, data, limit)
    for mode in ("RGB", "RGBA", "L", "LA", "P"):
        source = Image.new(mode, (20, 12))
        if mode == "P":
            source.info["transparency"] = 0
        assert pixels(core.picture_thumbnail(source.copy(), 8)) == pixels(reference.picture_thumbnail(source.copy(), 8))


def test_mask_rejects_empty_or_wrong_size_and_preserves_background():
    source = Image.new("RGB", (8, 4), "red")
    result = Image.new("RGBA", (16, 8), "blue")

    def paint(api, image):
        with Image.open(BytesIO(encoded(image))) as mask:
            prepared, error = api.picture_mask(mask, source, lambda s: s.size)
            if error:
                return error
            return pixels(api.picture_merge(source, result, prepared, Image.Resampling.LANCZOS, Image.composite))

    mask = Image.new("L", (8, 4))
    assert paint(core, mask) == paint(reference, mask)
    mask.paste(255, (0, 0, 4, 4))
    assert paint(core, mask) == paint(reference, mask)
    large = mask.resize((16, 8), Image.Resampling.NEAREST)
    assert paint(core, large) == paint(reference, large)
    large.format = "PNG"
    args = (large, source.size, 128, Image.Resampling.NEAREST)
    assert pixels(core.picture_brush(*args)) == pixels(reference.picture_brush(*args))


def test_orientation_and_motion():
    source = Image.new("RGB", (8, 4), "teal")
    source.paste("red", (0, 0, 3, 3))
    for orientation in (None, 1, 5, 6, 8):
        args = (source.size, orientation, 2.5, True)
        assert core.picture_upscale(*args) == reference.picture_upscale(*args)
    args = (source, "portrait", ImageOps, ImageFilter.GaussianBlur)
    assert pixels(core.video_frame(*args)) == pixels(reference.video_frame(*args))
    for refine in (True, False):
        body = Record(prompt="  текст ", refine_motion=refine, seconds=4)
        args = (source, body, lambda key, **values: f"{key} {values['framing']}")
        assert core.video_motion(*args) == reference.video_motion(*args)
