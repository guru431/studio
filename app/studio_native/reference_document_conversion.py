"""Выполнение задания документа, рендеринг PDF и канонизация изображений."""
from importlib import import_module
from io import BytesIO

from .reference_document_readers import document_handler
from .reference_document_worker import document_job_input, document_job_output
from .reference_documents import text_rows
from .reference_file_processing import pdf_execute
from .reference_gallery_inputs import photo_upload, photo_upload_mask
from .reference_pdf_batches import pdf_batch
from .reference_pdf_layers import pdf_bitmap, pdf_layout_pages


def document_child_request(stream, documents, response):
    kind, args = document_job_input(stream.readline(), stream.read)
    try:
        module, handler = document_handler(kind)
        provider = documents if module == "documents" else import_module(module)
        result = getattr(provider, handler)(*args)
        return document_job_output(kind, result, response)
    except Exception as exc:
        if not hasattr(exc, "status"):
            raise
        return document_job_output("error", exc, response)


def pdf_open_scan(data, pdfium, password, error, messages):
    try:
        return pdfium.PdfDocument(data)
    except pdfium.PdfiumError as exc:
        raise error(messages[0] if exc.err_code == password else messages[1]) from None


def pdf_count_scan(data, open_pdf):
    pdf = open_pdf(data)
    try:
        return len(pdf)
    finally:
        pdf.close()


def pdf_read_bitmap(data, index, dpi, maximum, open_pdf, errors, broken):
    error, scan_error = errors
    pdf = open_pdf(data)
    try:
        image = pdf_bitmap(pdf, index, dpi, maximum)
        if image is None:
            raise scan_error(broken)
        return image
    except error:
        raise scan_error(broken) from None
    finally:
        pdf.close()


def pdf_layout_document(doc, editor, translate, fonts, error):
    from pathlib import Path
    from reportlab.pdfgen.canvas import Canvas
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.lib.utils import ImageReader
    out = BytesIO()
    canvas = None
    if translate:
        font = next((p for p in fonts if Path(p).is_file()), "Vera.ttf")
        pdfmetrics.registerFont(TTFont("Studio", font))
        canvas = Canvas(out)
    try:
        pdf_layout_pages(doc, editor, canvas, ImageReader, pdfmetrics.stringWidth)
    except error:
        raise
    except ValueError as exc:
        raise error(str(exc)) from None
    return out.getvalue()


def pdf_dispatch(operation, files, pages, limits, actions, settings, encoders, layers, error, messages):
    merge, preview = actions
    batch = pdf_batch(operation, files, pages, limits, merge, error, messages)
    if preview is not None:
        return preview(operation, batch[0], batch[4], settings[1], settings[0])
    return pdf_execute(operation, batch, settings, encoders, layers, error)


def office_csv_rows(text, delimiter, error):
    import csv
    try:
        return text_rows(text, delimiter if isinstance(delimiter, str) else "", csv.field_size_limit())
    except csv.Error:
        raise error("проверьте разделитель и число столбцов в каждой строке") from None
    except ValueError as exc:
        raise error(str(exc)) from None


def office_sheet_books(data, check_formulas, load):
    book = load(BytesIO(data), read_only=True, data_only=True, keep_links=False)
    try:
        formulas = load(BytesIO(data), read_only=True, keep_links=False) if check_formulas else None
    except BaseException:
        book.close()
        raise
    return book, formulas


def office_read_budget(archive, name, read):
    raw = read(archive, name, archive.remaining)
    archive.remaining -= len(raw)
    return raw


def office_find_converter(root, socket, which, access, execute):
    from pathlib import Path
    launcher = which("soffice")
    if not launcher:
        return None
    binary = Path(launcher).resolve().with_name("soffice.bin")
    if not access(binary, execute):
        return None
    path = root / socket
    path.unlink(missing_ok=True)
    return binary, path


def image_dimensions(data):
    from PIL import Image
    with Image.open(BytesIO(data)) as image:
        return image.size


def image_normalized(data, maximum, fit, normal, transpose, error):
    from PIL import Image
    limit = f"{maximum // 1_000_000} Мп"
    try:
        normalized = photo_upload(data, maximum, fit, normal, transpose)
    except (OSError, ValueError, Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise error(f"не удалось прочитать фото: нужен PNG, JPEG или WebP до {limit}") from None
    if normalized is None:
        raise error(f"нужен PNG, JPEG или WebP не больше {limit}")
    return normalized


def image_mask_input(raw, source, size, error):
    from PIL import Image
    try:
        return photo_upload_mask(raw, source, size, error)
    except (OSError, ValueError, Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        if isinstance(exc, error):
            raise
        raise error("не удалось прочитать маску") from None
