"""Эталон оформления DOCX, проверок печати и состояния выгрузки."""
import zlib
from urllib.parse import urlsplit

from .reference_reply_word import reply_word


def _link(paragraph, url, runs):
    from docx.opc.constants import RELATIONSHIP_TYPE
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    try:
        target = urlsplit(url or "")
    except ValueError:
        target = None
    before = len(paragraph.runs)
    _inline(paragraph, runs)
    if target is None or target.scheme not in ("http", "https") or not target.netloc or target.username is not None:
        return
    hyperlink = OxmlElement("w:hyperlink")
    hyperlink.set(qn("r:id"), paragraph.part.relate_to(url, RELATIONSHIP_TYPE.HYPERLINK, is_external=True))
    for run in paragraph.runs[before:]:
        run.underline = True
        hyperlink.append(run._r)
    paragraph._p.append(hyperlink)


def _inline(paragraph, runs):
    for kind, value, formatting in runs:
        if kind == "link":
            _link(paragraph, value, formatting)
            continue
        run = paragraph.add_run(value)
        for name in formatting:
            setattr(run.font, name, True)
        if kind == "code":
            run.font.name = "Courier New"


def _table(document, rows):
    from docx.oxml import OxmlElement

    table = document.add_table(rows=0, cols=len(rows[0]))
    table.style = "Table Grid"
    for index, row in enumerate(rows):
        target = table.add_row()
        if index == 0:
            target._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
        for cell, runs in zip(target.cells, row):
            _inline(cell.paragraphs[0], runs)


def reply_word_body(document, nodes):
    from docx.shared import Mm

    for kind, level, prefix, content in reply_word(nodes):
        if kind == "heading":
            _inline(document.add_heading(level=level), content)
        elif kind in ("paragraph", "quote"):
            paragraph = document.add_paragraph(prefix, style="Quote" if kind == "quote" else None)
            if level:
                paragraph.paragraph_format.left_indent = Mm(level)
            _inline(paragraph, content)
        elif kind == "table":
            _table(document, content)
        elif kind == "code":
            document.add_paragraph().add_run(prefix).font.name = "Courier New"
        elif kind == "hr":
            document.add_paragraph()


def reply_remaining_formats(missing, names):
    return missing.difference(r[0].rpartition(".")[2].lower() for r in names)


def chat_print_tag(tag, attrs, tags, allowed, styles):
    if tag not in tags | {"style"}:
        raise ValueError("pdf")
    for key, value in attrs:
        if key not in allowed or (key == "style" and value not in styles):
            raise ValueError("pdf")


def chat_print_html(rendered):
    return rendered.replace("<pre>", '<pre style="white-space:pre-wrap;overflow-wrap:anywhere">')


def chat_pdf_env(environ, root, timeout, browser):
    env = {key: environ[key] for key in ("PATH", "LANG", "SYSTEMROOT", "LOCALAPPDATA", "MD2PDF_BROWSER")
           if key in environ}
    env["MD2PDF_TIMEOUT"] = str(timeout)
    env["TMPDIR"] = env["TMP"] = env["TEMP"] = str(root)
    env["HOME"] = str(root)
    env["XDG_CONFIG_HOME"] = str(root / "config")
    env["XDG_CACHE_HOME"] = str(root / "cache")
    if browser is not None:
        env["MD2PDF_BROWSER"] = str(browser)
    return env


def chat_archive_size(text, local):
    return len(text) + sum(item[2] or 0 for item in local)


def chat_archive_crc(data, prior):
    return zlib.crc32(data, prior)


def chat_archive_create(archives, token, uid, chat_id, lang, now, limits):
    ttl, keep = limits
    for old in [t for t, held in archives.items() if now - held[3] > ttl]:
        del archives[old]
    archives[token] = (uid, chat_id, lang, now)
    for old in [t for t, held in archives.items() if held[0] == uid][:-keep]:
        del archives[old]


def chat_archive_lookup(archives, token, uid, now, ttl):
    held = archives.get(token)
    if held is None or held[0] != uid or now - held[3] > ttl:
        return None
    return held
