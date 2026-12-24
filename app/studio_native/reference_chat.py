"""Сообщения, выдержки, файлы и ссылки чата. Эталон разработки без сборки Rust."""
import html
from html import escape as html_escape
import re
from urllib.parse import unquote


def chat_document(name, text, excerpt, language):
    name = html_escape(name, quote=True)
    if excerpt:
        return f'<document name="{name}" excerpts="true">\n{text}\n</document>\n\n'
    if language is not None:
        fence = "`" * max(3, max((len(run) for run in re.findall(r"`+", text)), default=0) + 1)
        text = f"{fence}{language}\n{text}\n{fence}"
    return f'<document name="{name}">\n{text}\n</document>\n\n'


def merge_content(first, second):
    """Два сообщения пользователя подряд (ответ между ними — ошибка или пустой): одно — тексты через
    пустую строку, картинки — по порядку. Шаблоны Gemma требуют чередования ролей."""
    if isinstance(first, str) and isinstance(second, str):
        return "\n\n".join(t for t in (first, second) if t)
    parts = [p for c in (first, second) for p in ([{"type": "text", "text": c}] if isinstance(c, str) else c)]
    text = "\n\n".join(p["text"] for p in parts if p["type"] == "text" and p["text"])
    return [{"type": "text", "text": text}] + [p for p in parts if p["type"] != "text"]


def edit_content(content, text, prepend):
    if prepend:
        return _prefix(text, content)
    return _without(content, text)


def _prefix(block: str, content):
    """Найденное прежнего ответа — в начало сообщения пользователя: строке — префиксом, частям — в начало
    первой текстовой части (её нет — новой первой частью)."""
    if isinstance(content, str):
        return block + content
    for n, p in enumerate(content):
        if p["type"] == "text":
            return [*content[:n], {**p, "text": block + p["text"]}, *content[n + 1:]]
    return [{"type": "text", "text": block}, *content]


def _without(content, text: str):
    """Сообщение без первого вхождения `text`: у строки и у текстовых частей."""
    if not text:
        return content
    if isinstance(content, str):
        return content.replace(text, "", 1)
    for n, p in enumerate(content):
        if p["type"] == "text" and text in p["text"]:
            return [*content[:n], {**p, "text": p["text"].replace(text, "", 1)}, *content[n + 1:]]
    return content


def cap_images(messages, left, dropped):
    for m in reversed(messages):
        if not isinstance(m["content"], list):
            continue
        parts = []
        for p in reversed(m["content"]):
            if p["type"] == "image_url":
                if left:
                    left -= 1
                else:
                    p = {"type": "text", "text": dropped}
            parts.append(p)
        m["content"] = parts[::-1]


def photo_parts(messages, refs, missing):
    def part(p):
        if missing is None:
            url = p.get("image_url", {}).get("url") if p.get("type") == "image_url" else None
            return {"type": "image_url", "media_id": refs[url]} if url in refs else p
        if "media_id" not in p:
            return p
        url = refs[p["media_id"]]
        return {"type": "image_url", "image_url": {"url": url}} if url else {"type": "text", "text": missing}

    return [{**m, "content": [part(p) for p in m["content"]]} if isinstance(m.get("content"), list) else m
            for m in messages]


def model_usage(raw: dict) -> dict:
    """`usage` шлюза → `{in, out, cached, reasoning}`: только целые >= 0 (не bool); чего нет — ключа нет."""
    def number(value):
        return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None

    given, made = raw.get("prompt_tokens_details"), raw.get("completion_tokens_details")
    found = {"in": number(raw.get("prompt_tokens")), "out": number(raw.get("completion_tokens")),
             "cached": number(given.get("cached_tokens")) if isinstance(given, dict) else None,
             "reasoning": number(made.get("reasoning_tokens")) if isinstance(made, dict) else None}
    return {key: value for key, value in found.items() if value is not None}


HEADER = "\n\nEarlier source excerpts and replies, in chronological order within each list. Apply later corrections:\n"
REPLIES = "\n\nEarlier exact replies:\n"
OPENING = "\n\nOpening user request excerpt:\n"
# compose() puts complete user documents before the user's message. Excerpts of large
# documents and image parts are deliberately not copied into a handoff.
DOCUMENT = re.compile(
    r'<document name="[^"\n]{1,200}">\n.{1,4096}?\n</document>(?=\n\n|$)', re.S
)
REFERENCE = re.compile(r"(?=[\w./-]*\d)(?=[\w./-]*[^\W\d_])[\w]+(?:[./-][\w]+)+", re.UNICODE)


