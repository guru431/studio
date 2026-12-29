"""Проверка контрольных сумм сообщений, буферов и блоков файлов."""
import pytest

from studio_native import core


def test_sha256_preserves_wire_and_storage_formats(golden):
    assert core.sha256_hex(b"abc") == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    for data in (b"", "текст😀".encode(), b"x" * 65535, b"y" * 65536, bytearray(b"abc"), memoryview(b"abcd")[1:]):
        golden.check("sha256_hex", core.sha256_hex(data))
        golden.check("sha256_bytes", core.sha256_bytes(data))
        assert isinstance(core.sha256_bytes(data), bytes)
    with pytest.raises(BufferError):
        core.sha256_hex(memoryview(b"abcd")[::2])
    with pytest.raises(TypeError):
        core.sha256_bytes("text")
