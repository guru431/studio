"""Document readers and exports. All archive processing is in memory."""
import csv
import difflib
from email import policy
from email.parser import BytesParser
from io import BytesIO, StringIO
import posixpath
import re
import tarfile
import textwrap
from urllib.parse import unquote
from zipfile import ZipFile, ZIP_DEFLATED

from defusedxml.ElementTree import fromstring

import documents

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


def packed(files):
    stream = BytesIO()
    seen = set()
    size = 0
    with ZipFile(stream, "w", ZIP_DEFLATED) as archive:
        for name, body in files:
            parts = name.replace("\\", "/").split("/")
            if any(not p or p in {".", ".."} or ":" in p or "\x00" in p for p in parts):
                raise documents.DocumentError("недопустимый путь в архиве")
            size += len(body)
            normalized = "/".join(parts)
            if normalized.casefold() in seen or len(seen) >= MAX_FILES or size > MAX_EXPANDED:
                raise documents.DocumentError("слишком много данных или повтор имени")
            seen.add(normalized.casefold())
            archive.writestr(normalized, body)
    if not seen:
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


def sheet_rows(data, sheet="", *, all_sheets=False, check_formulas=False):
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
            if formulas:
                raw = formulas[tab.title]
                raw.reset_dimensions()
                formula_rows = raw.iter_rows()
            for n, row in enumerate(tab.iter_rows(values_only=True), 1):
                budget -= max(len(row), 1)
                if budget < 0:
                    raise documents.DocumentError("больше 250 000 ячеек")
                if formulas:
                    missing = [c.coordinate for c, value in zip(next(formula_rows), row)
                               if value is None and c.data_type == "f"]
                    if missing:
                        raise documents.DocumentError(f"{tab.title} · {', '.join(missing[:10])}: "
                                                      "пересчитайте формулы и сохраните книгу")
                if any(c is not None for c in row):
                    yield tab.title, n, ["" if c is None else str(c) for c in row]
    finally:
        book.close()
        if formulas:
            formulas.close()


def table(data, sheet=""):
    rows = [r for _, _, r in sheet_rows(data, sheet, check_formulas=True)]
    if not rows:
        raise documents.DocumentError("пустой лист")
    header = [s.strip() for s in rows[0]]
    if not all(header) or len(set(header)) != len(header):
        raise documents.DocumentError("в первой строке нужны уникальные имена столбцов")
    if len(header) * len(rows) > MAX_CELLS:
        raise documents.DocumentError("слишком большая таблица")
    return header, [dict(zip(header, row + [""] * max(0, len(header) - len(row)))) for row in rows[1:]]


def spreadsheet(rows, *, chart=False, first_value=2, title="", settings=None):
    from openpyxl import Workbook
    from openpyxl.chart import BarChart, LineChart, PieChart, Reference
    from openpyxl.utils import get_column_letter
    book = Workbook()
    tab = book.active
    if title:
        if len(title) > 31 or re.search(r"[\\/?*:\[\]]", title):
            raise documents.DocumentError("проверьте имя листа Excel")
        tab.title = title
    count = 0
    for i, row in enumerate(rows, 1):
        count += len(row)
        if count > MAX_CELLS or len(row) > 16384:
            raise documents.DocumentError("слишком большая таблица")
        for j, value in enumerate(row, 1):
            if isinstance(value, str) and len(value) > 32767:
                raise documents.DocumentError("слишком длинный текст ячейки")
            cell = tab.cell(i, j, value)
            if isinstance(value, str):
                cell.data_type = "s"
            if i <= 100:
                col = tab.column_dimensions[cell.column_letter]
                col.width = min(60, max(col.width, len(str(value)) + 3))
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
    def parse(char):
        return [r for r in csv.reader(StringIO(text), delimiter=char, strict=True) if r]

    choices = ("\t", ";", "|", ",")
    if delimiter in choices:
        rows = parse(delimiter)
    else:
        matches = []
        for char in choices:
            try:
                trial = parse(char)
            except csv.Error:
                continue
            if trial and len(trial[0]) > 1 and all(len(r) == len(trial[0]) for r in trial):
                matches.append(char)
        if len(matches) > 1:
            raise documents.DocumentError("укажите разделитель столбцов")
        if not matches and any(char in text for char in choices):
            raise documents.DocumentError("проверьте разделитель и число столбцов в каждой строке")
        rows = parse(matches[0] if matches else "\t")
    if not rows or any(len(r) != len(rows[0]) for r in rows):
        raise documents.DocumentError("проверьте число столбцов в каждой строке")
    return rows


