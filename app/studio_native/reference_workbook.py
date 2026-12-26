"""Выгрузка страниц, оглавления и служебных записей XLSX."""
from xml.sax.saxutils import escape

from .reference_documents import document_blocks, grid_csv, md_plain, table_grid, worksheet

_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/"
_SHEET = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"


def write_workbook(grids, title, index, english, write):
    names = [title.format(n) for n in range(1, len(grids) + 1)]
    if index is not None:
        grids = [*grids, table_index(names, list(index), english)]
        names.append("Contents" if english else "Оглавление")
    types, rels, book, book_rels = workbook_parts(names)
    write("[Content_Types].xml", types)
    write("_rels/.rels", rels)
    write("xl/workbook.xml", book)
    write("xl/_rels/workbook.xml.rels", book_rels)
    for n, grid in enumerate(grids, 1):
        write(f"xl/worksheets/sheet{n}.xml", worksheet(grid))


def write_csv_tables(grids, stem, index, english, write):
    names = [f"{stem}-{n}.csv" for n in range(1, len(grids) + 1)]
    for name, grid in zip(names, grids):
        write(name, grid_csv(grid))
    if index is not None:
        write("index.csv", grid_csv(table_index(names, list(index), english)))


def workbook_parts(names):
    sheet_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"
    types = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
             '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
             '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
             '<Default Extension="xml" ContentType="application/xml"/>'
             '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.'
             'spreadsheetml.sheet.main+xml"/>'
             + "".join(f'<Override PartName="/xl/worksheets/sheet{n}.xml" ContentType="{sheet_type}"/>'
                       for n in range(1, len(names) + 1)) + "</Types>")
    rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f'<Relationship Id="rId1" Type="{_REL}officeDocument" Target="xl/workbook.xml"/></Relationships>')
    entities = {'"': "&quot;"}
    sheets = "".join(f'<sheet name="{escape(name, entities)}" sheetId="{n}" r:id="rId{n}"/>'
                     for n, name in enumerate(names, 1))
    book = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<workbook xmlns="{_SHEET}" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            f"<sheets>{sheets}</sheets></workbook>")
    book_rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                 '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                 + "".join(f'<Relationship Id="rId{n}" Type="{_REL}worksheet" Target="worksheets/sheet{n}.xml"/>'
                           for n in range(1, len(names) + 1)) + "</Relationships>")
    return types, rels, book, book_rels


def table_index(names, index, english):
    header = ("Table", "Page", "Caption") if english else ("Таблица", "Страница", "Подпись")
    rows = [header, *((name, str(page), caption) for name, (page, caption) in zip(names, index, strict=True))]
    return table_grid([[(text, 1, 1, n == 0) for text in row] for n, row in enumerate(rows)])


def table_catalog(pages: list[dict]) -> list[tuple[list, int, str]]:
    return [(table_grid(b[1]), p.get("n", n), b[2] if len(b) > 2 else "")
            for n, p in enumerate(pages, 1) if p["state"] in ("done", "layer") and p["text"]
            for b in document_blocks(p["text"], with_captions=True) if b[0] == "table"]


def page_text(sections, markdown):
    return "\n\n".join(("## " if markdown else "") + name + "\n\n"
                       + (md_plain(text) if ready and not markdown else text)
                       for name, text, ready in sections) + "\n"
