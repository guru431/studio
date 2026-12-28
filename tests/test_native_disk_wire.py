"""Потоковый ZIP с дескрипторами данных, ограничения и ошибки WebDAV."""
from io import BytesIO
from types import SimpleNamespace
import zipfile

from studio_native import core, reference


def test_streaming_archive_is_byte_compatible_and_readable_by_zipfile():
    def write(backend):
        writer = backend.DiskZip(11)
        chunks = [writer.folder("Диск/", (0, 33)), writer.folder("Диск/empty/", (0, 33))]
        writer.begin("a.txt")
        chunks.append(writer.push(b"hello"))
        chunks.append(writer.push(b" world"))
        chunks.append(writer.finish())
        writer.begin("Диск/пустой.txt")
        chunks.append(writer.finish())
        chunks.append(writer.close())
        return chunks

    chunks = write(core)
    assert chunks == write(reference)
    with zipfile.ZipFile(BytesIO(b"".join(chunks))) as stream:
        assert stream.namelist() == ["Диск/", "Диск/empty/", "a.txt", "Диск/пустой.txt"]
        assert stream.getinfo("Диск/empty/").is_dir()
        assert stream.read("a.txt") == b"hello world"
        assert stream.read("Диск/пустой.txt") == b""
        assert stream.testzip() is None


def test_webdav_zip_budget_survives_file_boundary_and_abort():
    for backend in (core, reference):
        writer = backend.DiskZip(3)
        writer.begin("one")
        assert writer.push(b"ab")
        writer.finish()
        writer.begin("two")
        assert writer.push(b"c")
        assert writer.push(b"x") is None
        assert writer.close() == b""


def test_webdav_download_states_slots_and_account_writes():
    def exercise(backend):
        entries = [(("a",), True), (("file",), False)]
        groups = [entries, entries[:1], entries[1:]]
        choices = [(backend.disk_archive_needed(items), backend.disk_archive_listing(items)) for items in groups]
        queries = [backend.disk_connection_query(42, aid) for aid in (None, 31)]
        queries += [backend.disk_account_write(42, row, b"sealed") for row in (None, {"id": 31})]
        errors = [backend.disk_archive_error(ValueError(reason), selecting)
                  for reason in ("path", "size", "depth") for selecting in (False, True)]
        held = SimpleNamespace(status="ready")
        for cancelled, detail in ((True, None), (False, None), (False, {"message": "отказ"})):
            backend.disk_download_error(held, detail, cancelled)
            errors.append((held.status, held.error))
        slots = set(range(7))
        assert not backend.disk_upload_slot(slots, 3)
        assert backend.disk_upload_slot(slots, 9)
        assert not backend.disk_upload_slot(slots, 8)
        return choices, queries, errors, slots

    assert exercise(core) == exercise(reference)
