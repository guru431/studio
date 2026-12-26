"""Detailed reading for the explicit file dialog. Chat and KB indexing keep their original visibility."""
from defusedxml.ElementTree import fromstring

import documents
import office_tools as office
from studio_native import core

W = documents.W


def word(data, detailed):
    with office.package(data) as archive:
        root = fromstring(archive.read("word/document.xml"))
        annotations = (core.word_notes(archive.namelist(), lambda path: fromstring(archive.read(path)), W)
                       if detailed else {})
    return core.word_content(root, annotations, detailed, W)


def slides(data):
    with office.package(data) as z:
        yield from core.slide_sections(z.namelist(), lambda path: fromstring(z.read(path)), True)


def book_metadata(suffix, data):
    if suffix == ".fb2":
        root = fromstring(data)
        return core.book_metadata(root, True)
    with office.package(data) as archive:
        path = fromstring(archive.read("META-INF/container.xml")).find(".//{*}rootfile").get("full-path")
        return core.book_metadata(fromstring(archive.read(path)), False)


def djvu_pdf(data, layer):
    from io import BytesIO
    import ocr_pdf
    import pdf_tools

    pages = layer.decode("utf-8").split("\f")
    if pages and not pages[-1].strip():
        pages.pop()
    reader = pdf_tools.PdfReader(BytesIO(data))
    if len(reader.pages) != len(pages) or len(pages) > 500:
        raise documents.DocumentError("Проверьте текстовый слой DjVu")
    source = [ocr_pdf.Page(index=i, lines=ocr_pdf.flow(text)) for i, text in enumerate(pages)]
    return ocr_pdf.build(data, source, output=pdf_tools._Output())


def read(name, data, opts):
    suffix = "." + name.lower().rsplit(".", 1)[-1]
    if suffix == ".docx":
        text = word(data, bool(opts.get("annotations")))
    elif suffix == ".pptx":
        text = "\n\n".join(slides(data))
    elif suffix in (".xlsx", ".csv", ".tsv") and opts.get("first_rows"):
        limit = int(opts["first_rows"])
        if not 1 <= limit <= 10000:
            raise documents.DocumentError("укажите от 1 до 10 000 строк")
        if suffix == ".xlsx":
            text = core.sheet_text(office.sheet_rows(data, all_sheets=True), limit)
        else:
            text = core.csv_sample(office.text_rows(documents._plain(data)), limit)
    else:
        text = documents.extract(name, data)
    meta = book_metadata(suffix, data) if suffix in (".epub", ".fb2") else ""
    limit = int(opts.get("max_chars") or documents.TEXT_MAX_CHARS)
    try:
        return core.reading_text(text, meta, bool(opts.get("djvu")), limit, documents.TEXT_MAX_CHARS)
    except (ValueError, OverflowError):
        raise documents.DocumentError("проверьте предел символов") from None
