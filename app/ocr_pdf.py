"""«PDF со слоем» скана (05:I9): страница выглядит как исходник, поверх — невидимый текст на местах строк.

1. Страница PDF-исходника — сама страница исходника (pypdf: содержимое и размер как есть, поворот переведён в
   содержимое), страница фото — JPEG (Pillow) на странице с длинной стороной PHOTO_SIDE pt. Текст — режимом 3
   (невидимый): поиск, выделение и копирование работают, вид страницы не меняется.
2. Строка — `(текст, (x1, y1, x2, y2))` в долях 0…SCALE видимой страницы, как у `translate_spot.parse`: высота
   шрифта — высота рамки, ширина подогнана горизонтальным масштабом (Tz) к ширине рамки. Текст без рамок
   (правленая страница, s06, ответ без координат) — `flow`: строки сверху вниз по левому краю.
3. Шрифт — Type3 без начертаний: невидимому тексту форма знаков не нужна, поэтому не нужен и встроенный шрифт с
   кириллицей. Знак — код 0…255 своего шрифта, Unicode — таблицей ToUnicode (любая письменность, вне BMP —
   парой UTF-16): по ней поиск и копирование у Acrobat, pdf.js и PDFium (Chrome; сверяют тесты). Шрифтов — по
   256 разных знаков документа на каждый.
4. Страница текстового слоя (`layer`) и страница без текста — страница исходника как есть.
Всё синхронно (через asyncio.to_thread); байты и текст в журнал не идут.
"""
import io
from dataclasses import dataclass, field

from PIL import Image
from pypdf import PdfReader, PdfWriter
from studio_native import core

SCALE = 1000                     # доли страницы по каждой оси — как translate_spot.SCALE
PHOTO_SIDE = 842                 # длинная сторона страницы фото, pt (A4)
JPEG_QUALITY = 80
GLYPH = 500                      # ширина знака шрифта, 1/1000 кегля
BASELINE = 0.2                   # базовая линия — над низом рамки на долю её высоты
FLOW_TOP, FLOW_STEP, FLOW_CHAR = 50, 25, 9      # `flow`: верх, шаг строк и ширина знака в долях SCALE


@dataclass
class Page:
    """Страница PDF-исходника (`index`), фото (`image`) или пустой лист, если исходник страницы недоступен."""
    index: "int | None" = None
    image: "bytes | None" = None
    lines: list = field(default_factory=list)
    size: tuple[float, float] | None = None


def flow(text: str) -> list:
    """Строки текста без рамок — полосами сверху вниз по левому краю; не уместились по высоте — полосы тоньше."""
    return core.pdf_flow(text, SCALE, FLOW_TOP, FLOW_STEP, FLOW_CHAR)


def _raster(image: bytes, flate: bool) -> tuple[bytes, int, int]:
    with Image.open(io.BytesIO(image)) as img:
        if flate:
            return img.convert("RGB").tobytes(), img.width, img.height
        rgb = core.scan_rgb(img, None)
    out = io.BytesIO()
    rgb.save(out, format="JPEG", quality=JPEG_QUALITY)
    return out.getvalue(), rgb.width, rgb.height


def build(source: "bytes | None", pages: list, *, output=None) -> bytes:
    """PDF со слоем: `source` — PDF-исходник документа (у документа из фото — None), `pages` — Page по порядку."""
    writer = PdfWriter()
    reader = PdfReader(io.BytesIO(source)) if source is not None else None
    core.pdf_overlay(writer, reader, pages, output, _raster, (PHOTO_SIDE, SCALE, BASELINE, GLYPH))
    result = io.BytesIO() if output is None else output
    writer.write(result)
    return result.getvalue()
