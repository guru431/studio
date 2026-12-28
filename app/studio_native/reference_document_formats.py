"""Эталон границ обработчика документов, чтения Office и подготовки страниц PDF."""
from io import BytesIO
from xml.etree import ElementTree
import zipfile

from .reference_audio_wire import sample_service, sample_image_changed
from .reference_document_readers import document_member, office_mail_text, office_slide_text, office_word
from .reference_document_steps import office_result, pdf_crops
from .reference_document_worker import document_reader, office_djvu
from .reference_excel import sheet_text
from .reference_file_outputs import file_markdown, file_workflow
from .reference_file_packages import file_searchable, office_zip_copy
from .reference_file_processing import document_pages, document_parse, file_dispatch
from .reference_mail_read import mime_mail, outlook_mail
from .reference_office_packages import office_epub, office_slide_image
from .reference_office_xml import book_metadata, fb2_text, word_xml
from .reference_packages import check_package, fb2_entry
from .reference_pdf_operations import pdf_halves, pdf_photo, pdf_thumbnail
from .reference_templates import merge_rows


def document_pdf_pages(data, reader, probe, limit, settings, error, messages):
    try:
        pages = document_pages(data, reader, probe, limit, *settings)
    except Exception:
        raise error(messages[0]) from None
    if pages is None:
        raise error(messages[1])
    return pages


def document_docx(data, limit, namespace, error, broken):
    try:
        with zipfile.ZipFile(BytesIO(data)) as archive:
            root = ElementTree.fromstring(document_member(archive, "word/document.xml", limit, error, broken))
    except (zipfile.BadZipFile, KeyError, ElementTree.ParseError, OSError, ValueError, EOFError) as e:
        if isinstance(e, error):
            raise
        raise error(broken) from None
    return word_xml(root, namespace)


def document_extract(name, data, supported, handlers, limit, error, messages):
    from pathlib import PurePosixPath
    suffix = PurePosixPath(name.lower()).suffix
    reader = document_reader(suffix, supported)
    if reader is None:
        raise error(messages[0])
    if reader != "plain":
        import document_worker
        if document_worker.enabled():
            return document_worker.run("text", [(name, data)])
    return document_parse(reader, data, suffix, handlers, limit, error, messages[1:])


def office_package(data, constructor, limit, error):
    archive = constructor(BytesIO(data))
    try:
        check_package(archive.infolist(), limit)
    except ValueError as exc:
        archive.close()
        raise error(str(exc)) from None
    return archive


def office_book_data(data, package, limit, error):
    with package(data) as archive:
        try:
            book = fb2_entry(archive.infolist(), limit)
        except ValueError as exc:
            raise error(str(exc)) from None
        return archive.read(book)


def office_workbook_data(data, package):
    with package(data) as archive:
        return office_zip_copy(archive)


def office_mail(name, data, clean):
    if name.lower().endswith(".msg"):
        import olefile
        with olefile.OleFileIO(BytesIO(data)) as msg:
            return outlook_mail(msg, clean)
    from email import policy
    from email.parser import BytesParser
    msg = BytesParser(policy=policy.default).parsebytes(data)
    return mime_mail(msg, clean)


def office_source_text(suffix, data, readers, error):
    rows, mail, parse, package = readers
    if suffix == ".xlsx":
        return sheet_text(rows(data, all_sheets=True), None)
    if suffix in (".eml", ".msg"):
        text, files = mail(suffix, data)
        return office_mail_text(text, files)
    if suffix == ".fb2":
        return fb2_text(parse(data))
    with package(data) as archive:
        if suffix == ".pptx":
            return "\n\n".join(office_slide_text(archive, False, parse))
        return office_epub(archive, parse, False, error)


def office_book_metadata(suffix, data, package, parse, error):
    if suffix == ".fb2":
        return book_metadata(parse(data), True)
    with package(data) as archive:
        return office_epub(archive, parse, True, error)


def office_word_text(data, detailed, namespace, parse, package):
    with package(data) as archive:
        return office_word(archive, detailed, namespace, parse)