def slides(text, heading="", images=()):
    from pptx import Presentation
    from pptx.util import Inches, Pt
    from PIL import Image, ImageOps
    deck = Presentation()
    available = dict(images)
    if len(available) != len(images):
        raise documents.DocumentError("укажите разные имена иллюстраций")
    title = heading[:90]
    lines = []
    picture = None
    picture_sizes = {}

    def flush():
        nonlocal picture
        slide = deck.slides.add_slide(deck.slide_layouts[1])
        slide.shapes.title.text = title or str(len(deck.slides))
        area = slide.placeholders[1]
        frame = area.text_frame
        frame.text = "\n".join(re.sub(r"^[-*]\s+", "• ", part) for part in lines)
        if picture:
            area.width = Inches(4.3)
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
                slide.shapes.add_picture(out, Inches(7.25 - w/2), Inches(4.15 - h/2), Inches(w), Inches(h))
            picture = None
        for p in frame.paragraphs:
            p.font.size = Pt(19)
        if len(deck.slides) > 120:
            raise documents.DocumentError("больше 120 слайдов — сократите текст")

    for line in text.splitlines():
        if not line.strip():
            continue
        image = re.fullmatch(r"!\[[^\]]*]\(([^)]+)\)", line.strip())
        if image:
            if image[1] not in available:
                raise documents.DocumentError("добавьте иллюстрацию с указанным именем")
            if picture:
                flush()
                lines = []
            picture = image[1]
            title = title or image[1][:90]
            continue
        if line.strip() == "---":
            if title:
                flush()
                title, lines = "", []
            continue
        if not title or line.startswith("#"):
            if title:
                flush()
            title, lines = line.strip("# ")[:90], []
            line = line.strip("# ")[90:]
        for part in textwrap.wrap(line, 54):
            if len(lines) == 9:
                flush()
                lines = []
            lines.append(part)
    if not title:
        raise documents.DocumentError("нет текста для презентации")
    flush()
    out = BytesIO()
    deck.save(out)
    return out.getvalue()


def redline(before, after):
    from docx import Document
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    doc = Document()
    a, b = before.splitlines(), after.splitlines()
    if len(a) + len(b) > 20000:
        raise documents.DocumentError("слишком много строк для сравнения")
    revision = 0
    for op, i, j, k, end in difflib.SequenceMatcher(None, a, b).get_opcodes():
        if op == "equal":
            for line in a[i:j]:
                doc.add_paragraph(line)
            continue
        for action, lines in (("del", a[i:j]), ("ins", b[k:end])):
            for line in lines:
                p = doc.add_paragraph()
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
    out = BytesIO()
    doc.save(out)
    return out.getvalue()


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
            text = "\n".join(str(prop(k)) for k in ("0C1A", "0E04", "0E03", "0037", "1000"))
            folders = sorted({p[0] + "/" for p in msg.listdir() if p[0].startswith("__attach_version1.0_")})
            files = [(prop("3707", f) or prop("3704", f), prop("3701", f)) for f in folders]
    else:
        msg = BytesParser(policy=policy.default).parsebytes(data)
        body = msg.get_body(preferencelist=("plain", "html"))
        content = body.get_content() if body else ""
        if body and body.get_content_type() == "text/html":
            from lxml.html import fromstring as html
            content = html(content).text_content()
        text = "\n".join([*(f"{k}: {msg.get(k, '')}" for k in ("From", "To", "Cc", "Date", "Subject")), "", content])
        files = [(p.get_filename(), raw if (raw := p.get_payload(decode=True)) is not None else p.as_bytes())
                 for p in msg.walk() if p.get_filename() or p.is_attachment()]
    return text, [(f"{i}-{documents.clean_name(str(n or 'file'))}", raw)
                  for i, (n, raw) in enumerate(files, 1) if isinstance(raw, bytes)]


def extract(suffix, data):
    if suffix == ".xlsx":
        clean = lambda s: re.sub(r"[\r\n\t]+", " ", s)
        return "\n".join(f"{clean(sheet)} [{n}] " + "\t".join(map(clean, row))
                         for sheet, n, row in sheet_rows(data, all_sheets=True))
    if suffix in (".eml", ".msg"):
        text, files = mail(suffix, data)
        return "\n".join([text, *(n for n, _ in files)])
    if suffix == ".fb2":
        return "\n".join("".join(p.itertext()) for p in fromstring(data).findall(".//{*}p"))
    with package(data) as archive:
        if suffix == ".pptx":
            slides = sorted((p for p in archive.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", p)),
                            key=lambda p: int(re.search(r"\d+", p)[0]))
            return "\n\n".join("\n".join(t.text or "" for t in fromstring(archive.read(p)).findall(".//{*}t"))
                               for p in slides)
        root = fromstring(archive.read("META-INF/container.xml")).find(".//{*}rootfile").get("full-path")
        book = fromstring(archive.read(root))
        items = {t.get("id"): t.get("href") for t in book.findall(".//{*}item")}
        pages = []
        seen = set()
        for ref in book.findall(".//{*}itemref"):
            ident = ref.get("idref")
            if not ident or not items.get(ident):
                raise documents.DocumentError("В оглавлении EPUB отсутствует ссылка на раздел")
            path = posixpath.normpath(posixpath.join(posixpath.dirname(root), unquote(items[ident])))
            if path not in seen:
                page = fromstring(archive.read(path))
                pages.append(" ".join(page.itertext()))
                seen.add(path)
        return "\n\n".join(pages)
