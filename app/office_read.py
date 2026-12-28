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
        return core.office_epub(archive, fromstring, True, documents.DocumentError)


def djvu_pdf(data, layer):
    from io import BytesIO
    import ocr_pdf
    import pdf_tools

    text = layer.decode("utf-8")
    reader = pdf_tools.PdfReader(BytesIO(data))
    try:
        flow = ocr_pdf.SCALE, ocr_pdf.FLOW_TOP, ocr_pdf.FLOW_STEP, ocr_pdf.FLOW_CHAR
        source = core.office_djvu(text, len(reader.pages), ocr_pdf.Page, flow)
    except ValueError as exc:
        raise documents.DocumentError(str(exc)) from None
    return ocr_pdf.build(data, source, output=pdf_tools._Output())


def read(name, data, opts):
    suffix, limit = core.office_reader(name, opts, documents.DocumentError)
    if suffix == ".docx":
        text = word(data, bool(opts.get("annotations")))
    elif suffix == ".pptx":
        text = "\n\n".join(slides(data))
    elif limit is not None:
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
