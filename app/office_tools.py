"""Document readers and exports. All archive processing is in memory."""
from io import BytesIO
import tarfile
from zipfile import ZipFile

from defusedxml.ElementTree import fromstring

import documents
from studio_native import core

MAX_FILES = 500
MAX_CELLS = 250_000
MAX_EXPANDED = 48 << 20


class Package(ZipFile):
    remaining = MAX_EXPANDED

    def read(self, name):
        return core.office_read_budget(self, name, documents.zip_read_limited)


def workbook_data(data):
    # openpyxl reopens XML streams. Give it only members already read within the budget.
    return core.office_workbook_data(data, package)


def package(data):
    return core.office_package(data, Package, MAX_EXPANDED, documents.DocumentError)


def fb2_book(data):
    return core.office_book_data(data, package, documents.DOC_MAX, documents.DocumentError)


def packed(files, *, limit=MAX_FILES):
    return core.office_zip(files, limit, MAX_EXPANDED, documents.DocumentError)


def unpack(name, data):
    if name.lower().endswith(".zip"):
        with package(data) as z:
            return core.office_unpack(z, MAX_FILES, documents.DocumentError)
    with tarfile.open(fileobj=BytesIO(data), mode="r|*") as archive:
        try:
            return core.tar_contents(archive, MAX_FILES, MAX_EXPANDED, lambda item: archive.extractfile(item).read())
        except OverflowError as exc:
            raise documents.DocumentError(str(exc)) from None


def sheet_rows(data, sheet="", *, all_sheets=False, check_formulas=False, formatted=False):
    from openpyxl import load_workbook
    book, formulas = core.office_sheet_books(workbook_data(data), check_formulas, load_workbook)
    try:
        yield from core.WorkbookRows(book, formulas, sheet, all_sheets, formatted, MAX_CELLS, documents.DocumentError)
    finally:
        book.close()
        if formulas:
            formulas.close()


def table(data, sheet="", *, formatted=False):
    rows = sheet_rows(data, sheet, check_formulas=True, formatted=formatted)
    return core.office_table_entries(rows, MAX_CELLS, documents.DocumentError)


def spreadsheet(rows, *, chart=False, first_value=2, title="", settings=None):
    return core.office_workbook(rows, chart, first_value, title, settings, MAX_CELLS, documents.DocumentError)


def text_rows(text, delimiter=""):
    return core.office_csv_rows(text, delimiter, documents.DocumentError)


def slides(text, heading="", images=()):
    def picture(data):
        return core.office_slide_picture(data, documents.DocumentError)

    return core.office_presentation(text, heading, images, picture, MAX_EXPANDED, documents.DocumentError)


def redline(before, after):
    return core.office_revisions(before, after, documents.DocumentError)


def mail(name, data):
    return core.office_mail(name, data, documents.clean_name)


def extract(suffix, data):
    return core.office_source_text(suffix, data, (sheet_rows, mail, fromstring, package), documents.DocumentError)
