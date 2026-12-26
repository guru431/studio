"""Выгрузка страниц, оглавления и служебных записей XLSX."""
from xml.sax.saxutils import escape

from .reference_documents import document_blocks, md_plain, table_grid

_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/"
_SHEET = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"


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
