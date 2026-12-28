"""Страницы PDF, записи офисного архива и обработчики документов."""
import unicodedata

from .reference_document_input import pdf_content, zip_content
from .reference_document_worker import document_pdf_text, document_zip_entry
from .reference_office_xml import slide_sections, word_notes
from .reference_page_images import pdf_has_image
from .reference_pages import scan_pages, has_layer
from .reference_reading import word_content


def pdf_page_layers(pages, limit, threshold, include_blanks):
    def probe(page, text):
        if threshold is None:
            return text
        return text, not has_layer(text, threshold) and pdf_has_image(page.get("/Resources"), 0, None)

    result = pdf_content(pages, probe, limit)
    if result is not None and threshold is not None and include_blanks:
        return scan_pages(result)
    return result


def document_member(archive, member, limit, error, broken):
    info = document_zip_entry(archive, member, limit)
    if info is None:
        raise error(broken)
    with archive.open(info) as source:
        result = zip_content(source, info.file_size, limit)
    if result is None:
        raise error(broken)
    return result


def document_text(reader, value, limit, error, scan, too_long):
    if reader == "pdf":
        text = document_pdf_text(value)
        if not text:
            raise error(scan)
    else:
        text = unicodedata.normalize("NFC", value)
    if len(text) > limit:
        raise error(too_long)
    return text


def office_word(archive, detailed, namespace, parse):
    root = parse(archive.read("word/document.xml"))
    notes = word_notes(archive.namelist(), lambda path: parse(archive.read(path)), namespace) if detailed else {}
    return word_content(root, notes, detailed, namespace)


def office_slide_text(archive, detailed, parse):
    return slide_sections(archive.namelist(), lambda path: parse(archive.read(path)), detailed)


def office_mail_text(text, files):
    return "\n".join([text, *(n for n, _ in files)])


def document_handler(kind):
    if kind == "text":
        return "documents", "extract"
    if kind == "kb_pdf":
        return "documents", "pdf_page_texts"
    if kind == "fb2":
        return "office_tools", "fb2_book"
    if kind in ("pdf_scan_pages", "pdf_layer_pages"):
        return "ocr_render", kind
    if kind == "files":
        return "file_tools", "operation"
    if kind == "pdf":
        return "pdf_tools", "apply"
    raise ValueError()
