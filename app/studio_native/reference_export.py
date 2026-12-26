"""Markdown чата и записи ZIP для сравнения с ядром."""
import html
import json
import re
import struct


_LABEL = re.compile(r"Собеседник (\d+)")


def transcript_stamp(seconds: float) -> str:
    """мм:сс, с часом — ч:мм:сс."""
    s = max(0, int(seconds))
    h, rest = divmod(s, 3600)
    return f"{h}:{rest // 60:02d}:{rest % 60:02d}" if h else f"{rest // 60:02d}:{rest % 60:02d}"


def _turn(segment, lang, english, server_word):
    speaker = segment.get("speaker") or ""
    found = _LABEL.fullmatch(speaker) if speaker == segment.get("label") else None
    if found and lang == "en":
        speaker = english["Собеседник {}"].format(found[1])
    text = server_word(segment["text"], lang) if segment.get("system") and lang == "en" else segment["text"]
    return speaker, text


def _transcript_rows(segments, lang, english, server_word):
    for segment in segments:
        speaker, text = _turn(segment, lang, english, server_word)
        stamp = transcript_stamp(segment["start"])
        yield (f"{speaker} · {stamp}" if speaker else stamp, text)


def transcript_txt(segments, lang, english, server_word):
    return "\n".join(f"{head}\n{text}\n" for head, text in _transcript_rows(segments, lang, english, server_word))


def transcript_word(segments, title, lang, english, server_word):
    from .reference_documents import word_transcript
    return word_transcript(title, list(_transcript_rows(segments, lang, english, server_word)))


def transcript_captions(segments, raw, limits, lang, english, server_word):
    from .reference_speech import transcript_srt
    rows = [(s["start"], s["end"], *_turn(s, lang, english, server_word),
             bool(s.get("edited")), bool(s.get("system"))) for s in segments]
    return transcript_srt(rows, raw, *limits)


def scan_sections(pages, lang, english, server_word):
    def word(key, *values):
        return (english[key] if lang == "en" else key).format(*values)

    def body(page):
        if page["state"] in ("done", "layer"):
            return str(page["text"] or "")
        if page["state"] == "blank":
            return word("[пустая страница]")
        return (word("[не распознана: {}]", server_word(page["detail"], lang)) if page["detail"]
                else word("[не распознана]"))

    return [(word("Страница {}", page["n"]), body(page), page["state"] in ("done", "layer"))
            for page in pages]


def _plain(value) -> str:
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=2)


def _fenced(value) -> str:
    text = _plain(value)
    size = max((len(match[0]) for match in re.finditer(r"`+", text)), default=0) + 1
    fence = "`" * max(3, size)
    return f"{fence}\n{text}\n{fence}"


def _lines(text: str) -> str:
    return re.sub(r"\r\n?", "\n", text)


# What would make a line of a user's message a heading, quote, list, rule, table, fence or HTML block.
_LINE_START = re.compile(r"^( {0,3})(\d{1,9}(?=[.)])|[#>+\-*=_~`|<])", re.M)


def _literal(text: str) -> str:
    """A user's message for the .md file: shown line by line, as the chat shows it, never as Markdown.
    A line `## Помощник` inside it cannot pass for the start of the model's answer."""
    text = _LINE_START.sub(lambda m: m[1] + (m[2] + "\\" if m[2][0].isdigit() else "\\" + m[2]), _lines(text))
    lines = text.split("\n")
    return "\n".join(line + "  " if line.strip() and n + 1 < len(lines) and lines[n + 1].strip() else line
                     for n, line in enumerate(lines))


def _inline(value) -> str:
    """One line of words from a web page or a tool (title, query, error) as literal Markdown text."""
    return re.sub(r"([\\`*_\[\]<>#|~!])", r"\\\1", " ".join(_plain(value).split()))


def _link(url, title) -> str:
    words = _inline(title or url or "")
    if isinstance(url, str) and re.match(r"https?://[^\s<>]+\Z", url):
        return f"[{words}](<{url}>)"
    return words


