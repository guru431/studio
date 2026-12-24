"""Состав каталога, подсказки, имена функций и загруженные файлы MCP."""
import re

from .reference_arguments import clean_text

NAME = re.compile(r"[A-Za-z0-9_.:-]{1,128}")
ARTIFACT_ID = re.compile(r"art_[0-9a-f]{32}")
TRANSLIT = str.maketrans({
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e", "ж": "zh", "з": "z", "и": "i", "й": "y",
    "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f",
    "х": "h", "ц": "c", "ч": "ch", "ш": "sh", "щ": "sch", "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya"})
TOOL_TRANSLIT = TRANSLIT | {ord(chr(letter).upper()): roman.capitalize() for letter, roman in TRANSLIT.items()}


def _text(value, limit):
    return value.strip()[:limit] if isinstance(value, str) else ""


def catalog_prompt(item, title, description, maximum):
    """Подсказка `prompts/list` в виде для каталога или None — неверное имя."""
    if not isinstance(item, dict) or not isinstance(item.get("name"), str) or not NAME.fullmatch(item["name"]):
        return None
    arguments = item.get("arguments")
    arguments = [{"name": arg["name"], "description": _text(arg.get("description"), description),
                  "required": arg.get("required") is True}
                 for arg in (arguments if isinstance(arguments, list) else [])
                 if isinstance(arg, dict) and isinstance(arg.get("name"), str) and NAME.fullmatch(arg["name"])]
    return {"name": item["name"], "title": _text(item.get("title"), title),
            "description": _text(item.get("description"), description),
            "arguments": arguments[:maximum]}


def tool_name(server: str, tool: str, taken, part_max, maximum) -> str:
    """Имя функции инструмента для модели — одно и то же от хода к ходу: `mcp_<сервер>__<инструмент>`, не длиннее
    maximum, знаки `[A-Za-z0-9_-]`. Сервер — нижний регистр, кириллица по TRANSLIT, серии прочих знаков — `_`,
    первые part_max знаков, пусто — `server`; инструмент — транслитерация с сохранением регистра и прочие знаки `_`. Занятое в
    `taken` — с хвостом `_2`, `_3`… (основа короче на длину хвоста)."""
    part = re.sub(r"[^a-z0-9]+", "_", server.lower().translate(TRANSLIT)).strip("_")[:part_max].rstrip("_")
    suffix = re.sub(r"[^A-Za-z0-9_-]", "_", tool.translate(TOOL_TRANSLIT))
    base = f"mcp_{part or 'server'}__{suffix or 'tool'}"
    name, n = base[:maximum], 1
    while name in taken:
        n += 1
        name = base[:maximum - len(f"_{n}")] + f"_{n}"
    return name


def catalog_inventory(tools, signature):
    catalog = {}
    for tool in tools:
        if not isinstance(tool, dict) or not isinstance(tool.get("name"), str):
            raise ValueError("invalid MCP tool declaration")
        if not tool["name"] or not isinstance(tool.get("inputSchema"), dict):
            raise ValueError("invalid MCP tool name or schema")
        name = tool["name"]
        if name in catalog:
            raise ValueError("duplicate MCP tool name")
        annotations = tool.get("annotations")
        hints = annotations if isinstance(annotations, dict) else {}
        catalog[name] = {"signature": signature(tool), "open_world": hints.get("openWorldHint") is True,
                         "destructive": hints.get("destructiveHint") is True}
    return catalog


def result_files(result: dict, ticket_mime, maximum) -> list[dict]:
    """Файлы результата инструмента: `structuredContent.artifacts` или `structuredContent.result.artifacts` по
    проверкам `present` (id `art_…`, путь передачи по контракту), не больше maximum."""
    data = result.get("structuredContent")
    if not isinstance(data, dict):
        return []
    artifacts = data.get("artifacts")
    if not isinstance(artifacts, list) and isinstance(data.get("result"), dict):
        artifacts = data["result"].get("artifacts")
    if not isinstance(artifacts, list):
        return []
    out = []
    for artifact in artifacts[:128]:
        if not isinstance(artifact, dict):
            continue
        aid, mime = artifact.get("id"), artifact.get("mime_type")
        if (not isinstance(aid, str) or not ARTIFACT_ID.fullmatch(aid) or not isinstance(mime, str)
                or artifact.get("download_path") != f"/artifacts/{aid}/content"):
            continue
        out.append({"aid": aid, "mime": mime if mime in ticket_mime else "application/octet-stream",
                    "name": clean_text(artifact.get("name"), 120)})
        if len(out) >= maximum:
            break
    return out


def uploaded_artifact(reply):
    item = reply.get("structuredContent")
    aid = item.get("id") if isinstance(item, dict) else None
    if not isinstance(aid, str) or not ARTIFACT_ID.fullmatch(aid):
        return None
    path = item.get("path")
    path = path if isinstance(path, str) and len(path) <= 1024 and path.isprintable() else ""
    return {"id": aid, "path": path}
