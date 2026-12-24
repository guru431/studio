"""Stable translation units for Office, text PDFs and subtitles."""
from io import BytesIO
from pathlib import Path
import re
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
    offset = 0
    for node in nodes:
        text = node.text or ""
        stop = offset + len(text)
        if start < stop and offset < end:
            node.text = text[:max(0, start-offset)] + (value if offset <= start else "") + text[max(0, end-offset):]
            node.set(XML_SPACE, "preserve")
        offset = stop


def office(data, suffix, edit, *, rich=False):
    """Edit only text nodes. Preserve the rest of the package, including charts, styles and formulas."""
    out = BytesIO()
    with office_tools.package(data) as archive, ZipFile(out, "w", ZIP_DEFLATED) as result:
        for path in archive.namelist():
            raw = archive.read(path)
            word = suffix == ".docx"
            slides = suffix == ".pptx"
            if word:
                match = re.fullmatch(r"word/(document|header\d+|footer\d+|footnotes|endnotes|comments)\.xml", path)
                match = match and (rich or not path.endswith("/comments.xml"))
            elif slides:
                match = re.fullmatch(r"ppt/(slides/slide|notesSlides/notesSlide)\d+\.xml", path)
            else:
                match = re.fullmatch(r"xl/(sharedStrings|worksheets/sheet\d+)\.xml", path)
            if match:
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
        for m in reversed(list(office_tools.FIELD.finditer(text))):
            key = m[1].strip()
            found.add(key)
            if not preview and key in fields:
                replace(nodes, m.start(), m.end(), str(fields[key]))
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
        source = " ".join(text.split())
        if translations is None:
            if len(blocks) >= 12000 or len(source) > 3000:
                raise documents.DocumentError("слишком много фрагментов или длинный абзац для сохранения макета")
            blocks.append({"source": source, "box": {"layout": suffix}})
            return text
        original, translated = next(pending)
        if source != original or not translated:
            raise ValueError()
        if suffix in (".srt", ".docx", ".pptx"):
            return text[:len(text) - len(text.lstrip())] + translated.strip() + text[len(text.rstrip()):]
        return translated

    if suffix == ".srt":
        lines = []
        for n, (a, b, extra, text) in enumerate(cues(documents._plain(data)), 1):
            previous = len(blocks)
            # Keep markup, cue positions and line breaks out of the model's output.
            body = "".join(
                p if not p.strip() or p.startswith("<") else unit(p) for p in re.split(r"(<[^>]*>|\n)", text))
            if translations is None:
                seconds = (millis(b)-millis(a))/1000
                total = sum(len(part["source"]) for part in blocks[previous:])
                for part in blocks[previous:]:
                    part["box"].update(cue=n, budget=max(1, round(17*seconds*len(part["source"])/total)))
            if bilingual:
                body = text + "\n" + body
            lines.append(f"{n}\n{a} --> {b}{extra}\n{body}\n")
        result = "\n".join(lines).encode()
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
