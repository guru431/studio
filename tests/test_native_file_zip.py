"""Проверка ZIP обычной читалкой и сопоставление служебных записей с zipfile."""
import io
import zipfile

import pytest

from studio_native import core


def test_project_files_zip_stored(golden):
    from datetime import datetime
    created = datetime(2023, 11, 15, 1, 13, 20).timestamp()
    payload = b"abc" * 25000
    writer = core.StoredZip(100000)
    for name, data in [("тест/", b""), ("тест/data.bin", payload), ("empty.txt", b"")]:
        writer.add(name, data, created)
    raw = writer.finish()
    assert writer.finish() == raw
    with pytest.raises(ValueError, match="closed"):
        writer.add("late", b"", 1700000000)
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        assert archive.namelist() == ["тест/", "тест/data.bin", "empty.txt"]
        assert archive.testzip() is None
        assert archive.read("тест/data.bin") == payload
        assert archive.getinfo("тест/").is_dir()
        assert archive.getinfo("тест/data.bin").external_attr >> 16 == 0o600
    golden.check("archive", raw)


def test_zip_includes_header_and_central_directory_in_limit():
    writer = core.StoredZip(100)
    writer.add("x", b"", 1700000000)
    assert len(writer.finish()) == 100
    writer = core.StoredZip(99)
    writer.add("x", b"", 1700000000)
    with pytest.raises(OverflowError, match="size"):
        writer.finish()
    writer = core.StoredZip(4)
    with pytest.raises(OverflowError, match="size"):
        writer.add("x", b"12345", 1700000000)
