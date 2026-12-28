"""Stable translation units for Office, text PDFs and subtitles."""
from io import BytesIO
from pathlib import Path
import textwrap
import html

import documents
import office_tools
from studio_native import core


def millis(value):
    return core.millis(value)


def cues(text, *, vtt=False):
    try:
        yield from core.subtitle_cues(text, vtt, html.unescape)
    except ValueError as exc:
        raise documents.DocumentError(str(exc)) from None


def srt(items):
    return core.render_srt(list(items))


def from_vtt(text):
    try:
        return core.vtt_to_srt(text, html.unescape)
    except ValueError as exc:
        raise documents.DocumentError(str(exc)) from None


def readability(text):
    try:
        return core.readability(text, html.unescape)
    except ValueError as exc:
        raise documents.DocumentError(str(exc)) from None


def subtitles(text, width=42, *, vtt=False, reflow=False):
    try:
        return core.reflow_subtitles(text, width, vtt, reflow, html.unescape, textwrap.wrap)
    except ValueError as exc:
        raise documents.DocumentError(str(exc)) from None


def office(data, suffix, edit, *, rich=False):
    """Edit only text nodes. Preserve the rest of the package, including charts, styles and formulas."""
    with office_tools.package(data) as archive:
        return core.office_zip_edit(archive, suffix, rich, edit, documents.W)


def fill(data, fields, *, preview=False):
    writer = core.TemplateWriter(fields, preview)
    body = office(data, ".docx", writer)
    try:
        return writer.finish(body)
    except ValueError as exc:
        raise documents.DocumentError(str(exc)) from None


def pdf(data, translate, editor):
    import pypdfium2 as pdfium
    import ocr_render
    from reportlab.pdfgen.canvas import Canvas
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.lib.utils import ImageReader
    out = BytesIO()
    with ocr_render.PDFIUM, pdfium.PdfDocument(data) as doc:
        if translate:
            font = next((p for p in ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "C:/Windows/Fonts/arial.ttf")
                         if Path(p).is_file()), "Vera.ttf")
            pdfmetrics.registerFont(TTFont("Studio", font))
            canvas = Canvas(out)
        try:
            core.pdf_layout_pages(doc, editor, canvas if translate else None, ImageReader, pdfmetrics.stringWidth)
        except documents.DocumentError:
            raise
        except ValueError as exc:
            raise documents.DocumentError(str(exc)) from None
    return out.getvalue()


def layout(suffix, data, translations=None, *, bilingual=False, rich=True):
    """Read or replay identical units. Fail closed on missing, reordered or incomplete translations."""
    return core.document_layout(suffix, data, translations, bilingual, rich,
                                (documents._plain, pdf, office), documents.DocumentError)
