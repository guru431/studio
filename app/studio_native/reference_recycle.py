"""Выдача корзины и «Хранилища» по разрешённым записям."""


def _item(entry, head):
    kind, section, item_id, title, fallback, compact = entry
    if compact:
        title = " ".join((title or "").split())
        if len(title) > head:
            title = title[:head].rstrip() + "…"
    return {"kind": kind, "section": section, "id": item_id, "title": title or fallback}, not title and bool(fallback)


def recycle_items(rows, head):
    groups = {}
    for entry, group, deleted, size in rows:
        key = (entry[0], group, deleted)
        if key in groups:
            groups[key]["bytes"] += size
            continue
        item, default = _item(entry, head)
        item.update(deleted=deleted, bytes=size)
        if default:
            item["title_default"] = True
        groups[key] = item
    return sorted(groups.values(), key=lambda item: item["deleted"], reverse=True)


def recycle_storage(rows, counts, failures, head, limit):
    heaviest = []
    for entry, size in sorted(rows, key=lambda row: row[1], reverse=True)[:limit]:
        item, _ = _item(entry, head)
        item["bytes"] = size
        heaviest.append(item)
    trash = {}
    for section, count, size in counts:
        if count:
            got = trash.setdefault(section, {"count": 0, "bytes": 0})
            got["count"] += count
            got["bytes"] += size
    failed = {section: count for section, count in failures if count}
    return {"heaviest": heaviest, "trash": trash, "failed": failed}
