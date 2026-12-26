"""Document readers and exports. All archive processing is in memory."""
import csv
from email import policy
from email.parser import BytesParser
from io import BytesIO
import tarfile
import textwrap
from zipfile import ZipFile, ZIP_DEFLATED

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
    output = BytesIO()
    with package(data) as source, ZipFile(output, "w", ZIP_DEFLATED) as target:
        for member in source.infolist():
            if not member.is_dir():
                target.writestr(member.filename, source.read(member))
    return output.getvalue()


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
    stream = BytesIO()
    names = core.PackageNames(limit, MAX_EXPANDED)
    with ZipFile(stream, "w", ZIP_DEFLATED) as archive:
        for name, body in files:
            try:
                normalized = names.add(name, len(body))
            except ValueError as exc:
                raise documents.DocumentError(str(exc)) from None
            archive.writestr(normalized, body)
    if not names.count:
        raise documents.DocumentError("в архиве нет файлов")
    return stream.getvalue()


def unpack(name, data):
    if name.lower().endswith(".zip"):
        with package(data) as z:
            try:
                entries = core.zip_entries(z.infolist(), MAX_FILES)
            except ValueError as exc:
                raise documents.DocumentError(str(exc)) from None
            return [(path, z.read(member)) for path, member in entries]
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
    budget = MAX_CELLS
    try:
        if check_formulas:
            formulas = load_workbook(BytesIO(data), read_only=True, keep_links=False)
        for tab in (book.worksheets if all_sheets else [book[sheet] if sheet else book.worksheets[0]]):
            # Ignore a stale dimension in an exported worksheet. Count even missing rows.
            tab.reset_dimensions()
            formula_rows = None
            if formulas:
                raw = formulas[tab.title]
                raw.reset_dimensions()
                formula_rows = raw.iter_rows()
            for n, cells in enumerate(tab.iter_rows(), 1):
                try:
                    budget, values = core.excel_row(cells, formula_rows, tab.title, budget, formatted)
                except ValueError as exc:
                    raise documents.DocumentError(str(exc)) from None
                if values is not None:
                    yield tab.title, n, values
    finally:
        book.close()
        if formulas:
            formulas.close()


def table(data, sheet="", *, formatted=False):
    rows = [r for _, _, r in sheet_rows(data, sheet, check_formulas=True, formatted=formatted)]
    try:
        return core.table_entries(rows, MAX_CELLS)
    except ValueError as exc:
        raise documents.DocumentError(str(exc)) from None


def spreadsheet(rows, *, chart=False, first_value=2, title="", settings=None):
    from openpyxl import Workbook
    from openpyxl.chart import BarChart, LineChart, PieChart, Reference
    book = Workbook()
    tab = book.active
    try:
        rows, widths = core.sheet_plan(rows, title, MAX_CELLS)
    except ValueError as exc:
        raise documents.DocumentError(str(exc)) from None
    if title:
        tab.title = title
    placement = core.write_sheet(tab, rows, widths, chart, first_value)
    if placement:
        last, max_row, anchor = placement
        graph = {"pie": PieChart, "line": LineChart}.get(chart, BarChart)()
        graph.title = str(tab.cell(1, first_value).value)
        graph.add_data(Reference(tab, min_col=first_value, max_col=last, min_row=1,
                                 max_row=max_row), titles_from_data=True)
        graph.set_categories(Reference(tab, min_col=1, min_row=2, max_row=max_row))
        tab.add_chart(graph, anchor)
    if settings:
        info = book.create_sheet("Условия")
        for key, value in settings:
            info.append([key, value])
        info.column_dimensions["A"].width = 20
        info.column_dimensions["B"].width = 64
    out = BytesIO()
    book.save(out)
    return out.getvalue()


def text_rows(text, delimiter=""):
    try:
        return core.text_rows(text, delimiter if isinstance(delimiter, str) else "", csv.field_size_limit())
    except csv.Error:
        raise documents.DocumentError("проверьте разделитель и число столбцов в каждой строке") from None
    except ValueError as exc:
        raise documents.DocumentError(str(exc)) from None


def slides(text, heading="", images=()):
    from pptx import Presentation
    from pptx.util import Inches, Pt
    from PIL import Image, ImageOps
    deck = Presentation()
    deck.slide_width = Inches(13 + 1/3)
    deck.slide_height = Inches(7.5)
    available = dict(images)
    if len(available) != len(images):
        raise documents.DocumentError("укажите разные имена иллюстраций")
    try:
        plan = core.slide_plan(text, heading, available, textwrap.wrap)
    except ValueError as exc:
        raise documents.DocumentError(str(exc)) from None
    picture_sizes = {}
    for is_title, title, notes, lines, picture in plan:
        slide = deck.slides.add_slide(deck.slide_layouts[0 if is_title else 1])
        slide.shapes.title.text = title
        slide.shapes.title.width = Inches(12)
        if notes:
            slide.notes_slide.notes_text_frame.text = notes
        area = slide.placeholders[1]
        area.width = Inches(12)
        frame = area.text_frame
        for index, (level, part) in enumerate(lines):
            paragraph = frame.add_paragraph() if index else frame.paragraphs[0]
            paragraph.text, paragraph.level = part, level
        if picture:
            area.width = Inches(6.7)
            with Image.open(BytesIO(available[picture]), formats=("PNG", "JPEG", "WEBP")) as img:
                if img.width * img.height > 20_000_000:
                    raise documents.DocumentError("уменьшите иллюстрацию до 20 мегапикселей")
                img.thumbnail((1600, 1600))
                bitmap = ImageOps.exif_transpose(img)
                out = BytesIO()
                bitmap.save(out, format="PNG")
                try:
                    placement = core.slide_picture(picture_sizes, picture, out.tell(), MAX_EXPANDED, bitmap.size)
                except ValueError as exc:
                    raise documents.DocumentError(str(exc)) from None
                slide.shapes.add_picture(out, *map(Inches, placement))
        for p in frame.paragraphs:
            p.font.size = Pt(19)

    out = BytesIO()
    deck.save(out)
    return out.getvalue()


def redline(before, after):
    from docx import Document
    from docx.oxml import parse_xml
    try:
        body, count, pairs = core.revision_xml(before, after)
    except ValueError as exc:
        if str(exc) == "недопустимый знак XML":
            raise
        raise documents.DocumentError(str(exc)) from None
    doc = Document()
    doc._element.body[:0] = list(parse_xml(body))
    out = BytesIO()
    doc.save(out)
    return out.getvalue(), count, pairs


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
        return "\n".join([text, *(n for n, _ in files)])
    if suffix == ".fb2":
        return core.fb2_text(fromstring(data))
    with package(data) as archive:
        if suffix == ".pptx":
            return "\n\n".join(core.slide_sections(archive.namelist(), lambda p: fromstring(archive.read(p)), False))
        root = fromstring(archive.read("META-INF/container.xml")).find(".//{*}rootfile").get("full-path")
        book = fromstring(archive.read(root))
        try:
            pages = core.epub_sections(root, book)
        except ValueError as exc:
            raise documents.DocumentError(str(exc)) from None
        return "\n\n".join(" ".join(fromstring(archive.read(path)).itertext()) for path in pages)
