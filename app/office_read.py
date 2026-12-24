"""Detailed reading for the explicit file dialog. Chat and KB indexing keep their original visibility."""
import posixpath
import re
from defusedxml.ElementTree import fromstring

import documents
import office_tools as office

W = documents.W
TERMS = re.compile(r"(?i)\b(?:форм[а-я]*\s+передач[а-я]*|калибр[а-я]*)\b")


def word(data, detailed):
    with office.package(data) as archive:
        root = fromstring(archive.read("word/document.xml"))
        annotations = {}
        if detailed:
            for tag in ("footnote", "endnote", "comment"):
                path = f"word/{tag}s.xml"
                if path in archive.namelist():
                    for part in fromstring(archive.read(path)):
                        annotations[tag, part.get(W+"id")] = " ".join(
                            n.text or "" for n in part.iter(W+"t"))
    result, terms, targets = [], [], {}
    section = ""
    for p in root.iter(W+"p"):
        pieces = []
        for node in p.iter():
            tag = node.tag.removeprefix(W)
            if tag == "t":
                pieces.append(node.text or "")
            elif detailed:
                if tag == "delText":
                    pieces.append("[-" + (node.text or "") + "-]")
                elif tag == "ins":
                    pieces.append("[+]")
                elif tag in ("footnoteReference", "endnoteReference", "commentReference"):
                    key = tag.removesuffix("Reference")
                    ident = node.get(W+"id")
                    pieces.append(f" [{key} {ident} · {annotations.get((key, ident), '')}]")
                elif tag == "commentRangeStart":
                    pieces.append(f"[comment {node.get(W+'id')}]")
                elif tag == "instrText":
                    ref = re.search(r"\b(?:PAGE)?REF\s+([^\s\\]+)", node.text or "", re.I)
                    if ref:
                        pieces.append(f"[REF {ref[1]}]")
        text = "".join(pieces)
        style = p.find(f"{W}pPr/{W}pStyle")
        if style is not None and re.search(r"heading|заголовок", style.get(W+"val", ""), re.I):
            section = text[:120]
        if detailed:
            for mark in p.iter(W+"bookmarkStart"):
                targets[mark.get(W+"name")] = text[:200]
            if TERMS.search(text) and len(terms) < 100:
                terms.append(f"{section} · {text[:500]}")
        result.append(text)
    if detailed:
        result.extend(f"REF {key} → {text}" for key, text in targets.items() if key)
        if terms:
            result.extend(["\nТермины", *terms])
    return "\n".join(result)


def slides(data):
    with office.package(data) as z:
        def parts(path):
            return "\n".join(t.text or "" for t in fromstring(z.read(path)).findall(".//{*}t"))
        pages = sorted((p for p in z.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", p)),
                       key=lambda p: int(re.search(r"\d+", p)[0]))
        if "ppt/_rels/presentation.xml.rels" in z.namelist():
            links = {r.get("Id"): posixpath.normpath("ppt/" + r.get("Target"))
                     for r in fromstring(z.read("ppt/_rels/presentation.xml.rels"))}
            order = [links.get(n.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"))
                     for n in fromstring(z.read("ppt/presentation.xml")).findall(".//{*}sldId")]
            if order and set(order) == set(pages):
                pages = order
        for i, path in enumerate(pages, 1):
            yield f"Слайд {i}\n{parts(path)}"
            rels = "ppt/slides/_rels/" + posixpath.basename(path) + ".rels"
            if rels in z.namelist():
                for link in fromstring(z.read(rels)):
                    if link.get("Type", "").endswith("/notesSlide"):
                        notes = posixpath.normpath("ppt/slides/" + link.get("Target"))
                        if notes.startswith("ppt/notesSlides/") and notes in z.namelist():
                            yield "Заметки · " + parts(notes)


def book_metadata(suffix, data):
    if suffix == ".fb2":
        root = fromstring(data)
        title = root.findtext(".//{*}book-title")
        authors = [" ".join(s.strip() for s in person.itertext() if s.strip())
                   for person in root.findall(".//{*}title-info/{*}author")]
    else:
        with office.package(data) as archive:
            root = fromstring(archive.read("META-INF/container.xml")).find(".//{*}rootfile").get("full-path")
            info = fromstring(archive.read(root))
            title = info.findtext(".//{*}metadata/{*}title")
            authors = [item.text for item in info.findall(".//{*}metadata/{*}creator")]
    return " · ".join(v for v in [title, *authors] if v)


def djvu_pdf(data, layer):
    from io import BytesIO
    import ocr_pdf
    import pdf_tools

    pages = layer.decode("utf-8").split("\f")
    if pages and not pages[-1].strip():
        pages.pop()
    reader = pdf_tools.PdfReader(BytesIO(data))
    if len(reader.pages) != len(pages) or len(pages) > 500:
        raise documents.DocumentError("Проверьте текстовый слой DjVu")
    source = [ocr_pdf.Page(index=i, lines=ocr_pdf.flow(text)) for i, text in enumerate(pages)]
    return ocr_pdf.build(data, source, output=pdf_tools._Output())


def read(name, data, opts):
    suffix = "." + name.lower().rsplit(".", 1)[-1]
    if suffix == ".docx":
        text = word(data, bool(opts.get("annotations")))
    elif suffix == ".pptx":
        text = "\n\n".join(slides(data))
    elif suffix in (".xlsx", ".csv", ".tsv") and opts.get("first_rows"):
        limit = int(opts["first_rows"])
        if not 1 <= limit <= 10000:
            raise documents.DocumentError("укажите от 1 до 10 000 строк")
        if suffix == ".xlsx":
            text = "\n".join(f"{sheet} [{i}] " + "\t".join(row)
                             for sheet, i, row in office.sheet_rows(data, all_sheets=True) if i <= limit)
        else:
            text = "\n".join("\t".join(row) for row in office.text_rows(documents._plain(data))[:limit])
    else:
        text = documents.extract(name, data)
    if suffix in (".epub", ".fb2"):
        if meta := book_metadata(suffix, data):
            text = meta + "\n\n" + text
    if opts.get("djvu"):
        count = max(1, text.count("\f") + int(bool(text.rsplit("\f", 1)[-1].strip())))
        text = f"DjVu · {count} стр.\n" + (text if text.strip() else "Скан без текстового слоя")
    limit = int(opts.get("max_chars") or documents.TEXT_MAX_CHARS)
    if not 1 <= limit <= documents.TEXT_MAX_CHARS:
        raise documents.DocumentError("проверьте предел символов")
    return text[:limit]
