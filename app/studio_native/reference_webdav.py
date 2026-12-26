"""Пути, разбор WebDAV и выдача непосредственных потомков."""
import re
from urllib.parse import quote, unquote, urlsplit

DAV = {"d": "DAV:"}
BAD_NAME = re.compile(r'[\x00-\x1f\x7f\\\ud800-\udfff]')


def valid_name(name):
    return (name and name not in (".", "..") and "/" not in name and not BAD_NAME.search(name)
            and len(name.encode("utf-8")) <= 255)


def disk_parts(path, empty, max_bytes):
    if not path and empty:
        return ()
    parts = tuple(path.split("/"))
    if not all(map(valid_name, parts)) or len(path.encode("utf-8")) > max_bytes:
        return None
    return parts


def disk_child(parent, name, max_bytes):
    if not valid_name(name):
        return None
    return disk_parts("/".join((*parent, name)), False, max_bytes)


def disk_url(parts, folder):
    return "/" + "/".join(quote(part, safe="") for part in parts) + ("/" if folder and parts else "")


def dav_resources(tree):
    """Use the names in DAV responses, never a returned URL as a request address."""
    result = []
    for item in tree.findall("d:response", DAV):
        href = item.findtext("d:href", "", DAV).strip()
        try:
            path = urlsplit(href).path
            if not path.startswith("/"):
                continue
            parts = tuple(unquote(part, errors="strict") for part in path[1:].removesuffix("/").split("/")) if path != "/" else ()
        except ValueError:
            continue
        if not all(map(valid_name, parts)):
            continue
        props = {}
        for item_status in item.findall("d:propstat", DAV):
            status = item_status.findtext("d:status", "", DAV).split()[1:2]
            if status and re.fullmatch(r"[1-5][0-9]{2}", status[0]):
                props.update((value.tag, (int(status[0]), value)) for value in item_status.findall("d:prop/*", DAV))
        result.append((parts, props))
    return result


def dav_kind(props):
    status, value = props.get("{DAV:}resourcetype", (0, None))
    if status != 200:
        return None
    return "folder" if value.find("d:collection", DAV) is not None else "file"


def dav_text(props, name):
    status, value = props.get(name, (0, None))
    return (value.text or "").strip() if status == 200 else ""


def dav_listing(resources, parent):
    items = []
    for parts, props in resources.items():
        kind = dav_kind(props)
        if kind is None or len(parts) != len(parent) + 1 or parts[:-1] != parent:
            continue
        length = dav_text(props, "{DAV:}getcontentlength")
        items.append({"name": parts[-1], "kind": kind, "modified": dav_text(props, "{DAV:}getlastmodified"),
                      "size": int(length) if kind == "file" and re.fullmatch(r"[0-9]{1,16}", length) else None})
    items.sort(key=lambda item: (item["kind"] != "folder", item["name"].casefold()))
    return {"folders": [item["name"] for item in items if item["kind"] == "folder"], "items": items}
