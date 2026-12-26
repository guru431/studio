"""Подготовка веб-инструментов, текста страниц и команды получения дорожки."""
import re

from .reference_chat import subtitle_track
from .reference_sources import web_page_text, web_table


def web_specs(kinds, specs, page_max):
    out = []
    for kind in kinds:
        name, about, param, param_about = specs[kind]
        props = {param: {"type": "string", "description": param_about}}
        if kind == "search" and "page" in kinds:
            props["read_top"] = {"type": "integer", "minimum": 1, "maximum": 5,
                                 "description": "Сразу прочитать первые N источников и отметить недоступные."}
        if kind == "page":
            props["max_chars"] = {"type": "integer", "minimum": 1, "maximum": page_max}
        out.append({"type": "function", "function": {
            "name": name, "description": about,
            "parameters": {"type": "object", "properties": props, "required": [param]}}})
    return out


def web_request(name, kind, param, args, limit):
    value = args.get(param) if args is not None else None
    if not isinstance(value, str) or not value.strip():
        return {"kind": "unknown", "error": f"модель вызвала {name} с неверными аргументами"}
    value = value.strip()
    request = {"kind": kind, param: value[:limit]}
    if len(value) > limit:
        request["error"] = "запрос слишком длинный" if kind == "search" else "адрес слишком длинный"
    return request


def read_limit(args, search, page, maximum):
    if search:
        count = args.get("read_top", 0)
        if type(count) is int and 0 <= count <= 5 and (not count or page):
            return count
    else:
        size = args.get("max_chars", maximum)
        if type(size) is int and 1 <= size <= maximum:
            return size
    return None


def ddgs_results(rows):
    return {"provider": "ddgs", "results": [
        {"url": row.get("href"), "title": row.get("title"), "snippet": row.get("body")}
        for row in rows if isinstance(row, dict)]}


def research_text(text, pages, limit):
    return text + "\n\n" + "\n\n".join(f"[{n}] " + (page[:limit] if page is not None else "Только описание из поиска.")
                                        for n, page in enumerate(pages, 1))


def subtitle_request(info, language, fallback, timed, base, path, canon):
    track = subtitle_track(info, language)
    if not track and fallback:
        track = subtitle_track(info)
    if track is None:
        if fallback and timed:
            return None
        if language:
            raise ValueError("Нет дорожки на выбранном языке")
        raise ValueError("у ролика нет субтитров")
    key, auto = track
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,40}", key):
        raise ValueError("субтитры не получены")
    return key, auto, [*base, "--skip-download", "--write-auto-subs" if auto else "--write-subs",
                       "--sub-langs", key, "--sub-format", "vtt", "-o", f"{path}.%(ext)s", canon]


def html_source(tree, ignored):
    title = " ".join(tree.xpath("string(//title)").split())[:300]
    for node in tree.iter(*ignored):
        node.drop_tree()
    body = next(iter(tree.xpath("//main | //article | //*[@role='main']")), None)
    if body is None:
        body = next(iter(tree.xpath("//body")), tree)
    for table in reversed(body.xpath(".//table")):
        rows = [[cell.text_content() for cell in row.xpath("./th|./td")]
                for row in table.xpath("./tr|./thead/tr|./tbody/tr|./tfoot/tr")]
        if markdown := web_table(rows):
            table.clear(keep_tail=True)
            table.text = markdown
    for node in body.iter("p", "div", "li", "tr", "h1", "h2", "h3", "br"):
        node.tail = "\n" + (node.tail or "")
    return title, web_page_text(body.text_content())
