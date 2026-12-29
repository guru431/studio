"""Потоки с лимитом и сложные формы. Сверка запросов с реестром media."""
from email import policy
from email.parser import BytesParser

from studio_native import core


def test_bounded_body_rejects_before_append():
    body = core.BoundedBody(4)
    assert not body.append(b"12345")
    assert body.append(b"")
    assert body.append(b"12")
    assert not body.append(b"345")
    assert body.append(memoryview(b"\0"))
    assert body.append(bytearray(b"\xff"))
    assert not body.append(b"5")
    assert body.take() == b"12\0\xff"
    assert body.take() == b""
    assert body.append(b"good")
    assert body.take() == b"good"
    assert not body.append(memoryview(b"12345678").cast("I"))
    assert body.take() == b""


def test_extended_form_headers(golden):
    def decode(module, headers):
        raw = b"Content-Disposition: form-data; " + headers + b"\r\n\r\nbody"
        return module.mime_entry(BytesParser(policy=policy.default).parsebytes(raw))

    for headers in (b'name="audio"; filename="a"\r\nContent-Type: Audio/ogg; codecs=opus',
                    b'name="text"\r\nContent-Type: text/plain', b'filename="a"'):
        golden.check("decode", decode(core, headers))


def test_media_reference_queries(golden):
    import media
    golden.check("media_references", core.media_references(media.REFERENCES))
    for ids in ([], ("a", "b"), ["?"]):
        golden.check("media_selected", core.media_selected(1, ids))


def test_history_image_is_encoded_only_within_the_conversion_window(golden):
    from PIL import Image, ImageOps

    def convert(module, limit):
        image = Image.new("RGBA", (16, 8), (1, 2, 3, 255))
        image.format = "PNG"
        result = module.picture_history(image, limit, 128, ImageOps.exif_transpose)
        if result is not None:
            assert result.mode == "RGB"
            return module.picture_encoded(result, "PNG", {"compress_level": 1})

    assert convert(core, 128) is None
    golden.check("convert", convert(core, 127))
