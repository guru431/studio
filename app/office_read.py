"""Detailed reading for the explicit file dialog. Chat and KB indexing keep their original visibility."""
from defusedxml.ElementTree import fromstring

import documents
import office_tools as office
from studio_native import core

W = documents.W


def word(data, detailed):
    return core.office_word_text(data, detailed, W, fromstring, office.package)


def slides(data):
    with office.package(data) as z:
        yield from core.office_slide_text(z, True, fromstring)


def book_metadata(suffix, data):
    return core.office_book_metadata(suffix, data, office.package, fromstring, documents.DocumentError)


def djvu_pdf(data, layer):
    import ocr_pdf
    import pdf_tools

    return core.office_djvu_pdf(data, layer, ocr_pdf, pdf_tools, documents.DocumentError)


def read(name, data, opts):
    return core.office_reading(name, data, opts, documents, office, (word, slides, book_metadata))
