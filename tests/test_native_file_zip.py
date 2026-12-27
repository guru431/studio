"""Проверка ZIP обычной читалкой и сопоставление служебных записей с zipfile."""
import io
import zipfile

import pytest

from studio_native import core, reference


def test_project_files_zip_stored():
    payload = b"abc" * 25000
    outputs = []
    for impl in (reference, core):
        writer = impl.StoredZip(100000)
        for name, data in [("тест/", b""), ("тест/data.bin", payload), ("empty.txt", b"")]:
            writer.add(name, data, 1700000000)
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
        outputs.append(raw)
    assert outputs[0] == outputs[1]


def test_zip_includes_header_and_central_directory_in_limit():
    for impl in (reference, core):
        writer = impl.StoredZip(100)
        writer.add("x", b"", 1700000000)
        assert len(writer.finish()) == 100
        writer = impl.StoredZip(99)
        writer.add("x", b"", 1700000000)
        with pytest.raises(OverflowError, match="size"):
            writer.finish()
        writer = impl.StoredZip(4)
        with pytest.raises(OverflowError, match="size"):
            writer.add("x", b"12345", 1700000000)
