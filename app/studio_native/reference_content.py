"""Тексты документов, руководства и показ шагов чата."""
import codecs
from pathlib import PurePosixPath
import re


def document_name(filename, NAME_MAX) -> str:
    """Имя без каталогов и управляющих знаков, в NFC (`nfc`), не длиннее NAME_MAX."""
    name = PurePosixPath(filename.replace("\\", "/")).name
    name = re.sub(r"[\x00-\x1f\x7f]", "", name).strip()
    return name[:NAME_MAX] or "file"


#: расширение имени файла — латиница и цифры, хоть одна буква: «.m4a», «.pdf», но не «.03» даты
_EXT = re.compile(r"\.(?=[0-9a-z]*[a-z])[0-9a-z]{1,8}", re.I)


def rename_document(raw: str, old: str, limit: int) -> str:
    """Новое имя записи раздела (расшифровка, скан) по вводу человека: одной строкой (управляющие знаки и
    разделители строк — пробелом, пробелы схлопнуты), в NFC (`nfc`: имя идёт в поиск). Расширение прежнего имени
    сохраняется — по нему выгрузки и вложение чата берут основу имени. Пусто или длиннее limit — ValueError."""
    name = " ".join(re.sub(r"[\x00-\x1f\x7f-\x9f  ]", " ", raw).split())
    ext = "." + old.rsplit(".", 1)[1] if "." in old else ""
    ext = ext if _EXT.fullmatch(ext) else ""
    if ext and name.lower().endswith(ext.lower()):
        name = name[:-len(ext)].rstrip()
    if not name or len(name) + len(ext) > limit:
        raise ValueError(f"имя — от 1 до {limit - len(ext)} знаков")
    return name + ext


def _utf16(data, UTF16_ZEROS) -> "str | None":
    """UTF-16 «Юникода» Блокнота: со знаком порядка байтов — по нему; без знака — если старших байтов пар
    латиницы и кириллицы (00 и 04) в чётных или нечётных позициях больше доли UTF16_ZEROS (в UTF-8 и cp1251 их
    нет). Не похоже — None; похоже, но не декодируется или с нулями внутри — отказ UNREADABLE_TEXT."""
    if data[:2] in (codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE):
        codec = "utf-16"
    else:
        pairs = len(data) // 2 or 1
        high, low = (sum(data[start::2].count(b) for b in (0, 4)) / pairs for start in (1, 0))
        if max(high, low) < UTF16_ZEROS:
            return None
        codec = "utf-16-le" if high >= low else "utf-16-be"
    try:
        text = data.decode(codec)
    except UnicodeDecodeError:
        raise ValueError("utf16") from None
    if "\x00" in text:
        raise ValueError("utf16")
    return text


def plain_text(data, threshold) -> str:
    """UTF-16 (`_utf16`), иначе UTF-8 (BOM снимается), иначе cp1251."""
    text = _utf16(data, threshold)
    if text is not None:
        return text
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1251", errors="replace")


TOPIC = re.compile(r"^## ([a-z][a-z-]*) (.+)$")
#: ссылка или картинка Markdown, чей адрес — не http(s) и не почта: относительный путь репозитория или якорь.
#: Подпись без `[`, адрес без скобок и пробелов — разбор линейный: длинная строка из `[` руководства MCP не держит
#: цикл событий (ресурс до 1 МиБ)
LOCAL_LINK = re.compile(r"!?\[([^\[\]\n]*)\]\((?!https?://|mailto:)[^()\s]*\)")
FENCE = re.compile(r"^\s*(```|~~~)")


def plain_links(text: str) -> str:
    return LOCAL_LINK.sub(r"\1", text)


def guide_text(text, skip_intro) -> str:
    """Руководство без вступления до первого заголовка `## `, локальные ссылки — простым текстом."""
    if not skip_intro:
        return plain_links(text)
    first = re.search(r"^## ", text, re.M)
    return plain_links(text[first.start():] if first else "")


def guide_headings(text: str) -> list[str]:
    """Заголовки `## ` по порядку, кроме строк внутри блоков кода."""
    found, fenced = [], False
    for line in text.splitlines():
        if FENCE.match(line):
            fenced = not fenced
        elif not fenced and line.startswith("## "):
            found.append(line[3:].strip())
    return found


def guide_topics(text):
    topics, lines = [], []
    group = ""
    for line in text.splitlines():
        heading = TOPIC.fullmatch(line)
        if line.startswith("# ") or heading:
            if lines and topics:
                topics[-1]["markdown"] = plain_links("\n".join(lines).strip())
            lines = []
        if line.startswith("# "):
            group = line[2:]
        elif heading:
            topic_id, title = heading.groups()
            topics.append({"id": topic_id, "title": title, "group": group, "markdown": ""})
        else:
            lines.append(line)
    if topics:
        topics[-1]["markdown"] = plain_links("\n".join(lines).strip())
    return topics


def todo_items(args, TODO_MAX, TODO_TEXT_MAX, TODO_STATUSES):
    items = args.get("items") if args is not None else None
    if not isinstance(items, list) or len(items) > TODO_MAX:
        return None
    out = []
    for item in items:
        text = item.get("text") if isinstance(item, dict) else None
        if (not isinstance(text, str) or not text.strip() or len(text) > TODO_TEXT_MAX
                or item.get("status") not in TODO_STATUSES):
            return None
        out.append({"text": text.strip(), "status": item["status"]})
    return out


def question_card(args, QUESTION_MAX, OPTIONS_MAX, OPTION_MAX):
    args = args or {}
    question, options, allow = args.get("question"), args.get("options", []), args.get("allow_text", True)
    if (not isinstance(question, str) or not question.strip() or len(question) > QUESTION_MAX
            or not isinstance(options, list) or len(options) > OPTIONS_MAX
            or any(not isinstance(o, str) or not o.strip() or len(o) > OPTION_MAX for o in options)
            or not isinstance(allow, bool)):
        return None
    options = [o.strip() for o in options]
    return {"server": None, "tool": "ask_user", "arguments": [], "question": question.strip(), "options": options,
            "allow_text": allow or not options}


def web_asked(args, param, limit):
    value = (args or {}).get(param)
    if not isinstance(value, str) or not value.strip():
        return {}
    return {param: value.strip()[:limit]}


def web_label(args, key, youtube, limit):
    value = args.get(key)
    if not isinstance(value, str) or not value.strip():
        return ""
    value = " ".join(value.split())
    return (f"субтитры {value}" if youtube else value)[:limit]


def tool_history(steps, text):
    return "".join(f'<web kind="{s["kind"]}">\n{text(s)}\n</web>\n\n' for s in steps)


def public_step(step: dict) -> dict:
    """Шаг для страницы — без текста для модели; файлы результата MCP (`mcp_files.result_files`) — только имя и
    тип, без сервера, отпечатка его ключа и id файла на сервере (их читает маршрут скачивания)."""
    out = {k: v for k, v in step.items() if k not in ("text", "sid", "stamp", "files")}
    if step.get("kind") == "part" and "part" not in step and isinstance(step.get("text"), str):
        out["text"] = step["text"]               # итог части (chat_parts) — раскрываемый текст под ответом
    if isinstance(step.get("files"), list):
        out["files"] = [{"name": f.get("name", ""), "mime": f.get("mime", "")}
                        | ({"has_path": True} if "path" in f else {})
                        | ({"project_media_id": f["project_media_id"]} if f.get("project_media_id") else {})
                        | ({"preview_kind": f["preview_kind"]} if f.get("preview_kind") else {})
                        for f in step["files"] if isinstance(f, dict)]
    return out
