"""Потоковый ZIP с единственным открытым файлом и проверкой прав каждого блока."""
import contextlib
import io
from pathlib import Path
import zipfile
import zlib

import pytest

import media
from studio_native import core, reference


@pytest.fixture(params=[reference, core])
def engine(request):
    return request.param


def test_directory_and_file_blocks_keep_path_and_use_one_descriptor(engine):
    path = Path("voice.mp3")
    marker = Path("missing")
    data = b"abcde"
    streams = []

    def read(file):
        if file == marker:
            raise FileNotFoundError()
        assert file == path
        streams.append(io.BytesIO(data))
        return streams[-1], zlib.crc32(data), len(data), None

    contents = [("a/", None, 10), ("a/missing", marker, 12), ("a/голос.mp3", path, 13)]
    with contextlib.closing(engine.MediaArchive(contents, media.ZipWriter(None), read, False, 2, media.StorageError)) as archive:
        assert not streams
        folder, header = next(archive)
        assert folder is None and not streams
        key, record = next(archive)
        assert key == path and len(streams) == 1 and streams[0].tell() == 0
        blocks = list(archive)
        assert blocks[:-1] == [(path, b"ab"), (path, b"cd"), (path, b"e")]
        assert blocks[-1][0] is None and streams[0].closed
    content = header + record + b"".join(chunk for _, chunk in blocks)
    with zipfile.ZipFile(io.BytesIO(content)) as packed:
        assert packed.namelist() == ["a/", "a/голос.mp3"]
        assert packed.read("a/голос.mp3") == data


def test_close_and_short_read_release_handle_without_opening_next_member(engine):
    streams = []

    def read(_):
        streams.append(io.BytesIO(b"ab"))
        return streams[-1], 0, 3, None

    def missing(_):
        raise FileNotFoundError("sensitive path")

    entries = [("a", Path("one"), 10), ("b", Path("two"), 11)]
    archive = engine.MediaArchive(entries, media.ZipWriter(None), read, False, 2, media.StorageError)
    next(archive)
    archive.close()
    assert len(streams) == 1 and streams[0].closed and list(archive) == []
    archive = engine.MediaArchive(entries, media.ZipWriter(None), read, False, 2, media.StorageError)
    with pytest.raises(OSError):
        list(archive)
    assert len(streams) == 2 and streams[1].closed and list(archive) == []
    archive = engine.MediaArchive(entries, media.ZipWriter(None), missing, True, 2, media.StorageError)
    with pytest.raises(media.StorageError, match="файл архива не найден"):
        next(archive)


def test_http_generator_close_releases_open_descriptor_before_next_block():
    streams = []

    def open_file(path):
        streams.append(io.BytesIO(b"payload"))
        return streams[-1]

    path = Path("one")
    chunks = media._zip_chunks([("one", path, 1), ("two", Path("two"), 2)], None, opener=open_file)
    assert next(chunks)[0] == path and not streams[0].closed
    chunks.close()
    assert len(streams) == 1 and streams[0].closed
