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

XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"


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
    result = srt((millis(a), millis(b), body) for a, b, _, body in cues(text, vtt=True))
    if not result:
        raise documents.DocumentError("нет реплик")
    return result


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


def replace(nodes, start, end, value):
    _apply(nodes, [(start, end, value)])


def _apply(nodes, edits):
    for index, value in core.run_edits([node.text or "" for node in nodes], edits):
        nodes[index].text = value
        nodes[index].set(XML_SPACE, "preserve")


def office(data, suffix, edit, *, rich=False):
    """Edit only text nodes. Preserve the rest of the package, including charts, styles and formulas."""
    out = BytesIO()
    with office_tools.package(data) as archive, ZipFile(out, "w", ZIP_DEFLATED) as result:
        for path in archive.namelist():
            raw = archive.read(path)
            word = suffix == ".docx"
            slides = suffix == ".pptx"
            if core.office_part(suffix, path, rich):
                tree = etree.fromstring(raw, etree.XMLParser(resolve_entities=False, no_network=True))
                if word:
                    tag = documents.W + "p"
                elif slides:
                    tag = "{http://schemas.openxmlformats.org/drawingml/2006/main}p"
                else:
                    tag = "{*}si" if path.endswith("sharedStrings.xml") else "{*}is"
                for p in tree.iter(tag):
                    nodes = list(p.iter(documents.W + "t" if word else "{*}t"))
                    if rich and word:
                        nodes = list(p.iter(documents.W+"t", documents.W+"delText"))
                    if rich and (word or slides):
                        for node in nodes:
                            if (node.text or "").strip():
                                edit([node], node.text)
                    else:
                        text = "".join(t.text or "" for t in nodes)
                        if text.strip():
                            edit(nodes, text)
                if rich and word:
                    for table in tree.iter(documents.W+"tbl"):
                        props = table.find(documents.W+"tblPr")
                        if props is not None:
                            layout = props.find(documents.W+"tblLayout")
                            if layout is None:
                                layout = etree.SubElement(props, documents.W+"tblLayout")
                            layout.set(documents.W+"type", "autofit")
                raw = etree.tostring(tree, encoding="utf-8", xml_declaration=True)
            result.writestr(path, raw)
    return out.getvalue()


def fill(data, fields, *, preview=False):
    found = set()

    def edit(nodes, text):
        edits = []
        for m in office_tools.FIELD.finditer(text):
            key = m[1].strip()
            found.add(key)
            if not preview and key in fields:
                edits.append((m.start(), m.end(), str(fields[key])))
        if edits:
            _apply(nodes, edits)
    body = office(data, ".docx", edit)
    if not found:
        raise documents.DocumentError("в шаблоне нужны поля вида {{Дата}}")
    if preview:
        return sorted(found)
    if missing := found - fields.keys():
        raise documents.DocumentError("нет значений для полей шаблона: " + ", ".join(sorted(missing)))
    return body


def pdf(data, translate):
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
            scale = min(1.7, 1800 / max(w, h))
            pixels += w * h * scale ** 2
            if pixels > 90_000_000:
                raise documents.DocumentError("для перевода с макетом разделите PDF на части")
            if translate:
                canvas.setPageSize((w, h))
                canvas.drawImage(ImageReader(page.render(scale=scale).to_pil()), 0, 0, w, h)
            layer = page.get_textpage()
            for i in range(layer.count_rects()):
                l, b, r, t = layer.get_rect(i)
                text = layer.get_text_bounded(l, b, r, t).strip()
                if not text or r <= l or t <= b:
                    continue
                replacement = yield text
                if translate:
                    replacement = " ".join(replacement.split())
                    size = min(t - b, (r - l) / max(0.1, pdfmetrics.stringWidth(replacement, "Studio", 1)))
                    canvas.setFillColorRGB(1, 1, 1)
                    canvas.rect(l, b, r-l, t-b, fill=1, stroke=0)
                    canvas.setFillColorRGB(0, 0, 0)
                    canvas.setFont("Studio", size)
                    canvas.drawString(l, b + (t - b - size) / 2 + size * .2, replacement)
            layer.close()
            page.close()
            if translate:
                canvas.showPage()
        if translate:
            canvas.save()
    return out.getvalue()


def layout(suffix, data, translations=None, *, bilingual=False, rich=True):
    """Read or replay identical units. Fail closed on missing, reordered or incomplete translations."""
    blocks = []
    pending = iter(translations or ())

    def unit(text):
        try:
            return core.layout_unit(text, suffix, blocks, None if translations is None else pending)
        except ValueError as exc:
            if not str(exc):
                raise
            raise documents.DocumentError(str(exc)) from None

    if suffix == ".srt":
        try:
            result = core.layout_srt(documents._plain(data), blocks, None if translations is None else pending,
                                     bilingual, html.unescape)
        except ValueError as exc:
            if not str(exc):
                raise
            raise documents.DocumentError(str(exc)) from None
    elif suffix == ".pdf":
        task = pdf(data, translations is not None)
        value = None
        while True:
            try:
                line = task.send(value)
            except StopIteration as done:
                result = done.value
                break
            value = unit(line)
    elif suffix in {".docx", ".xlsx", ".xlsm", ".pptx"}:
        def edit(nodes, text):
            value = unit(text)
            if translations is not None:
                replace(nodes, 0, len(text), value)
        try:
            result = office(data, suffix, edit, rich=rich)
            if translations is not None and next(pending, None) is not None:
                raise ValueError()
        except (ValueError, StopIteration):
            if rich and translations is not None and suffix == ".docx":
                return layout(suffix, data, translations, rich=False)
            raise
    else:
        raise ValueError()
    if translations is None:
        if not blocks:
            raise documents.DocumentError("нет текста для перевода")
        return blocks
    if next(pending, None) is not None:
        raise ValueError()
    return result