def _previous(seed):
    head, sep, body = seed.rpartition(HEADER)
    if sep:
        documents, marker, answers = body.partition(REPLIES)
        tables = [match[0] for match in DOCUMENT.finditer(documents)]
        replies = answers.partition(OPENING)[0].splitlines()
        if marker and "\n\n".join(tables) == documents and all(REFERENCE.fullmatch(r) for r in replies):
            return head, tables, replies
    return seed, [], []


def retain(summary, seed, turns, limit, documents, opening=""):
    """Only copy data present in the selected model input. Store complete entries within the existing budget."""
    _, tables, replies = _previous(seed)
    tables = [t for t in tables if t in documents]
    source = ""
    for turn in turns:
        content = turn["content"]
        if turn["role"] == "user":
            source = (
                content
                if isinstance(content, str)
                else "\n".join(p["text"] for p in content if p.get("type") == "text")
            )
            if documents:
                tables.extend(m[0] for m in DOCUMENT.finditer(source) if m[0] in documents)
        elif turn["role"] == "assistant" and isinstance(content, str):
            line, multiline, _ = content.strip().partition("\n")
            first = line.strip().strip("*`").strip()
            # A single verbatim source row can identify the selected record, too.
            fields = re.split(r"[,;\t]", first, maxsplit=1)
            if not multiline and len(first) <= 100 and len(fields) == 2 and first in source.splitlines():
                first = fields[0].strip()
            if (
                len(first) <= 100
                and REFERENCE.fullmatch(first)
                and re.search(r"(?<![\w./-])" + re.escape(first) + r"(?![\w/-]|\.\w)", source)
            ):
                replies.append(first)
            source = ""

    def recent(items, budget):
        chosen = []
        seen = set()
        for item in reversed(items):
            cost = len(item) + 2
            if item not in seen and cost <= budget:
                chosen.append(item)
                seen.add(item)
                budget -= cost
        return chosen[::-1]

    narrative = _previous(summary)[0]
    # Reserve room for verified inputs before clipping the generated prose.
    space = limit // 2 - len(HEADER) - len(REPLIES)
    opening_limit = max(0, min(240, space // 4 - len(OPENING)))
    first_line = re.split(r"[\r\n]", opening.lstrip()[:opening_limit + 1], maxsplit=1)[0]
    first_sentence = re.split(r"(?<=[.!?])\s+", first_line, maxsplit=1)[0]
    opening_excerpt = ""
    for candidate in (first_line, first_sentence):
        if (tables or replies) and candidate and len(candidate) <= opening_limit:
            opening_excerpt = OPENING + candidate
            space -= len(opening_excerpt)
            break
    tables = recent(tables, space // 2 if replies else space)
    replies = recent(replies, space - sum(len(t) + 2 for t in tables))
    if not tables and not replies and not opening_excerpt:
        return narrative[:limit].rstrip()
    footer = HEADER + "\n\n".join(tables) + REPLIES + "\n".join(replies) + opening_excerpt
    return narrative[:limit - len(footer)].rstrip() + footer


FILENAME = re.compile(r'[^<>:"/\\|?*\x00-\x1f\x7f-\x9f]{1,160}\.[a-z0-9]{1,16}', re.I)
BINARY = {".pdf", ".docx", ".xlsx", ".pptx", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".mp3", ".mp4", ".zip"}
TAGS = {"file", "block", "studio", "studio-block", "studio:block", "studio:file"}
ATTRIBUTE = re.compile(r"""\s+([a-z]+)=(?:"([^"<>]*)"|'([^'<>]*)'|([^\s'"<>]+))""")


def safe_name(name):
    return bool(
        not name.startswith(".")
        and FILENAME.fullmatch(name)
        and name[name.rfind(".") :].lower() not in BINARY
    )


def requested_name(name, requested):
    return (
        safe_name(name)
        and re.search(r"(?<![\w./\\-])" + re.escape(name) + r"(?![\w-]|\.\w)", requested) is not None
    )


def leading_filename(language, line, requested):
    language = language.lower()
    extensions = {"md", "markdown"} if language in ("md", "markdown") else {language}
    if line.rpartition(".")[2].lower() in extensions and requested_name(line, requested):
        return line


def _attribute_name(attrs):
    name = None
    while attrs:
        match = ATTRIBUTE.match(attrs)
        if not match:
            return None
        key, *values = match.groups()
        if key in ("name", "file", "filename"):
            if name is not None:
                return None
            name = next(v for v in values if v is not None)
        elif key not in ("format", "lang", "mode"):
            return None
        attrs = attrs[match.end() :]
    return name


def alternate_fence(info, requested):
    label, _, rest = info.partition(" ")
    if rest.startswith("— ") and not requested_name(rest, requested):
        return leading_filename(label, rest[2:].strip(), requested)
    if label in TAGS and rest:
        name = _attribute_name(" " + rest)
    else:
        language, sep, name = info.partition(":")
        if not sep or not re.fullmatch(r"[a-zA-Z0-9_+-]+", language):
            return None
    return name if name and requested_name(name, requested) else None


def wrapped_files(answer, requested, maximum, byte_limit):
    """Recognize a whole response made of requested, closed wrappers. Payloads stay literal."""
    prefix = answer.lstrip()
    if not prefix.startswith("<"):
        return None
    first = re.match(r"<([\w.:-]+)(?=[\s>])", prefix)
    if not first or first[1] not in TAGS and not safe_name(first[1]):
        return None
    files, seen = [], set()
    lines = iter(answer.splitlines(keepends=True))
    for line in lines:
        if not line.strip():
            continue
        opening = re.fullmatch(r"<([\w.:-]+)([^<>]*)>", line.strip())
        if not opening or len(files) >= maximum:
            return []
        tag, attrs = opening.groups()
        name = _attribute_name(attrs.rstrip()) if tag in TAGS else tag if not attrs else None
        if not name or not requested_name(name, requested) or name.casefold() in seen:
            return []
        closing = "</" + tag + ">"
        body = []
        for line in lines:
            if line.strip() == closing:
                break
            body.append(line)
        else:
            return []
        data = "".join(body).encode("utf-8")
        if not data.strip() or len(data) > byte_limit:
            return []
        seen.add(name.casefold())
        files.append((name, data))
    return files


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


def answer_files(answer, requested, maximum, byte_limit, parser):
    """Only completed, named file blocks or complete web documents are materialized. Ordinary snippets stay in chat."""
    answer = answer.replace("\r\n", "\n").replace("\r", "\n")
    wrapped = wrapped_files(answer, requested, maximum, byte_limit)
    if wrapped is not None:
        return wrapped
    lines = answer.split("\n")
    if "```" not in answer and "~~~" not in answer:
        kind = _web_kind(answer)
        if not kind:
            return []
        data = answer.encode("utf-8")
        return [("index.html" if kind == "html" else "image.svg", data)] if len(data) <= byte_limit else []
    fences, mentioned, first_lines = [], set(), set()
    for token in parser.parse(answer):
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
        if len(data) > byte_limit:
            continue
        if name is None:
            kind = _web_kind(content)
            if not kind:
                continue
            matches = [item for item in mentioned if item.lower().endswith((".html", ".htm") if kind == "html" else ".svg")]
            name = matches[0] if len(matches) == 1 else ("index.html" if kind == "html" else "image.svg")
            if name.casefold() in rendered and rendered[name.casefold()][2] != data:
                stem, ext = name.rsplit(".", 1)
                name = next(f"{stem}-{i}.{ext}" for i in range(2, maximum + 2)
                            if f"{stem}-{i}.{ext}".casefold() not in rendered)
        rendered[name.casefold()] = (name, "text/plain", data)
        if len(rendered) == maximum:
            break
    return [(name, data) for name, _, data in rendered.values()]


_LINK = re.compile(r"https?://[^\s<>\"'«»`]+", re.I)
_LINK_TAIL = ".,;:!?)]}"
_TRACKING = re.compile(r"(?:utm_[^=&]*|fbclid|gclid|yclid)(?:=[^&]*)?", re.I)   # метки рекламы в запросе адреса
_VIDEO_TAG = re.compile(r"<[^>]*>")


def subtitle_track(info: dict, requested="") -> "tuple[str, bool] | None":
    """(ключ дорожки, автоматическая): своя на языке ролика, затем автоматическая оригинала, затем любая
    своя; автопереводы (`en` у русского ролика) — нет."""
    lang = info.get("language")
    subs = {k: v for k, v in (info.get("subtitles") or {}).items() if k != "live_chat"}
    auto = info.get("automatic_captions") or {}
    if requested:
        for tracks, generated in ((subs, False), (auto, True)):
            for name in (requested + "-orig", requested):
                if name in tracks:
                    return name, generated
        return None
    if lang and lang in subs:
        return lang, False
    if lang and f"{lang}-orig" in auto:
        return f"{lang}-orig", True
    if lang and lang in auto:
        return lang, True
    orig = [k for k in auto if k.endswith("-orig")]
    if orig:
        return orig[0], True
    if subs:
        return next(iter(subs)), False
    return None


def _video_seconds(stamp: str) -> float:
    """«00:01:02.500» или «01:02.500» → секунды."""
    return sum(float(p) * 60 ** i for i, p in enumerate(reversed(stamp.split(":"))))


def video_clock(sec: float) -> str:
    h, rest = divmod(int(sec), 3600)
    m, s = divmod(rest, 60)
    return f"{h}:{m:02}:{s:02}" if h else f"{m}:{s:02}"


def video_transcript(vtt, paragraph) -> str:
    """Текст субтитров: без заголовка, строк времени и тегов; строка, равная последней выведенной, —
    повтор «бегущих» автосубтитров; абзац с отметкой `[м:сс]` — не чаще раза в paragraph."""
    paragraphs, start, last, in_cue, cue = [], None, None, False, 0.0
    for line in vtt.splitlines():
        if "-->" in line:
            try:
                cue, in_cue = _video_seconds(line.split("-->")[0].strip()), True
            except ValueError:
                in_cue = False
        elif not line:                           # реплика кончается пустой строкой; « » — внутри неё
            in_cue = False
        elif in_cue:
            text = " ".join(html.unescape(_VIDEO_TAG.sub("", line)).split())
            if not text or text == last:
                continue
            last = text
            if start is None or cue >= start + paragraph:
                start = cue
                paragraphs.append([f"[{video_clock(cue)}]"])
            paragraphs[-1].append(text)
    return "\n\n".join(" ".join(p) for p in paragraphs)


def _bare(url: str) -> str:
    return url.strip().split("#", 1)[0]


def link_key(url: str) -> str:
    """Адрес для сравнения: без пробелов по краям, фрагмента, меток рекламы (`utm_*`, `fbclid`…) и одного «/» в
    конце; схема и хост — в нижнем регистре, %-коды раскрыты (модель пишет «/wiki/Москва» вместо
    «/wiki/%D0%9C…» и наоборот, снимает метки)."""
    url = _bare(url)
    head, sep, rest = url.partition("://")
    if sep:
        cut = min((i for i in (rest.find("/"), rest.find("?")) if i >= 0), default=len(rest))
        url = f"{head.lower()}://{rest[:cut].lower()}{rest[cut:]}"
    base, mark, query = url.partition("?")
    if mark:
        kept = [p for p in query.split("&") if p and not _TRACKING.fullmatch(p)]
        url = base + ("?" + "&".join(kept) if kept else "")
    url = unquote(url)
    return url[:-1] if url.endswith("/") else url


def web_links(text, max_length) -> dict[str, str]:
    """Адреса http(s) в тексте: norm → адрес, как записан (без фрагмента); хвостовая пунктуация («…/a).») — и с
    ней, и без неё: скобка бывает частью адреса."""
    out = {}
    for m in _LINK.finditer(text or ""):
        if max_length is not None and m.end() - m.start() > max_length:
            continue
        url = _bare(m.group(0))
        out.setdefault(link_key(url), url)
        while url and url[-1] in _LINK_TAIL:
            url = url[:-1]
            out.setdefault(link_key(url), url)
    return out


def result_links(rows) -> dict[str, str]:
    """Адреса результатов шага поиска: norm → адрес выдачи (без фрагмента)."""
    return {link_key(r["url"]): _bare(r["url"]) for r in rows
            if isinstance(r, dict) and isinstance(r.get("url"), str)}