def _tool_line(step, lang, word, server_word) -> list[str]:
    """A step of «Интернет» or MCP the way the chat lists it under «Источники» (web.public: no text for the model)."""
    kind, error = step.get("kind"), step.get("error")
    if kind == "search":
        query = step.get("query")
        lines = ["- " + (word("Поиск: «{}»", lang, _inline(query)) if query else word("Поиск", lang))]
        for result in step.get("results") or []:
            if isinstance(result, dict):
                lines.append("  - " + _link(result.get("url"), result.get("title"))
                             + (" · " + _inline(result["published"]) if result.get("published") else ""))
    elif kind in ("page", "youtube"):
        target = _inline(step.get("title") or step.get("url") or "") if error else _link(step.get("url"), step.get("title"))
        about = [] if kind == "page" else [_inline(step[key]) for key in ("channel", "lang") if step.get(key)]
        lines = ["- " + word("Страница: {}" if kind == "page" else "Ролик: {}", lang, target)
                 + "".join(" · " + a for a in about)]
    elif kind == "mcp":
        lines = ["- " + " · ".join(["MCP"] + [_inline(step[key]) for key in ("server", "tool") if step.get(key)])]
        # файлы результата — только имена (web.public): сами файлы остаются на сервере MCP
        lines += ["  - " + _inline(f["name"]) for f in step.get("files") or [] if isinstance(f, dict) and f.get("name")]
    elif kind == "part":                                  # часть ответа (run_part) — название
        lines = ["- " + word("Часть: {}", lang, _inline(step.get("title") or ""))]
    elif kind == "knowledge":
        names = [_inline(name) for name in step.get("sources", []) if isinstance(name, str)]
        lines = ["- " + word("Знания", lang) + (" · " + ", ".join(names) if names else "")]
    else:
        lines = ["- " + word("Инструмент", lang)]
    if error:
        lines[0] += " — " + _inline(server_word(error, lang) if isinstance(error, str) else error)
    elif isinstance(step.get("note"), str):              # заметка хода (mcp_client.TRIMMED) — не ошибка
        lines[0] += " — " + _inline(server_word(step["note"], lang))
    return lines


def _sources(tools, lang, word, server_word) -> str:
    links = sum(len(step.get("results") or []) if step.get("kind") == "search" else int(bool(step.get("url")) and not step.get("error"))
                for step in tools)
    called = sum(not step.get("auto") for step in tools)
    if links:
        head = word("Источники ({})", lang, links)
    else:
        head = word("Вызовы инструментов ({})", lang, called) if called else word("Знания", lang)
    return "### " + head + "\n\n" + "\n".join(line for step in tools for line in _tool_line(step, lang, word, server_word))


def export_parts(snapshot, lang, english, server_word) -> list[tuple[str, str]]:
    """The whole conversation as ("md", Markdown) and ("plain", text shown as is) parts: without tokens, project
    metadata or private attachment URLs. Studio's own words in `lang` (exports.word), the conversation as is."""
    def word(key, lang, *args):
        return (english[key] if lang == "en" else key).format(*args)

    title = " ".join(snapshot["title"].split()) or word("Чат", lang)
    parts = [("md", "# " + html.escape(title))]
    for message in snapshot["messages"]:
        user = message["role"] == "user"
        parts.append(("md", "## " + word("Пользователь" if user else "Помощник", lang)))
        if isinstance(message.get("skill"), str) and message["skill"]:    # имя навыка — без его текста
            parts.append(("plain", word("Навык: {}", lang, message["skill"])))
        if message["text"]:
            parts.append(("plain" if user else "md", message["text"]))
        if message.get("status") == "streaming":
            parts.append(("md", "*" + word("(ответ не дописан)", lang) + "*"))
        if message.get("error"):
            parts.append(("plain", word("Ошибка: {}", lang, server_word(message["error"], lang))))
        tools = [step for step in message.get("tools") or [] if isinstance(step, dict)]
        if tools:
            parts.append(("md", _sources(tools, lang, word, server_word)))
        for step in message.get("steps", []):
            tool = step.get("tool")
            tool = server_word(tool, lang) if isinstance(tool, str) else tool      # как страница: message(s.tool)
            parts.append(("md", "### " + html.escape(_plain(step.get("name") or tool or word("Команда", lang)))))
            if "input" in step:                           # у шага Open WebUI входа нет — без пустого блока
                parts.append(("md", _fenced(step["input"])))
            parts.append(("md", _fenced(step.get("text", ""))))
        if message.get("reasoning"):
            parts.extend([("md", "### " + word("Рассуждение", lang)), ("md", _fenced(message["reasoning"]))])
        for item in message.get("attachments", []) + message.get("images", []):
            parts.append(("md", word("Вложение: {}", lang, html.escape(_plain(item.get("name", word("Файл", lang)))))))
        for name in message.get("files", []):              # Open WebUI: имена файлов, сами файлы — там
            parts.append(("md", word("Вложение: {}", lang, html.escape(_plain(name)))))
    return parts


def chat_markdown(parts):
    return "\n\n".join(text if kind == "md" else _literal(text) for kind, text in parts) + "\n"


_UNSAFE = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')


