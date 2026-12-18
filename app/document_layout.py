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

STAMP = r"(?:\d{1,3}:)?\d\d:\d\d[.,]\d{3}"
CUE = re.compile(rf"({STAMP})\s+-->\s+({STAMP})(.*)")
XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"


def millis(value):
    h, m, s, ms = ([0] + list(map(int, re.split("[:,.]", value))))[-4:]
    return ((h * 60 + m) * 60 + s) * 1000 + ms


def stamp(ms):
    return f"{ms // 3600000:02}:{ms // 60000 % 60:02}:{ms // 1000 % 60:02},{ms % 1000:03}"


def cues(text, *, vtt=False):
    last = None
    for block in re.split(r"\n\n+" if vtt else r"\n[ \t]*\n", text.replace("\r", "").strip()):
        lines = block.splitlines()
        for i, line in enumerate(lines[:2]):
            match = CUE.fullmatch(line.strip())
            if not match:
                continue
            start, end, extra = match.groups()
            body = "\n".join(lines[i+1:]).strip()
            if vtt:
                # The leading space-only line belongs to the cue. Rolling captions repeat the previous line.
                visible = []
                for part in body.splitlines():
                    words = " ".join(html.unescape(re.sub(r"<[^>]*>", "", part)).split())
                    if words and words != last:
                        visible.append(words)
                        last = words
                if not visible:
                    break
                body = "\n".join(visible)
            if millis(start) >= millis(end) or not body:
                raise documents.DocumentError("проверьте время и текст субтитров")
            yield start, end, "" if vtt else extra, body
            break
        else:
            if not vtt:
                raise documents.DocumentError("ожидаются субтитры SRT")


def subtitles(text, width=42, *, vtt=False):
    out = []
    for start, end, _, body in cues(text, vtt=vtt):
        lines = textwrap.wrap(" ".join(body.split()), max(20, min(80, width)))
        n = (len(lines) + 1) // 2
        a, b = millis(start), millis(end)
        if b - a < n:
            raise documents.DocumentError("слишком короткая реплика")
        for i in range(n):
            part = "\n".join(lines[i*2:i*2+2])
            t1, t2 = stamp(a + (b-a)*i//n), stamp(a + (b-a)*(i+1)//n)
            out.append(f"{len(out)+1}\n{t1} --> {t2}\n{part}\n")
    if not out:
        raise documents.DocumentError("нет реплик")
    return "\n".join(out)


def replace(nodes, start, end, value):
    offset = 0
    for node in nodes:
        text = node.text or ""
        stop = offset + len(text)
        if start < stop and offset < end:
            node.text = text[:max(0, start-offset)] + (value if offset <= start else "") + text[max(0, end-offset):]
            node.set(XML_SPACE, "preserve")
        offset = stop


def office(data, suffix, edit):
    """Edit only text nodes. Preserve the rest of the package, including charts, styles and formulas."""
    out = BytesIO()
    with office_tools.package(data) as archive, ZipFile(out, "w", ZIP_DEFLATED) as result:
        for path in archive.namelist():
            raw = archive.read(path)
            word = suffix == ".docx"
            if (re.fullmatch(r"word/(document|header\d+|footer\d+|footnotes|endnotes)\.xml", path) if word else
                    re.fullmatch(r"xl/(sharedStrings|worksheets/sheet\d+)\.xml", path)):
                tree = etree.fromstring(raw, etree.XMLParser(resolve_entities=False, no_network=True))
                for p in tree.iter(documents.W + "p" if word else ("{*}si" if path.endswith("sharedStrings.xml") else "{*}is")):
                    nodes = list(p.iter(documents.W + "t" if word else "{*}t"))
                    text = "".join(t.text or "" for t in nodes)
                    if text.strip():
                        edit(nodes, text)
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


def layout(suffix, data, translations=None, *, bilingual=False):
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
        if suffix == ".srt":
            return text[:len(text) - len(text.lstrip())] + translated.strip() + text[len(text.rstrip()):]
        return translated

    if suffix == ".srt":
        lines = []
        for n, (a, b, extra, text) in enumerate(cues(documents._plain(data)), 1):
            # Keep markup, cue positions and line breaks out of the model's output.
            body = "".join(
                p if not p.strip() or p.startswith("<") else unit(p) for p in re.split(r"(<[^>]*>|\n)", text))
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
    elif suffix in {".docx", ".xlsx"}:
        def edit(nodes, text):
            value = unit(text)
            if translations is not None:
                replace(nodes, 0, len(text), value)
        result = office(data, suffix, edit)
    else:
        raise ValueError()
    if translations is None:
        if not blocks:
            raise documents.DocumentError("нет текста для перевода")
        return blocks
    if next(pending, None) is not None:
        raise ValueError()
    return result
