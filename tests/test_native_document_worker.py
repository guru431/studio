"""Обмен с обработчиком документов и полная подготовка электронной таблицы."""
from io import BytesIO
from types import SimpleNamespace
from zipfile import ZipFile, ZIP_BZIP2, ZIP_DEFLATED

import pytest
from starlette.responses import Response

import documents
from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def test_worker_round_trip_does_not_mix_header_and_binary():
    files = [("раз\nдва.txt", b"\nabc\xfe\xff"), ("два.txt", b"\0")]
    for kind, args in (("text", ()), ("fb2", ()), ("kb_pdf", ()), ("pdf_scan_pages", ()), ("pdf_layer_pages", ()),
                       ("files", ("convert", {"target": "txt"})), ("pdf", ("split", "3,2", 90, False))):
        raw = core.document_packet(kind, args, files)
        def request(module):
            data = BytesIO(raw)
            result = module.document_job_input(data.readline(), data.read)
            assert not data.read()
            return result
        assert request(core) == request(reference)
    for kind, value in (("text", "ё\n🙂"), ("fb2", b"abc"), ("pdf", (b"\n", "a.pdf")), ("pdf", {"pages": 2}),
                        ("files", Response(b"\xff", headers={"x-test": "abc"})),
                        ("error", documents.DocumentError("не удалось", 409))):
        line, body = core.document_job_output(kind, value, Response)
        assert (line, body) == reference.document_job_output(kind, value, Response)
        mode, metadata, data = core.document_reply(line + body)
        if kind == "error":
            with pytest.raises(documents.DocumentError) as err:
                core.document_job_value(mode, metadata, data, Response, documents.DocumentError)
            assert err.value.status == 409 and str(err.value) == "не удалось"
        else:
            result = core.document_job_value(mode, metadata, data, Response, documents.DocumentError)
            if kind == "files":
                assert result.headers == value.headers and result.body == value.body
            else:
                assert result == value


def test_zip_budget_and_details_are_checked_before_reading():
    with ZipFile(BytesIO(), "w") as archive:
        archive.writestr("a", b"ab", compress_type=ZIP_DEFLATED)
        archive.writestr("b", b"x", compress_type=ZIP_BZIP2)
        for module in (reference, core):
            assert module.document_zip_entry(archive, "a", 2) is archive.getinfo("a")
            assert module.document_zip_entry(archive, archive.getinfo("a"), 1) is None
            assert module.document_zip_entry(archive, "b", 50) is None
            assert module.office_reader("X.XLSX", {"first_rows": "7"}, ValueError) == (".xlsx", 7)
            with pytest.raises(ValueError, match="10 000"):
                module.office_reader("X.tsv", {"first_rows": "10001"}, ValueError)
    for ext in (".pdf", ".docx", ".txt", ".eml", ".zip"):
        assert core.document_reader(ext, documents.SUFFIXES) == reference.document_reader(ext, documents.SUFFIXES)
    args = ("первая\fвторая", 2, SimpleNamespace, (1000, 50, 25, 9))
    assert core.office_djvu(*args) == reference.office_djvu(*args)
    assert core.document_pdf_text(["", "a", "", "б"]) == "a\n\nб"


def test_table_output_and_json_objects_match_the_reference():
    text = '  [{"a":"один","b":1},{"a":"два","b":2}]'
    assert core.table_objects(text, "", 100) == reference.table_objects(text, "", 100)
    assert core.table_objects(text, ",", 100) is None
    with pytest.raises(ValueError, match="массив JSON"):
        core.table_objects("[{", "", 100)
    values = [["a", "b"], ["один", "1"], ["два", "2"]]
    for book in (False, True):
        for inspect in (False, True):
            rows = [("Лист", n, r) for n, r in enumerate(values, 1)] if book else values
            opts = {"metric": "b", "group": "a", "sort": "b"}
            args = (rows, book, opts, inspect, 100)
            assert core.table_output(*args, core.table_number) == reference.table_output(*args, reference.table_number)
