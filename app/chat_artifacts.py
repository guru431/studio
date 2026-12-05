"""Text files delivered by a chat answer, including standalone HTML and SVG from older model prompts."""
import re

from markdown_it import MarkdownIt

from media import WEB_PREVIEW_MAX


MAX_FILES = 16
PARSER = MarkdownIt("commonmark")
FILENAME = re.compile(r"[^<>:\"/\\|?*\x00-\x1f\x7f-\x9f]{1,160}\.[a-z0-9]{1,16}", re.IGNORECASE)
WEB_FILENAME = re.compile(r"\.(?:html?|svg)(?=$|[)\s`])", re.IGNORECASE)
HTML = re.compile(r"\s*(?:<!doctype\s+html\b[^>]*>\s*|<html\b[^>]*>).*?</html\s*>\s*\Z", re.I | re.S)
SVG = re.compile(r"\s*(?:<\?xml[^?]*\?>\s*)?<svg\b[^>]*(?:/>|>.*?</svg\s*>)\s*\Z", re.I | re.S)
BINARY = {".pdf", ".docx", ".xlsx", ".pptx", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".mp3", ".mp4", ".zip"}


def _named(info, requested, caption=""):
    words = info.split(maxsplit=1)
    label = words[-1] if words else ""
    key, sep, value = label.partition("=")
    explicit = bool(sep) and key in ("file", "filename")
    name = (value if explicit else label).strip().strip('"\'')
    if len(words) < 2 and not explicit and not FILENAME.fullmatch(name):
        # A filename on its own Markdown heading or label immediately before the fence.
        name = re.sub(r"^#{1,6}\s+", "", caption.strip())
        for marker in ("**", "`"):
            if name.startswith(marker) and name.endswith(marker):
                name = name[len(marker):-len(marker)].strip()
    if name.startswith(".") or not FILENAME.fullmatch(name) or name[name.rfind("."):].lower() in BINARY:
        return None
    if len(words) < 2 and not explicit:
        # A bare dotted language tag can describe a snippet. Materialize it only when requested.
        if not re.search(r"(?<![\w./\\-])" + re.escape(name) + r"(?![\w-]|\.\w)", requested):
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
    lines = answer.split("\n")
    if "```" not in answer and "~~~" not in answer:
        kind = _web_kind(answer)
        if not kind:
            return []
        data = answer.encode("utf-8")
        return [("index.html" if kind == "html" else "image.svg", "text/plain", data)] if len(data) <= WEB_PREVIEW_MAX else []
    fences, mentioned = [], set()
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
                fences.append((_named(token.info.strip(), requested, caption), token.content))
    rendered = {}
    for name, content in fences:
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
