"""Картинки страниц для распознавания (спека 2026-10-27-studio-ocr, 6.2, 6.4, 6.5).

- PDF рисует pypdfium2 (pypdf рисовать не умеет): 300 DPI, длинная сторона — не больше MAX_SIDE.
- Фото — PNG, JPEG, WebP до image_upload.VIDEO_PIXELS, с поворотом по EXIF и тем же пределом.
- Страница PDF в чате и переводе требует распознавания (`pdf_scan_pages`), если текста слоя у pypdf нет или его
  меньше LAYER_MIN_CHARS знаков без пробельных и на странице есть картинка; страница без текста и картинки — только
  когда больше читать нечего; пустая — почти однотонная картинка (гистограмма яркости).
- Всё синхронно (зовётся через asyncio.to_thread). PDFium не потокобезопасен даже на разных
  документах — вызовы идут под одним замком; документ открывается и закрывается внутри вызова.
- Отказы — ScanError со словами для человека; ни байты, ни текст в журнал не идут.
"""
import io
import threading

import pypdfium2
import pypdfium2.raw as pdfium_c
from PIL import Image, UnidentifiedImageError

import documents
import image_upload
from studio_native import core

RENDER_DPI = 300
MAX_SIDE = 2200
LAYER_MIN_CHARS = 40
PAGES_MAX = 50
BLANK_STDDEV = 2.0
PHOTO_SUFFIXES = (".png", ".jpg", ".jpeg", ".webp")
PHOTO_FORMATS = ("PNG", "JPEG", "WEBP")

BROKEN = documents.BROKEN
PASSWORD = "PDF защищён паролем"
NOT_PHOTO = "нужны PDF или фото PNG, JPEG, WebP"
PHOTO_TOO_BIG = f"фото больше {image_upload.VIDEO_PIXELS // 1_000_000} Мп"

PDFIUM = threading.Lock()


class ScanError(ValueError):
    def __init__(self, message: str, status: int = 422):
        super().__init__(message)
        self.status = status


def has_layer(text: str) -> bool:
    return core.has_layer(text, LAYER_MIN_CHARS)


def _has_image(resources, depth: int = 0) -> bool:
    """В ресурсах страницы есть картинка — XObject `/Image`, в том числе внутри `/Form` (до 3 уровней).
    Ресурсы не разбираются — True: тогда страница распознаётся, как по прежнему правилу."""
    return core.pdf_has_image(resources, depth, None)


def is_scan(page, text: str) -> bool:
    """Страница PDF похожа на скан: слоя меньше LAYER_MIN_CHARS знаков без пробелов и на странице есть картинка
    (битые ресурсы — картинка). Без текста и без картинки — пустая страница, не скан."""
    return not has_layer(text) and _has_image(page.get("/Resources"))


def pdf_scan_pages(data: bytes) -> list[tuple[str, bool]]:
    """(текст слоя, нужно ли распознавание) каждой страницы PDF для чата и перевода; отказы — DocumentError
    documents.pdf_page_texts (битый файл, текст длиннее предела). Раздел «Распознавание» слой не читает.
    Распознавать: страницу-скан (`is_scan`: слоя меньше LAYER_MIN_CHARS и есть картинка — и скан с водяным знаком
    «Scanned with CamScanner») и страницу без текста; короткая страница без картинки (строка, подписи) — из слоя.
    Страница без текста и без картинки (чистый оборот) требует распознавания, только если в PDF нет ни текста,
    ни страниц-сканов (текст кривыми): иначе она пустая сразу, и текстовый PDF не становится документом «Сканов»."""
    import document_worker
    if document_worker.enabled():
        return [tuple(page) for page in document_worker.run("pdf_scan_pages", [("source.pdf", data)])]
    return documents.pdf_pages(data, threshold=LAYER_MIN_CHARS, scans=True)


def pdf_layer_pages(data: bytes) -> list[tuple[str, bool]]:
    """(текст слоя, похожа ли на скан — `is_scan`) каждой страницы PDF — без распознавания: пустую страницу
    рендером не отличить, она не скан. Отказы — как у pdf_scan_pages."""
    import document_worker
    if document_worker.enabled():
        return [tuple(page) for page in document_worker.run("pdf_layer_pages", [("source.pdf", data)])]
    return documents.pdf_pages(data, threshold=LAYER_MIN_CHARS)


# ---- PDF ---------------------------------------------------------------------

