"""Stable translation units for Office, text PDFs and subtitles."""
from io import BytesIO
from pathlib import Path
import textwrap
import html
from zipfile import ZipFile, ZIP_DEFLATED

from lxml import etree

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
    out = BytesIO()
    with office_tools.package(data) as archive, ZipFile(out, "w", ZIP_DEFLATED) as result:
        for path in archive.namelist():
            raw = archive.read(path)
            if core.office_part(suffix, path, rich):
                tree = etree.fromstring(raw, etree.XMLParser(resolve_entities=False, no_network=True))
                core.office_edit(tree, suffix, path, rich, edit, documents.W, etree.SubElement)
                raw = etree.tostring(tree, encoding="utf-8", xml_declaration=True)
            result.writestr(path, raw)
    return out.getvalue()


def fill(data, fields, *, preview=False):
    found = set()

    def edit(nodes, text):
        core.fill_nodes(nodes, text, fields, found, preview)

    body = office(data, ".docx", edit)
    try:
        return core.filled_document(found, fields, preview, body)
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
        pixels = 0
        for page in doc:
            w, h = page.get_size()
            try:
                scale, pixels = core.pdf_translation_scale((w, h), pixels)
            except ValueError as exc:
                raise documents.DocumentError(str(exc)) from None
            if translate:
                canvas.setPageSize((w, h))
                canvas.drawImage(ImageReader(page.render(scale=scale).to_pil()), 0, 0, w, h)
            layer = page.get_textpage()
            try:
                editor.page(layer, canvas if translate else None, pdfmetrics.stringWidth)
            finally:
                layer.close()
                page.close()
            if translate:
                canvas.showPage()
        if translate:
            canvas.save()
    return out.getvalue()


def layout(suffix, data, translations=None, *, bilingual=False, rich=True):
    """Read or replay identical units. Fail closed on missing, reordered or incomplete translations."""
    editor = core.LayoutEditor(suffix, translations)
    try:
        if suffix == ".srt":
            result = editor.subtitles(documents._plain(data), bilingual, html.unescape)
        elif suffix == ".pdf":
            result = pdf(data, translations is not None, editor)
        elif suffix in {".docx", ".xlsx", ".xlsm", ".pptx"}:
            result = office(data, suffix, editor, rich=rich)
        else:
            raise ValueError()
        return editor.finish(result)
    except (ValueError, StopIteration) as exc:
        if rich and translations is not None and suffix == ".docx":
            return layout(suffix, data, translations, rich=False)
        if isinstance(exc, ValueError) and str(exc) and not isinstance(exc, documents.DocumentError):
            raise documents.DocumentError(str(exc)) from None
        raise
