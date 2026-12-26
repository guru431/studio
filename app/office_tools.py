"""Document readers and exports. All archive processing is in memory."""
import csv
from email import policy
from email.parser import BytesParser
from io import BytesIO
import re
import tarfile
import textwrap
from zipfile import ZipFile, ZIP_DEFLATED

from defusedxml.ElementTree import fromstring

import documents
from studio_native import core

MAX_FILES = 500
MAX_CELLS = 250_000
MAX_EXPANDED = 48 << 20
FIELD = re.compile(r"{{\s*([^{}\n]+?)\s*}}")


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
    if (len(entries) > 4000 or sum(f.file_size for f in entries) > MAX_EXPANDED
            or len({f.filename for f in entries}) != len(entries)):
        raise documents.DocumentError("слишком большой объём распакованных данных")
    return archive


def fb2_book(data):
    with package(data) as archive:
        books = [entry for entry in archive.infolist() if entry.filename.lower().endswith(".fb2")]
        if len(books) != 1 or books[0].file_size > documents.DOC_MAX:
            raise documents.DocumentError("ожидается один файл FB2 до 20 МиБ")
        return archive.read(books[0])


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
            entries = [f for f in z.infolist() if not f.is_dir()]
            if len(entries) > MAX_FILES:
                raise documents.DocumentError("архив превышает лимит")
            return [(f.filename.replace("\\", "/"), z.read(f)) for f in entries]
    result = []
    size = 0
    with tarfile.open(fileobj=BytesIO(data), mode="r|*") as archive:
        for i, item in enumerate(archive):
            size += item.size
            if i >= MAX_FILES or size > MAX_EXPANDED or item.size < 0:
                raise documents.DocumentError("архив превышает лимит")
            if item.isfile():
                result.append((item.name.removeprefix("./"), archive.extractfile(item).read()))
            elif not item.isdir():
                raise documents.DocumentError("архив содержит ссылки или специальные файлы")
    return result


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
    from openpyxl.utils import get_column_letter
    book = Workbook()
    tab = book.active
    try:
        rows, widths = core.sheet_plan(rows, title, MAX_CELLS)
    except ValueError as exc:
        raise documents.DocumentError(str(exc)) from None
    if title:
        tab.title = title
    for i, row in enumerate(rows, 1):
        for j, value in enumerate(row, 1):
            cell = tab.cell(i, j, value)
            if isinstance(value, str):
                cell.data_type = "s"
    for j, width in enumerate(widths, 1):
        tab.column_dimensions[get_column_letter(j)].width = width
    tab.freeze_panes = "A2"
    tab.auto_filter.ref = tab.dimensions
    if chart and tab.max_row > 1 and tab.max_column >= first_value:
        graph = {"pie": PieChart, "line": LineChart}.get(chart, BarChart)()
        graph.title = str(tab.cell(1, first_value).value)
        last = first_value if chart == "pie" else min(tab.max_column, first_value + 19)
        graph.add_data(Reference(tab, min_col=first_value, max_col=last, min_row=1,
                                 max_row=min(501, tab.max_row)), titles_from_data=True)
        graph.set_categories(Reference(tab, min_col=1, min_row=2, max_row=min(501, tab.max_row)))
        tab.add_chart(graph, get_column_letter(min(16384, tab.max_column + 2)) + "2")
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
                picture_sizes[picture] = out.tell()
                if sum(picture_sizes.values()) > MAX_EXPANDED:
                    raise documents.DocumentError("слишком большой объём распакованных данных")
                scale = min(4.4 / bitmap.width, 4.8 / bitmap.height)
                w, h = bitmap.width * scale, bitmap.height * scale
                slide.shapes.add_picture(out, Inches(10.2 - w/2), Inches(4.15 - h/2), Inches(w), Inches(h))
        for p in frame.paragraphs:
            p.font.size = Pt(19)

    out = BytesIO()
    deck.save(out)
    return out.getvalue()