def archive_name(name, fallback: str) -> str:
    """A file name for the archive: the last part of a path, without characters a file system refuses."""
    plain = name.replace("\\", "/").rsplit("/", 1)[-1] if isinstance(name, str) else ""
    return _UNSAFE.sub("_", plain).strip(" .")[:120] or fallback


def _unique(plain: str, used: set) -> str:
    stem, dot, ext = plain.rpartition(".")
    if not stem:
        stem, dot, ext = plain, "", ""
    candidate, n = plain, 1
    while candidate.lower() in used:
        n += 1
        candidate = f"{stem} ({n}){dot}{ext}"
    used.add(candidate.lower())
    return candidate


class ArchiveNames:
    def __init__(self):
        self.used = set()

    def chat(self, name):
        return _unique(name, self.used)


def _safe_name(name: str) -> str:
    """Имя внутри архива: без `/`, `\\` и управляющих, без ведущих точек (одним «_»), пустое — file."""
    plain = "".join("_" if ch in "/\\" or ch < " " or ch == "\x7f" else ch for ch in name)
    if plain.startswith("."):
        plain = "_" + plain.lstrip(".")
    return plain or "file"


def media_names(rows) -> list[str]:
    """download_name строк; совпавшие (без учёта регистра — Windows) — `-2`, `-3` перед расширением."""
    taken, names = set(), []
    for row in rows:
        name = _safe_name(row["download_name"])
        stem, dot, ext = name.rpartition(".")
        if not dot or not stem:
            stem, dot, ext = name, "", ""
        candidate, n = name, 1
        while candidate.lower() in taken:
            n += 1
            candidate = f"{stem}-{n}{dot}{ext}"
        taken.add(candidate.lower())
        names.append(candidate)
    return names


def _zip_entry(name: bytes, flags: int, dos: tuple[int, int], crc: int, size: int, offset: int, threshold) -> tuple[bytes, bytes]:
    """Локальный заголовок записи ZIP_STORED и её строка центрального каталога. CRC и размер — в
    самом заголовке: запись без сжатия с дескриптором данных (бит 3) не открывают Archive Utility
    macOS и потоковые читатели. Большие размер и смещение — в поле ZIP64 (тип 1)."""
    big, far = size >= threshold, offset >= threshold
    need = 45 if big or far else 20
    field = 0xFFFFFFFF if big else size
    local_extra = struct.pack("<HHQQ", 1, 16, size, size) if big else b""
    local = struct.pack("<IHHHHHIIIHH", 0x04034B50, need, flags, 0, *dos, crc, field, field,
                        len(name), len(local_extra)) + name + local_extra
    data = (struct.pack("<QQ", size, size) if big else b"") + (struct.pack("<Q", offset) if far else b"")
    extra = struct.pack("<HH", 1, len(data)) + data if data else b""
    attributes = (0o40755 << 16 | 0x10) if name.endswith(b"/") else 0o100644 << 16
    central = struct.pack("<IHHHHHHIIIHHHHHII", 0x02014B50, 3 << 8 | need, need, flags, 0, *dos, crc, field, field,
                          len(name), len(extra), 0, 0, 0, attributes,
                          0xFFFFFFFF if far else offset) + name + extra
    return local, central


def _zip_end(count: int, start: int, size: int, threshold) -> bytes:
    """Конец центрального каталога; не влезает в 16/32 бита — сначала запись и указатель ZIP64."""
    end = b""
    if count >= 0xFFFF or start >= threshold or size >= threshold:
        end = (struct.pack("<IQHHIIQQQQ", 0x06064B50, 44, 3 << 8 | 45, 45, 0, 0, count, count, size, start)
               + struct.pack("<IIQI", 0x07064B50, 0, start + size, 1))
    return end + struct.pack("<IHHHHIIH", 0x06054B50, 0, 0, min(count, 0xFFFF), min(count, 0xFFFF),
                             min(size, 0xFFFFFFFF), min(start, 0xFFFFFFFF), 0)



class ZipDirectory:
    def __init__(self, threshold):
        self.offset, self.central, self.threshold = 0, [], threshold

    @property
    def count(self) -> int:
        return len(self.central)

    def entry(self, name: str, dos, crc: int, size: int) -> bytes:
        raw = name.encode()
        local, row = _zip_entry(raw, 0 if raw.isascii() else 0x800, dos, crc, size, self.offset, self.threshold)
        self.central.append(row)
        self.offset += len(local) + size
        return local

    def end(self) -> bytes:
        table = b"".join(self.central)
        return table + _zip_end(len(self.central), self.offset, len(table), self.threshold)
