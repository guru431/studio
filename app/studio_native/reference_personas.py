"""Эталон библиотек навыков и ролей учётки."""


def skill_rows(rows, defaults, text):
    out = []
    for row in rows:
        item = {"id": row["id"], "name": row["name"], "description": row["description"], "scope": row["scope"],
                "quick": bool(row["quick"]), "parts": bool(row["parts"])}
        if defaults:
            item.update(lang=row["lang"], builtin=row["builtin"], position=row["position"])
        else:
            item["origin"] = row["origin"]
        if defaults or text:
            item["text"] = row["text"]
        out.append(item)
    return out


def role_rows(rows, defaults):
    out = []
    for row in rows:
        item = {key: row[key] for key in ("id", "name", "text", "position", "created", "updated")}
        if defaults:
            item.update(lang=row["lang"], builtin=row["builtin"])
        else:
            item["origin"] = row["origin"]
        out.append(item)
    return out


def role_copies(rows, skip, room):
    return [r for r in rows if r["id"] not in skip][:max(0, room)]


def skill_defaults(rows, skip, quick, names, only):
    out = []
    for row in rows:
        key = row["builtin"] or f"default-{row['id']}"
        if key in skip or (not quick and row["quick"]):
            continue
        if only is not None and (key not in only or not row["quick"] or row["scope"] == "chat" or row["name"] in names):
            continue
        out.append((key, row["name"], row["description"], row["text"], row["scope"], row["quick"], row["parts"]))
    return out


def skill_extension(rows, version, legacy, original, titles, batches):
    first, second, fourth = batches
    v2 = first + second
    buttons = tuple(r for r in rows if r.quick and r.scope != "chat")
    if len(buttons) == len(v2) or set(v2).issubset(b.key for b in buttons):
        keys = fourth
    elif version in ("1", "2") and len(buttons) == len(first):
        if version == "2" and not legacy and buttons in original:
            return None
        keys = second + fourth
        if any(b.key in keys for b in buttons):
            return None
    else:
        return None
    names = {r.name for r in rows}
    return max(titles, key=lambda lang: len(names & titles[lang])), list(keys)


def skill_legacy(actions, defaults, batches):
    first, second, fourth = batches
    rows = []
    for action in actions:
        origin = next((key for key, known in zip(first + second + fourth, defaults)
                       if known["text"] == action["text"]), None)
        rows.append((origin, action["title"], "", action["text"], "agents", 1, 0))
    keys = {r[0] for r in rows}
    if set(first) <= keys or len(rows) == len(first):
        return rows, list(second + fourth)
    if len(rows) == len(first) + len(second):
        return rows, list(fourth)
    return rows, []
