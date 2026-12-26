"""Detailed reading for the explicit file dialog. Chat and KB indexing keep their original visibility."""
import posixpath
import re
from defusedxml.ElementTree import fromstring

import documents
import office_tools as office
from studio_native import core

W = documents.W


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
    return core.word_content(root, annotations, detailed, W)


def slides(data):
    with office.package(data) as z:
        def parts(path):
            return "\n".join(t.text or "" for t in fromstring(z.read(path)).findall(".//{*}t"))
        names = z.namelist()
        pages = core.slide_paths(names)
        names = set(names)
        if "ppt/_rels/presentation.xml.rels" in names:
            links = [(r.get("Id"), r.get("Target")) for r in fromstring(z.read("ppt/_rels/presentation.xml.rels"))]
            ids = [n.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id")
                   for n in fromstring(z.read("ppt/presentation.xml")).findall(".//{*}sldId")]
            pages = core.slide_order(pages, links, ids)
        for i, path in enumerate(pages, 1):
            yield f"Слайд {i}\n{parts(path)}"
            rels = "ppt/slides/_rels/" + posixpath.basename(path) + ".rels"
            if rels in names:
                links = [(r.get("Type", ""), r.get("Target")) for r in fromstring(z.read(rels))]
                for notes in core.slide_notes(names, links):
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
    return core.book_header(title, authors)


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
            text = core.sheet_text(office.sheet_rows(data, all_sheets=True), limit)
        else:
            rows = office.text_rows(documents._plain(data))[:limit]
            breaks = re.compile(r"[\r\n\t]+")
            text = "\n".join("\t".join(breaks.sub(" ", cell) for cell in row) for row in rows)
    else:
        text = documents.extract(name, data)
    meta = book_metadata(suffix, data) if suffix in (".epub", ".fb2") else ""
    limit = int(opts.get("max_chars") or documents.TEXT_MAX_CHARS)
    try:
        return core.reading_text(text, meta, bool(opts.get("djvu")), limit, documents.TEXT_MAX_CHARS)
    except (ValueError, OverflowError):
        raise documents.DocumentError("проверьте предел символов") from None
