import upload_parts

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    result = getattr(core, name)(*args)
    assert result == getattr(reference, name)(*args), (name, args)
    return result


def test_browser_forms_and_mime_fallback():
    def unpack(lib, raw, ct, fallback):
        count, seq = lib.multipart_form(raw, ct, "file", ValueError, fallback)
        return count, list(seq)

    def unexpected(*args):
        pytest.fail("обычная форма должна разбираться в ядре")

    ct = "multipart/form-data; boundary=----Studio_123"
    mark = b"------Studio_123"
    start = mark + b'\r\nContent-Disposition: form-data; name="note"\r\n\r\nabc\r\n'
    end = b"\r\n" + mark + b"--\r\n"
    for payload in (b"", b"\xff", bytes(range(256)), b"a\r", b"a\n", b"a\r\n", b"From x", b"\x00\n\n"):
        raw = (start + mark + b'\r\nContent-Disposition: form-data; name="audio"; filename="a b.mp3"\r\n'
               b'Content-Type: Audio/Mpeg\r\n\r\n' + payload + end)
        expected = unpack(reference, raw, ct, upload_parts._mime)
        assert unpack(core, raw, ct, unexpected) == expected
        for other in (raw.replace(b"a b.mp3", "файл.mp3".encode()),
                      raw.replace(b"Audio/Mpeg", b"audio/ogg; codecs=opus"),
                      raw.replace(b"\r\n", b"\n"),
                      raw.replace(b"abc", b"abc------Studio_123"),
                      raw.replace(b"abc", b"abc\n------Studio_123x")):
            assert unpack(core, other, ct, upload_parts._mime) == unpack(reference, other, ct, upload_parts._mime)
    for lib in (core, reference):
        with pytest.raises(ValueError) as caught:
            unpack(lib, b"", "text/plain", unexpected)
        assert caught.value.args == ("ожидается multipart/form-data с file", 400)


def test_photo_history_boundaries_and_field_conflicts():
    for fmt in ("PNG", "JPEG", "GIF", None):
        for size in ((1, 1), (2, 1), (2, 2), (2, 3)):
            same("history_fit", fmt, size, 1, 4)
    for lib in (core, reference):
        fields = {}
        assert lib.photo_fields(fields, b"a\xff") is fields
        assert fields == {"source_media_id": "a\ufffd"}
        with pytest.raises(ValueError, match="нужно одно фото"):
            lib.photo_fields(fields, None)
