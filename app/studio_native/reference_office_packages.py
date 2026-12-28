"""Потоковые листы, архивы и сборка офисных документов."""
from .reference_excel import excel_row, write_sheet
from .reference_document_steps import sheet_chart, sheet_conditions, slide_content
from .reference_office import PackageNames, slide_picture
from .reference_office_xml import office_edit, book_metadata, epub_sections
from .reference_packages import zip_entries
from .reference_translation import office_part


class WorkbookRows:
    def __init__(self, book, formulas, sheet, all_sheets, formatted, budget, error):
        self.rows = self._rows(book, formulas, sheet, all_sheets, formatted, budget, error)

    def __iter__(self):
        return self

    def __next__(self):
        return next(self.rows)

    def _rows(self, book, formulas, sheet, all_sheets, formatted, budget, error):
        for tab in (book.worksheets if all_sheets else [book[sheet] if sheet else book.worksheets[0]]):
            tab.reset_dimensions()
            formula_rows = None
            if formulas:
                raw = formulas[tab.title]
                raw.reset_dimensions()
                formula_rows = raw.iter_rows()
            for n, cells in enumerate(tab.iter_rows(), 1):
                try:
                    budget, values = excel_row(cells, formula_rows, tab.title, budget, formatted)
                except ValueError as exc:
                    raise error(str(exc)) from None
                if values is not None:
                    yield tab.title, n, values


def office_sheet(book, rows, widths, chart, first_value, title, settings):
    from openpyxl.chart import BarChart, LineChart, PieChart, Reference
    tab = book.active
    if title:
        tab.title = title
    placement = write_sheet(tab, rows, widths, chart, first_value)
    if placement:
        graph = {"pie": PieChart, "line": LineChart}.get(chart, BarChart)()
        sheet_chart(tab, graph, Reference, placement, first_value)
    if settings:
        sheet_conditions(book, settings)


def office_archive(archive, result, suffix, rich, edit, namespace):
    from lxml import etree
    for path in archive.namelist():
        raw = archive.read(path)
        if office_part(suffix, path, rich):
            tree = etree.fromstring(raw, etree.XMLParser(resolve_entities=False, no_network=True))
            office_edit(tree, suffix, path, rich, edit, namespace, etree.SubElement)
            raw = etree.tostring(tree, encoding="utf-8", xml_declaration=True)
        result.writestr(path, raw)


def office_copy(source, target):
    for member in source.infolist():
        if not member.is_dir():
            target.writestr(member.filename, source.read(member))


def office_pack(archive, files, limit, expanded, error):
    names = PackageNames(limit, expanded)
    for name, body in files:
        try:
            normalized = names.add(name, len(body))
        except ValueError as exc:
            raise error(str(exc)) from None
        archive.writestr(normalized, body)
    if not names.count:
        raise error("в архиве нет файлов")


def office_unpack(archive, maximum, error):
    try:
        entries = zip_entries(archive.infolist(), maximum)
    except ValueError as exc:
        raise error(str(exc)) from None
    return [(path, archive.read(member)) for path, member in entries]


def office_epub(archive, parse, metadata, error):
    root = parse(archive.read("META-INF/container.xml")).find(".//{*}rootfile").get("full-path")
    book = parse(archive.read(root))
    if metadata:
        return book_metadata(book, False)
    try:
        pages = epub_sections(root, book)
    except ValueError as exc:
        raise error(str(exc)) from None
    return "\n\n".join(" ".join(parse(archive.read(path)).itertext()) for path in pages)


def office_slides(deck, plan, available, image, maximum, error):
    from pptx.util import Inches, Pt
    deck.slide_width = Inches(13 + 1/3)
    deck.slide_height = Inches(7.5)
    sizes = {}
    for item in plan:
        slide = slide_content(deck, item, Inches, Pt)
        if picture := item[4]:
            out, size = image(available[picture])
            try:
                placement = slide_picture(sizes, picture, out.tell(), maximum, size)
            except ValueError as exc:
                raise error(str(exc)) from None
            slide.shapes.add_picture(out, *map(Inches, placement))


def office_slide_image(img, buffer):
    from PIL import ImageOps
    if img.width * img.height > 20_000_000:
        return None
    img.thumbnail((1600, 1600))
    bitmap = ImageOps.exif_transpose(img)
    bitmap.save(buffer, format="PNG")
    return bitmap.size


class OfficeCommands:
    def __init__(self, commands, prefix, restart):
        self.commands = [(*prefix, *args) for args in commands]
        self.restart = restart
        self.restarted = False

    def current(self):
        return self.commands[0] if self.commands else None

    def complete(self, code):
        if code == self.restart and not self.restarted:
            self.restarted = True
        elif code != 0:
            return False
        else:
            self.commands.pop(0)
        return True
