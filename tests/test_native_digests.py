"""Совместимость контрольных сумм сообщений, буферов и блоков файлов."""
import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def test_sha256_preserves_wire_and_storage_formats():
    assert core.sha256_hex(b"abc") == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    for data in (b"", "текст😀".encode(), b"x" * 65535, b"y" * 65536, bytearray(b"abc"), memoryview(b"abcd")[1:]):
        assert core.sha256_hex(data) == reference.sha256_hex(data)
        assert core.sha256_bytes(data) == reference.sha256_bytes(data)
        assert isinstance(core.sha256_bytes(data), bytes)
    for module in reference, core:
        with pytest.raises(BufferError):
            module.sha256_hex(memoryview(b"abcd")[::2])
        with pytest.raises(TypeError):
            module.sha256_bytes("text")
