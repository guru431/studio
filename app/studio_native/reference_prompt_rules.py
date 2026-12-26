"""Версии шаблонов оператора, оглавление справки и локальные импорты PWA."""
import re

from .reference_assets import static_imports


def prompt_version(version):
    if version is not None and not re.fullmatch("[0-9]{8}", version):
        raise ValueError("invalid version")
    return version or "current"


def prompt_history(names):
    history = [prompt_version(name.partition(".")[2].partition(".")[0]) for name in names]
    n = 1 + (int(history[-1]) if history else 0)
    return history, f"{n:08}"


def prompt_fields(fields, required):
    return " ".join(field + ("*" if field in required else "") for field in fields)


def guide_name(item, limit):
    for key in ("title", "name"):
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            return "".join(c for c in value if c.isprintable()).strip()[:limit]
    return item["uri"][:limit]


def guide_index(titles, servers):
    return {"studio": {"sections": [{"id": f"s{n}", "title": title} for n, title in enumerate(titles, 1)]},
            "servers": [server for server in servers if server is not None]}


def static_targets(source):
    children = []
    for target in static_imports(source):
        if target.startswith('.'):
            children.append((False, target))
        elif target.startswith('/static/'):
            children.append((True, target.removeprefix('/static/')))
    return children
