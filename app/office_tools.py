"""Document readers and exports. All archive processing is in memory."""
import csv
from email import policy
from email.parser import BytesParser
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
        raw = documents.zip_read_limited(self, name, self.remaining)
        self.remaining -= len(raw)
        return raw


def workbook_data(data):
    # openpyxl reopens XML streams. Give it only members already read within the budget.
    with package(data) as source:
        return core.office_zip_copy(source)


def package(data):
    archive = Package(BytesIO(data))
    entries = archive.infolist()
    try:
        core.check_package(entries, MAX_EXPANDED)
    except ValueError as exc:
        raise documents.DocumentError(str(exc)) from None
    return archive


def fb2_book(data):
    with package(data) as archive:
        try:
            book = core.fb2_entry(archive.infolist(), documents.DOC_MAX)
        except ValueError as exc:
            raise documents.DocumentError(str(exc)) from None
        return archive.read(book)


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
    data = workbook_data(data)
    book = load_workbook(BytesIO(data), read_only=True, data_only=True, keep_links=False)
    formulas = None
    try:
        if check_formulas:
            formulas = load_workbook(BytesIO(data), read_only=True, keep_links=False)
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
    try:
        return core.text_rows(text, delimiter if isinstance(delimiter, str) else "", csv.field_size_limit())
    except csv.Error:
        raise documents.DocumentError("проверьте разделитель и число столбцов в каждой строке") from None
    except ValueError as exc:
        raise documents.DocumentError(str(exc)) from None


def slides(text, heading="", images=()):
    from PIL import Image

    def picture(data):
        with Image.open(BytesIO(data), formats=("PNG", "JPEG", "WEBP")) as img:
            output = BytesIO()
            size = core.office_slide_image(img, output)
            if size is None:
                raise documents.DocumentError("уменьшите иллюстрацию до 20 мегапикселей")
            return output, size

    return core.office_presentation(text, heading, images, picture, MAX_EXPANDED, documents.DocumentError)


def redline(before, after):
    return core.office_revisions(before, after, documents.DocumentError)


def mail(name, data):
    if name.lower().endswith(".msg"):
        import olefile
        with olefile.OleFileIO(BytesIO(data)) as msg:
            return core.outlook_mail(msg, documents.clean_name)
    msg = BytesParser(policy=policy.default).parsebytes(data)
    return core.mime_mail(msg, documents.clean_name)


def extract(suffix, data):
    if suffix == ".xlsx":
        return core.sheet_text(sheet_rows(data, all_sheets=True), None)
    if suffix in (".eml", ".msg"):
        text, files = mail(suffix, data)
        return core.office_mail_text(text, files)
    if suffix == ".fb2":
        return core.fb2_text(fromstring(data))
    with package(data) as archive:
        if suffix == ".pptx":
            return "\n\n".join(core.office_slide_text(archive, False, fromstring))
        return core.office_epub(archive, fromstring, False, documents.DocumentError)