def _open(data: bytes) -> pypdfium2.PdfDocument:
    try:
        return pypdfium2.PdfDocument(data)
    except pypdfium2.PdfiumError as e:
        raise ScanError(PASSWORD if e.err_code == pdfium_c.FPDF_ERR_PASSWORD else BROKEN) from None


def pdf_page_count(data: bytes) -> int:
    with PDFIUM:
        pdf = _open(data)
        try:
            return len(pdf)
        finally:
            pdf.close()


def render_page(data: bytes, index: int, dpi: int = RENDER_DPI) -> bytes:
    """PNG страницы (с 0), длинная сторона не больше MAX_SIDE."""
    with PDFIUM:
        pdf = _open(data)
        try:
            image = core.pdf_bitmap(pdf, index, dpi, MAX_SIDE)
            if image is None:
                raise ScanError(BROKEN)
        except pypdfium2.PdfiumError:
            raise ScanError(BROKEN) from None
        finally:
            pdf.close()
    return core.scan_thumbnail(image, MAX_SIDE)                 # округление масштаба не даст 2201


# ---- фото --------------------------------------------------------------------

def check_photo(raw: bytes) -> str:
    """Только заголовок: PNG, JPEG или WebP (иначе 415) не больше VIDEO_PIXELS (иначе 413). Итог —
    формат Pillow (PHOTO_FORMATS).

    Без warnings.catch_warnings: фильтр предупреждений общий на процесс, а здесь поток — перекрывшиеся
    вызовы оставили бы «ошибку» на весь процесс. Предел — проверка пикселей по заголовку ниже; предупреждение
    Pillow (больше MAX_IMAGE_PIXELS) ловится, если фильтр «ошибка» всё же стоит (копия image_upload)."""
    try:
        with Image.open(io.BytesIO(raw)) as image:
            fmt, size = image.format, image.size
    except (Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise ScanError(PHOTO_TOO_BIG, 413) from None
    except (UnidentifiedImageError, OSError, ValueError):
        raise ScanError(NOT_PHOTO, 415) from None
    status = core.scan_photo_status(fmt, size, PHOTO_FORMATS, image_upload.VIDEO_PIXELS)
    if status:
        raise ScanError(NOT_PHOTO if status == 415 else PHOTO_TOO_BIG, status)
    return fmt


def photo_png(raw: bytes) -> bytes:
    """PNG фото: поворот по EXIF, без метаданных, длинная сторона не больше MAX_SIDE.

    Декодирование — как image_upload.normalize_image, но с пределом MAX_SIDE: тот ужимает до
    ~2 Мп для шлюза картинок, а распознаванию нужна страница в 2200 точек (спека, 6.2)."""
    check_photo(raw)                     # не больше VIDEO_PIXELS — предупреждения Pillow здесь не бывает
    try:
        with Image.open(io.BytesIO(raw)) as image:
            image = core.scan_rgb(image, MAX_SIDE)
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError,
            Image.DecompressionBombWarning):
        raise ScanError(NOT_PHOTO, 415) from None
    return core.scan_thumbnail(image, MAX_SIDE)


# ---- картинка ----------------------------------------------------------------

_png = core.scan_png


def is_blank(png: bytes) -> bool:
    """Почти однотонная страница без локального контраста (мелкий текст или печать)."""
    with Image.open(io.BytesIO(png)) as image:
        gray = image.convert("L")
    return core.scan_empty(gray, BLANK_STDDEV)

def deskew(png: bytes) -> bytes:
    """Выпрямить текст на растре OCR, сохраняя все края и предел размера."""
    with Image.open(io.BytesIO(png)) as image:
        return core.scan_straighten(image, png, MAX_SIDE)


def estimate_glyphs(png: bytes) -> int:
    """Приблизительное число знаков в регулярных рядах, по мотивам raster coverage из Translate."""
    with Image.open(io.BytesIO(png)) as image:
        gray = image.convert("L")
    return core.scan_estimate(gray)


def heading_png(png: bytes) -> bytes | None:
    """Верхняя треть скана отдельно, чтобы движок видел мелкие буквы шапки крупнее."""
    with Image.open(io.BytesIO(png)) as image:
        return core.scan_heading_image(image, MAX_SIDE)


def contrast_variant(png: bytes) -> bytes | None:
    """Перечитать бледную страницу или негатив в прежних координатах."""
    with Image.open(io.BytesIO(png)) as image:
        gray = image.convert("L")
    return core.scan_variant(gray)
