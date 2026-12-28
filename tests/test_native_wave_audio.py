"""Совместимость WAV с установленным wave, включая отбрасывание метаданных и обрывы."""
import struct
import wave

import pytest

from studio_native import core, reference


def chunk(tag, data):
    return tag + struct.pack("<I", len(data)) + data + bytes(len(data) % 2)


def recording(data, width=2, channels=1, rate=8000, codec=1):
    block = width * channels
    fmt = struct.pack("<HHIIHH", codec, channels, rate, rate * block, block, width * 8)
    if codec == 0xfffe:
        pcm = bytes.fromhex("0100000000001000800000aa00389b71")
        fmt += struct.pack("<HHI", 22, width * 8, 0) + pcm
    return chunk(b"RIFF", b"WAVE" + chunk(b"JUNK", b"tag") + chunk(b"fmt ", fmt) + chunk(b"LIST", b"note")
                 + chunk(b"data", data) + chunk(b"INFO", b"tail"))


def compare(name, *args):
    try:
        expected = getattr(reference, name)(*args)
    except (ValueError, EOFError, wave.Error) as err:
        with pytest.raises(type(err)):
            getattr(core, name)(*args)
        return None
    assert getattr(core, name)(*args) == expected
    return expected


def test_pcm_formats_and_frame_limits():
    for width in range(1, 5):
        for channels in (1, 2):
            data = b"\x7f" * (width * channels * 4001)
            raw = recording(data, width, channels)
            cleaned = compare("wave_clean", raw, True)
            assert cleaned[:4] == b"RIFF" and cleaned[36:40] == b"data" and cleaned[44:] == data
    for frames in (0, 3999, 4000, 120000, 120001):
        data = bytes(frames * 2)
        assert bool(compare("wave_clean", recording(data), True)) == (4000 <= frames <= 120000)


def test_partial_headers_unusual_encodings_and_truncated_data(tmp_path):
    payload = bytes(8000)
    raw = recording(payload)
    path = tmp_path / "voice.wav"
    for data in (b"", raw[:11], raw[:38], raw[:-100], recording(payload, codec=3),
                 recording(payload, codec=0xfffe), recording(payload + b"x"), recording(payload, rate=2000)):
        path.write_bytes(data)
        compare("wave_clean", data, False)
        compare("wave_audible", path, 0.5)


def test_audibility_uses_quarter_seconds_and_final_partial_block(tmp_path):
    path = tmp_path / "voice.wav"
    for loud in (0, 1, 2):
        payload = bytearray(40002)
        for block in range(loud):
            offset = len(payload) - 2 - block * 4000
            payload[offset:offset + 2] = b"\xff\x07"
        path.write_bytes(recording(bytes(payload)))
        assert compare("wave_audible", path, 2.5) == (loud >= 2)
        assert not compare("wave_audible", path, 10)
