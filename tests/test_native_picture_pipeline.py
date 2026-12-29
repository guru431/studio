"""Сверка размеров и пикселей после декодирования, масок и подготовки ролика."""
from io import BytesIO
from types import SimpleNamespace as Record

from PIL import Image, ImageFilter, ImageOps

from studio_native import core


def encoded(image, format_="PNG"):
    stream = BytesIO()
    image.save(stream, format=format_)
    return stream.getvalue()


def pixels(value):
    return value.size, value.mode, value.tobytes(), value.info


def test_normalization_and_result_checks(golden):
    def inspect(api, data, limit):
        with Image.open(BytesIO(data)) as img:
            result = api.picture_normalize(img, limit, True, 8, ImageOps.exif_transpose)
        with Image.open(BytesIO(data)) as img:
            meta = api.picture_result(img, {"PNG": "image/png", "JPEG": "image/jpeg"}, limit)
        return pixels(result) if result else None, meta

    for fmt in ("PNG", "JPEG", "BMP", "GIF"):
        data = encoded(Image.new("RGB", (16, 8), "teal"), fmt)
        for limit in (127, 128):
            golden.check("inspect", inspect(core, data, limit))
    for mode in ("RGB", "RGBA", "L", "LA", "P"):
        source = Image.new(mode, (20, 12))
        if mode == "P":
            source.info["transparency"] = 0
        golden.check("picture_thumbnail", pixels(core.picture_thumbnail(source.copy(), 8)))


def test_mask_rejects_empty_or_wrong_size_and_preserves_background(golden):
    source = Image.new("RGB", (8, 4), "red")
    result = Image.new("RGBA", (16, 8), "blue")

    def paint(api, image):
        with Image.open(BytesIO(encoded(image))) as mask:
            prepared, error = api.picture_mask(mask, source, lambda s: s.size)
            if error:
                return error
            return pixels(api.picture_merge(source, result, prepared, Image.Resampling.LANCZOS, Image.composite))

    mask = Image.new("L", (8, 4))
    assert paint(core, mask) == 'выделите кистью область для изменения'
    mask.paste(255, (0, 0, 4, 4))
    golden.check("paint", paint(core, mask))
    large = mask.resize((16, 8), Image.Resampling.NEAREST)
    assert paint(core, large) == 'маска должна быть PNG того же размера, что исходное фото'
    large.format = "PNG"
    args = (large, source.size, 128, Image.Resampling.NEAREST)
    golden.check("picture_brush", pixels(core.picture_brush(*args)))


def test_orientation_and_motion(golden):
    source = Image.new("RGB", (8, 4), "teal")
    source.paste("red", (0, 0, 3, 3))
    for orientation in (None, 1, 5, 6, 8):
        args = (source.size, orientation, 2.5, True)
        golden.check("picture_upscale", core.picture_upscale(*args))
    args = (source, "portrait", ImageOps, ImageFilter.GaussianBlur)
    golden.check("video_frame", pixels(core.video_frame(*args)))
    for refine in (True, False):
        body = Record(prompt="  текст ", refine_motion=refine, seconds=4)
        args = (source, body, lambda key, **values: f"{key} {values['framing']}")
        golden.check("video_motion", core.video_motion(*args))