def redline(before, after):
    from docx import Document
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    try:
        paragraphs, count, pairs = core.revision_plan(before, after)
    except ValueError as exc:
        raise documents.DocumentError(str(exc)) from None
    doc = Document()
    revision = 0

    def change(p, action, line):
        nonlocal revision
        mark = OxmlElement("w:" + action)
        mark.set(qn("w:id"), str(revision))
        mark.set(qn("w:author"), "Studio")
        revision += 1
        run = p.add_run(line)._r
        if action == "del":
            for t in run.iter(qn("w:t")):
                t.tag = qn("w:delText")
        mark.append(run)
        p._p.append(mark)

    for plain, runs in paragraphs:
        if plain is not None:
            doc.add_paragraph(plain)
            continue
        p = doc.add_paragraph()
        for action, text in runs:
            if action == "equal":
                p.add_run(text)
            else:
                change(p, action, text)
    out = BytesIO()
    doc.save(out)
    return out.getvalue(), count, pairs


def mail(name, data):
    if name.lower().endswith(".msg"):
        import olefile
        with olefile.OleFileIO(BytesIO(data)) as msg:
            def prop(tag, prefix=""):
                for kind, enc in (("001F", "utf-16-le"), ("001E", "cp1251"), ("0102", None)):
                    key = prefix + "__substg1.0_" + tag + kind
                    if msg.exists(key):
                        raw = msg.openstream(key).read()
                        return raw.decode(enc, "replace").rstrip("\x00") if enc else raw
                return ""
            from datetime import datetime, timedelta, timezone
            from lxml.html import fromstring as html
            sent = ""
            if msg.exists("__properties_version1.0"):
                props = msg.openstream("__properties_version1.0").read()
                if (micros := core.sent_micros(props)) is not None:
                    sent = (datetime(1601, 1, 1, tzinfo=timezone.utc) + timedelta(microseconds=micros)).isoformat()
            content = prop("1000")
            if not content and (markup := prop("1013")):
                content = html(markup).text_content()
            text = core.mail_text({"From": prop("0C1A"), "To": prop("0E04"), "Cc": prop("0E03"),
                                   "Date": sent, "Subject": prop("0037")}, content)
            folders = core.attachment_folders(msg.listdir())
            files = [(prop("3707", f) or prop("3704", f), prop("3701", f)) for f in folders]
    else:
        msg = BytesParser(policy=policy.default).parsebytes(data)
        body = msg.get_body(preferencelist=("plain", "html"))
        content = body.get_content() if body else ""
        if body and body.get_content_type() == "text/html":
            from lxml.html import fromstring as html
            content = html(content).text_content()
        text = core.mail_text(msg, content)
        files = [(p.get_filename(), raw if (raw := p.get_payload(decode=True)) is not None else p.as_bytes())
                 for p in msg.walk() if p.get_filename() or p.is_attachment()]
    return text, core.mail_files(files, documents.clean_name)


def extract(suffix, data):
    if suffix == ".xlsx":
        return core.sheet_text(sheet_rows(data, all_sheets=True), None)
    if suffix in (".eml", ".msg"):
        text, files = mail(suffix, data)
        return "\n".join([text, *(n for n, _ in files)])
    if suffix == ".fb2":
        return "\n".join("".join(p.itertext()) for p in fromstring(data).findall(".//{*}p"))
    with package(data) as archive:
        if suffix == ".pptx":
            slides = core.slide_paths(archive.namelist())
            return "\n\n".join("\n".join(t.text or "" for t in fromstring(archive.read(p)).findall(".//{*}t"))
                               for p in slides)
        root = fromstring(archive.read("META-INF/container.xml")).find(".//{*}rootfile").get("full-path")
        book = fromstring(archive.read(root))
        items = {t.get("id"): t.get("href") for t in book.findall(".//{*}item")}
        ids = [ref.get("idref") for ref in book.findall(".//{*}itemref")]
        try:
            pages = core.epub_pages(root, items, ids)
        except ValueError as exc:
            raise documents.DocumentError(str(exc)) from None
        return "\n\n".join(" ".join(fromstring(archive.read(path)).itertext()) for path in pages)
