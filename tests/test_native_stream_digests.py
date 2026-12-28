"""Сверка размеров, сумм и положения открытого файла."""
import hashlib
from io import BytesIO
import zlib

import pytest

from studio_native import core, reference


def test_checksums_read_from_current_position_and_leave_stream_open():
    data = b"abc" * 100001
    digest = hashlib.sha256(data).hexdigest()
    for backend in (core, reference):
        source = BytesIO(b"header" + data)
        source.seek(6)
        assert backend.stream_sha256(source, 256 << 10) == digest
        assert source.tell() == len(data) + 6
        assert backend.stream_zip_sums(source, 100, False) == (0, 0, None)
        for sha in (False, True):
            source.seek(6)
            assert backend.stream_zip_sums(source, 65536, sha) == (zlib.crc32(data), len(data), digest if sha else None)
            assert source.tell() == len(data) + 6


def test_checksum_reader_does_not_ignore_interrupted_file():
    class Failing:
        def read(self, size):
            raise OSError("read")

    for backend in (core, reference):
        with pytest.raises(OSError, match="read"):
            backend.stream_zip_sums(Failing(), 65536, True)
        with pytest.raises(OSError, match="read"):
            backend.stream_sha256(Failing(), 65536)
