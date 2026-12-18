"""Text files delivered by a chat answer, including standalone HTML and SVG from older model prompts."""
import re

from markdown_it import MarkdownIt

from chat_file_labels import FILENAME, TAGS, alternate_fence, leading_filename, requested_name, safe_name, wrapped_files
from media import WEB_PREVIEW_MAX


MAX_FILES = 16
PARSER = MarkdownIt("commonmark").disable(["emphasis", "balance_pairs", "fragments_join"])
WEB_FILENAME = re.compile(r"\.(?:html?|svg)(?=$|[)\s`])", re.IGNORECASE)
HTML = re.compile(r"\s*(?:<!doctype\s+html\b[^>]*>\s*|<html\b[^>]*>).*?</html\s*>\s*\Z", re.I | re.S)
SVG = re.compile(r"\s*(?:<\?xml[^?]*\?>\s*)?<svg\b[^>]*(?:/>|>.*?</svg\s*>)\s*\Z", re.I | re.S)


def _named(info, requested, caption=""):
    alternative = alternate_fence(info, requested)
    if alternative is not None:
        return alternative
    words = info.split(maxsplit=1)
    label = words[-1] if words else ""
    key, sep, value = label.partition("=")
    if len(words) == 2 and words[0] in TAGS and sep and key == "name":
        return None  # An unmatched metadata attribute is not a literal filename.
    explicit = bool(sep) and key in ("file", "filename")
    name = (value if explicit else label).strip().strip('"\'')
    if len(words) < 2 and not explicit and not FILENAME.fullmatch(name):
        # A filename on its own Markdown heading or label immediately before the fence.
        name = re.sub(r"^#{1,6}\s+", "", caption.strip())
        for marker in ("**", "`"):
            if name.startswith(marker) and name.endswith(marker):
                name = name[len(marker):-len(marker)].strip()
    if not safe_name(name):
        return None
    if len(words) < 2 and not explicit:
        # A bare dotted language tag can describe a snippet. Materialize it only when requested.
        if not requested_name(name, requested):
            return None
    return name


def _web_kind(text):
    if HTML.fullmatch(text):
        return "html"
    if SVG.fullmatch(text):
        return "svg"


def collect(answer, requested=""):
    """Only completed, named file blocks or complete web documents are materialized. Ordinary snippets stay in chat."""
    answer = answer.replace("\r\n", "\n").replace("\r", "\n")
    wrapped = wrapped_files(answer, requested, MAX_FILES, WEB_PREVIEW_MAX)
    if wrapped is not None:
        return [(name, "text/plain", data) for name, data in wrapped]
    lines = answer.split("\n")
    if "```" not in answer and "~~~" not in answer:
        kind = _web_kind(answer)
        if not kind:
            return []
        data = answer.encode("utf-8")
        return [("index.html" if kind == "html" else "image.svg", "text/plain", data)] if len(data) <= WEB_PREVIEW_MAX else []
    fences, mentioned, first_lines = [], set(), set()
    for token in PARSER.parse(answer):
        if token.type == "inline":
            mentioned.update(child.content for child in token.children or ()
                             if child.type == "code_inline" and FILENAME.fullmatch(child.content))
        if token.type == "fence" and token.map:
            start, end = token.map
            closing = lines[end - 1].strip()
            if closing.startswith(token.markup) and not closing.strip(token.markup[0]):
                pos = start - 1
                while pos >= 0 and not lines[pos].strip():
                    pos -= 1
                caption = lines[pos] if pos >= 0 else ""
                language = token.info.strip()
                name = _named(language, requested, caption)
                inside = None if name else leading_filename(language, token.content.partition("\n")[0], requested)
                if inside:
                    first_lines.add(inside.casefold())
                fences.append((name, token.content, inside))
    rendered = {}
    explicit = {name.casefold() for name, _, _ in fences if name}
    delivery = len(first_lines) >= 2 or any(
        name and content.strip() and requested_name(name, requested) for name, content, _ in fences
    )
    for name, content, inside in fences:
        # A requested filename on line one is also valid alongside conventionally named files.
        if inside and delivery and inside.casefold() not in explicit:
            name, content = inside, content.partition("\n")[2]
        if not content.strip():
            continue
        data = content.encode("utf-8")
        if len(data) > WEB_PREVIEW_MAX:
            continue
        if name is None:
            kind = _web_kind(content)
            if not kind:
                continue
            matches = [item for item in mentioned if item.lower().endswith((".html", ".htm") if kind == "html" else ".svg")]
            name = matches[0] if len(matches) == 1 else ("index.html" if kind == "html" else "image.svg")
            if name.casefold() in rendered and rendered[name.casefold()][2] != data:
                stem, ext = name.rsplit(".", 1)
                name = next(f"{stem}-{i}.{ext}" for i in range(2, MAX_FILES + 2)
                            if f"{stem}-{i}.{ext}".casefold() not in rendered)
        rendered[name.casefold()] = (name, "text/plain", data)
        if len(rendered) == MAX_FILES:
            break
    return list(rendered.values())
