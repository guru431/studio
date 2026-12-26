"""Разобранные узлы документов, сноски, слайды и метаданные книг."""
import posixpath
import re

from .reference_editions import book_header, epub_pages, slide_notes, slide_order, slide_paths


def word_xml(root, W):
    paragraphs = ("".join(t.text or "" for t in p.iter(f"{W}t")) for p in root.iter(f"{W}p"))
    return "\n".join(paragraphs)


def word_notes(names, read_tree, W):
    annotations = {}
    for tag in ("footnote", "endnote", "comment"):
        path = f"word/{tag}s.xml"
        if path in names:
            for part in read_tree(path):
                annotations[tag, part.get(W+"id")] = " ".join(
                    n.text or "" for n in part.iter(W+"t"))
    return annotations


def office_edit(tree, suffix, path, rich, edit, W, sub_element):
    word = suffix == ".docx"
    slides = suffix == ".pptx"
    if word:
        tag = W + "p"
    elif slides:
        tag = "{http://schemas.openxmlformats.org/drawingml/2006/main}p"
    else:
        tag = "{*}si" if path.endswith("sharedStrings.xml") else "{*}is"
    for p in tree.iter(tag):
        nodes = list(p.iter(W + "t" if word else "{*}t"))
        if rich and word:
            nodes = list(p.iter(W+"t", W+"delText"))
        if rich and (word or slides):
            for node in nodes:
                if (node.text or "").strip():
                    edit([node], node.text)
        else:
            text = "".join(t.text or "" for t in nodes)
            if text.strip():
                edit(nodes, text)
    if rich and word:
        for table in tree.iter(W+"tbl"):
            props = table.find(W+"tblPr")
            if props is not None:
                layout = props.find(W+"tblLayout")
                if layout is None:
                    layout = sub_element(props, W+"tblLayout")
                layout.set(W+"type", "autofit")


def slide_sections(names, read_tree, detailed):
    def parts(path):
        return "\n".join(t.text or "" for t in read_tree(path).findall(".//{*}t"))
    pages = slide_paths(names)
    names = set(names)
    if not detailed:
        return [parts(path) for path in pages]
    if "ppt/_rels/presentation.xml.rels" in names:
        links = [(r.get("Id"), r.get("Target")) for r in read_tree("ppt/_rels/presentation.xml.rels")]
        ids = [n.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id")
               for n in read_tree("ppt/presentation.xml").findall(".//{*}sldId")]
        pages = slide_order(pages, links, ids)
    sections = []
    for i, path in enumerate(pages, 1):
        sections.append(f"Слайд {i}\n{parts(path)}")
        rels = "ppt/slides/_rels/" + posixpath.basename(path) + ".rels"
        if rels in names:
            links = [(r.get("Type", ""), r.get("Target")) for r in read_tree(rels)]
            for notes in slide_notes(names, links):
                sections.append("Заметки · " + parts(notes))
    return sections


def book_metadata(root, fb2):
    if fb2:
        title = root.findtext(".//{*}book-title")
        authors = [" ".join(s.strip() for s in person.itertext() if s.strip())
                   for person in root.findall(".//{*}title-info/{*}author")]
    else:
        title = root.findtext(".//{*}metadata/{*}title")
        authors = [item.text for item in root.findall(".//{*}metadata/{*}creator")]
    return book_header(title, authors)


def epub_sections(root, book):
    items = {t.get("id"): t.get("href") for t in book.findall(".//{*}item")}
    ids = [ref.get("idref") for ref in book.findall(".//{*}itemref")]
    return epub_pages(root, items, ids)


def fb2_text(book):
    return "\n".join("".join(p.itertext()) for p in book.findall(".//{*}p"))


def csv_sample(rows, limit):
    breaks = re.compile(r"[\r\n\t]+")
    return "\n".join("\t".join(breaks.sub(" ", cell) for cell in row) for row in rows[:limit])
