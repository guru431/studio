"""Порядок слайдов, заметок, разделов книги и видимый текст."""
import posixpath
import re
from urllib.parse import unquote


def slide_paths(paths):
    return sorted((p for p in paths if re.fullmatch(r"ppt/slides/slide\d+\.xml", p)),
                  key=lambda p: int(re.search(r"\d+", p)[0]))


def slide_order(pages, links, ids):
    lookup = {key: posixpath.normpath("ppt/" + target) for key, target in links}
    order = [lookup.get(key) for key in ids]
    return order if order and set(order) == set(pages) else pages


def slide_notes(names, links):
    out = []
    for kind, target in links:
        if kind.endswith("/notesSlide"):
            notes = posixpath.normpath("ppt/slides/" + target)
            if notes.startswith("ppt/notesSlides/") and notes in names:
                out.append(notes)
    return out


def epub_pages(root, items, ids):
    pages = {}
    for ident in ids:
        if not ident or not items.get(ident):
            raise ValueError("В оглавлении EPUB отсутствует ссылка на раздел")
        path = posixpath.normpath(posixpath.join(posixpath.dirname(root), unquote(items[ident])))
        pages[path] = None
    return list(pages)


def book_header(title, authors):
    return " · ".join(v for v in [title, *authors] if v)


def reading_text(body, header, djvu, limit, maximum):
    text = header + "\n\n" + body if header else body
    if djvu:
        count = max(1, text.count("\f") + int(bool(text.rsplit("\f", 1)[-1].strip())))
        text = f"DjVu · {count} стр.\n" + (text if text.strip() else "Скан без текстового слоя")
    if not 1 <= limit <= maximum:
        raise ValueError("проверьте предел символов")
    return text[:limit]