def office_slide_picture(data, error):
    from PIL import Image
    with Image.open(BytesIO(data), formats=("PNG", "JPEG", "WEBP")) as img:
        output = BytesIO()
        size = office_slide_image(img, output)
        if size is None:
            raise error("уменьшите иллюстрацию до 20 мегапикселей")
        return output, size


def office_djvu_pdf(data, layer, ocr, pdf, error):
    text = layer.decode("utf-8")
    reader = pdf.PdfReader(BytesIO(data))
    try:
        flow = ocr.SCALE, ocr.FLOW_TOP, ocr.FLOW_STEP, ocr.FLOW_CHAR
        source = office_djvu(text, len(reader.pages), ocr.Page, flow)
    except ValueError as exc:
        raise error(str(exc)) from None
    return ocr.build(data, source, output=pdf._Output())


def office_preview_stage(directory, data, suffix, settings):
    path = directory / ("source" + suffix)
    profile = directory / "profile"
    (profile / "user").mkdir(parents=True)
    (profile / "user" / "registrymodifications.xcu").write_text(settings, encoding="utf-8")
    path.write_bytes(data)
    return path, profile


def office_preview_result(directory, suffix, opener, limit, error):
    with opener(directory / ("source" + suffix)) as output:
        data = output.read(limit + 1)
    if not office_result(data, suffix, limit):
        raise error()
    return data


def pdf_crop_text(data, boxes, open_pdf):
    pdf = open_pdf(data)
    try:
        return pdf_crops(pdf[0].get_textpage(), boxes)
    finally:
        pdf.close()


def pdf_spread_images(data, texts, right_first, size, page, flow):
    from PIL import Image
    with Image.open(BytesIO(data)) as bitmap:
        return [page(image=image, size=size, lines=flow(text))
                for image, text in pdf_halves(bitmap, texts, right_first)]


def pdf_merge_source(data, output, error):
    from PIL import Image
    if not data.startswith((b"\x89PNG", b"\xff\xd8")):
        return data
    with Image.open(BytesIO(data), formats=("PNG", "JPEG")) as img:
        return pdf_photo(img, output(), error)


def pdf_thumbnail_data(data, side):
    from PIL import Image
    with Image.open(BytesIO(data)) as image:
        return pdf_thumbnail(image, side)


def file_merge_source(source, sheet, plain, office, error):
    name, data = source
    if name.lower().endswith((".csv", ".tsv")):
        values = office.text_rows(plain(data))
        try:
            return merge_rows(values)
        except ValueError as exc:
            raise error(str(exc)) from None
    _, rows = office.table(data, sheet, formatted=True)
    return rows


def file_operation(action, files, opts, pairs, readers, writers, collection, download):
    documents = readers[0]
    name, data = files[0]
    action, suffix, sheet = file_workflow(action, name, opts, pairs)
    if action == "searchable":
        import ocr_render
        file_searchable(suffix, data, ocr_render.pdf_page_count, ocr_render.PAGES_MAX, documents.DocumentError)
        return None
    if action == "document":
        import chat_documents
        text = documents._plain(data)
        if file_markdown(text, opts, chat_documents.MAX_MARKDOWN, documents.DocumentError):
            return {"markdown": text}
        return download("document.docx", chat_documents.docx_bytes(text, opts.get("title", "")))
    result = file_dispatch((action, suffix, sheet), files, opts, readers, writers, collection)
    return download(*result) if isinstance(result, tuple) else result


def sample_checked_service(kind, env, external, http, error):
    try:
        base, options = sample_service(kind, env)
    except ValueError:
        raise http(403, {"code": "internal", "message": "Нужен разрешённый внутренний адрес HTTPS"}) from None
    if not base:
        raise error("Внутренний сервис не настроен")
    if external(base):
        raise http(403, {"code": "internal", "message": "Нужен разрешённый внутренний адрес HTTPS"})
    return base, options


def sample_checked_image(data, original, normalize, difference, error):
    from PIL import Image
    raw = normalize(data, fit=False)
    with Image.open(BytesIO(raw)) as out, Image.open(BytesIO(original)) as target:
        if not sample_image_changed(out, target, difference):
            raise error("Изменённое изображение не получено")
    return raw
