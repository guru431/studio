"""Комплекты DOCX, таблицы и текст страниц распознавания."""
import io
import zipfile

from .reference_documents import grid_csv, word_pages, word_text, word_pairs
from .reference_export import scan_sections, transcript_word
from .reference_pdf_layers import pdf_table_parts
from .reference_workbook import page_text, table_catalog, write_workbook, write_csv_tables

CONTENT_TYPES = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                 '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                 '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                 '<Default Extension="xml" ContentType="application/xml"/>'
                 '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.'
                 'wordprocessingml.document.main+xml"/>'
                 '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.'
                 'wordprocessingml.styles+xml"/>'
                 '<Override PartName="/word/numbering.xml" ContentType="application/vnd.openxmlformats-officedocument.'
                 'wordprocessingml.numbering+xml"/></Types>')
_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/"
RELS = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        f'<Relationship Id="rId1" Type="{_REL}officeDocument" Target="word/document.xml"/></Relationships>')
DOCUMENT_RELS = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                 '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                 f'<Relationship Id="rId1" Type="{_REL}styles" Target="styles.xml"/>'
                 f'<Relationship Id="rId2" Type="{_REL}numbering" Target="numbering.xml"/></Relationships>')
_W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
#: стили абзацев: Normal и встроенные «heading 1…6» (Word узнаёт их по имени: навигация, оглавление)
STYLES = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
          f'<w:styles {_W}><w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/>'
          '</w:style>' + "".join(
              f'<w:style w:type="paragraph" w:styleId="Heading{n}"><w:name w:val="heading {n}"/>'
              '<w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:qFormat/><w:pPr><w:keepNext/>'
              f'<w:spacing w:before="240" w:after="80"/><w:outlineLvl w:val="{n - 1}"/></w:pPr>'
              f'<w:rPr><w:b/><w:sz w:val="{size}"/></w:rPr></w:style>'
              for n, size in enumerate((32, 28, 26, 24, 22, 22), 1)) + '</w:styles>')

def _package(document: str, numbering: str) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", CONTENT_TYPES)
        z.writestr("_rels/.rels", RELS)
        z.writestr("word/_rels/document.xml.rels", DOCUMENT_RELS)
        z.writestr("word/document.xml", document)
        z.writestr("word/styles.xml", STYLES)
        z.writestr("word/numbering.xml", numbering)
    return out.getvalue()


def transcript_docx(segments, title, lang, english, server_word):
    return _package(*transcript_word(segments, title, lang, english, server_word))


def scan_docx(pages, title, lang, english, server_word):
    return _package(*word_pages(title, scan_sections(pages, lang, english, server_word)))


def text_docx(text, title, markdown, rtl):
    return _package(*word_text(title, text, markdown, rtl))


def pairs_docx(pairs, title, heads, markdown, rtl):
    return _package(*word_pairs(title, heads, pairs, markdown, rtl))


def scan_pages_text(pages, lang, english, server_word, markdown):
    return page_text(scan_sections(pages, lang, english, server_word), markdown)


def scan_tables(pages):
    return [grid for grid, _, _ in table_catalog(pages)]


def scan_workbook(grids, title, index, english):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        write_workbook(grids, title, index, english, z.writestr)
    return out.getvalue()


def scan_csv(grids, stem, index, english):
    if len(grids) == 1:
        return grid_csv(grids[0]), f"{stem}.csv"
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        write_csv_tables(grids, stem, index, english, z.writestr)
    return out.getvalue(), f"{stem}.csv.zip"


def scan_download(pages, stem, format, lang, english, server_word, sheet_title):
    if format in ("xlsx", "csv"):
        catalog = table_catalog(pages)
        if not catalog:
            return None
        grids, index = pdf_table_parts(catalog)
        if format == "csv":
            return scan_csv(grids, stem, index, lang == "en")
        body = scan_workbook(grids, sheet_title, index, lang == "en")
    elif format == "docx":
        body = scan_docx(pages, stem, lang, english, server_word)
    else:
        body = scan_pages_text(pages, lang, english, server_word, format != "txt").encode("utf-8")
    return body, f"{stem}.{format}"
