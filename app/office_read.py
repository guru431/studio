"""Detailed reading for the explicit file dialog. Chat and KB indexing keep their original visibility."""
from defusedxml.ElementTree import fromstring

import documents
import office_tools as office
from studio_native import core

W = documents.W


def word(data, detailed):
    with office.package(data) as archive:
        return core.office_word(archive, detailed, W, fromstring)


def slides(data):
    with office.package(data) as z:
        yield from core.office_slide_text(z, True, fromstring)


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
    return core.office_reading(name, data, opts, documents, office, (word, slides, book_metadata))
