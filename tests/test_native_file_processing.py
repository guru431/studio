"""Выбор операции документа и границы передачи содержимого."""
import pytest

import documents
import file_tools
import office_read
import office_tools
import table_analysis
from studio_native import core, reference


@pytest.fixture(params=[reference, core])
def engine(request):
    return request.param


def test_csv_preview_office_reading_and_unsupported_action(engine):
    source = b"key,value\none,1\ntwo,2\n"
    files = [("rows.csv", source)]
    readers = documents, office_tools, office_read, table_analysis
    adapters = (None,) * 4
    result = engine.file_dispatch(("table", ".csv", ""), files, {"preview": True}, readers, adapters, None)
    assert result["rows"] == 2 and result["columns"] == ["key", "value"]
    assert engine.file_dispatch(("convert_txt", ".csv", ""), files, {}, readers, adapters, None) == (
        "document.txt", documents.extract(*files[0]).encode())
    with pytest.raises(documents.DocumentError, match="пара форматов"):
        engine.file_dispatch(("unsupported", ".csv", ""), files, {}, readers, adapters, None)
    opts = {"first_rows": 1}
    callbacks = office_read.word, office_read.slides, office_read.book_metadata
    assert engine.office_reading(*files[0], opts, documents, office_tools, callbacks) == office_read.read(*files[0], opts)
    summary = engine.office_report(source, ".csv", {}, True, office_tools, documents,
                                   (table_analysis.number, file_tools.collection))
    assert summary == table_analysis.analyze(source, ".csv", {}, inspect=True)


def test_reader_does_not_expose_parser_details(engine):
    def invalid(ext, data):
        raise KeyError("test contents")

    readers = invalid, None, None, None
    with pytest.raises(documents.DocumentError) as err:
        engine.document_parse("office", b"x", ".epub", readers, 30, documents.DocumentError,
                              (documents.BROKEN, documents.SCAN, documents.TOO_LONG))
    assert str(err.value) == documents.BROKEN
