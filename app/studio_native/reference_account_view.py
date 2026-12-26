"""Профиль и настройки владельца после проверки прав и удаления секретов."""
import json


def account_profile(row, accents, managed_https):
    views = json.loads(row["views"])
    accent = views.pop("accent", None)
    order = views.pop("model_source_order", [])
    return {**{k: row[k] for k in ("id", "login", "name", "email", "theme", "timezone", "screen_lock_timeout",
                                   "computer_pin_timeout", "password_reset")},
            **{k: bool(row[k]) for k in ("is_admin", "email_codes", "login_notice", "screen_lock", "exa_key", "pin",
                                         "ldap", "memory_on")},
            "managed_https": bool(row["is_admin"] and managed_https),
            "accent": accent if accent in accents else accents[0], "views": views, "model_source_order": order,
            "code_defaults": json.loads(row["code_defaults"]), "screen_lock_sections": json.loads(row["screen_lock_sections"])}


def profile_views(stored, changes, order):
    views = {**json.loads(stored), **changes}
    if order is not None:
        views["model_source_order"] = list(dict.fromkeys(order))
    return views


def profile_defaults(stored, choices, engines):
    result = json.loads(stored)
    for engine, choice in choices.items():
        result[engine] = {**result.get(engine, {}), **choice}
    priorities = [result.get(engine, {}).get("priority") for engine in engines]
    ranked = [value for value in priorities if value is not None]
    if ranked and (None in priorities[:3] or set(ranked) != set(range(1, len(ranked) + 1))):
        return None
    return result


def account_sessions(rows):
    items = [{**{k: r[k] for k in ("id", "current", "created", "active", "browser", "os", "model", "label", "ip")},
              "device": r["device"] or ("phone" if r["mobile"] else None),
              "push": bool(r["push"]), "ntfy": bool(r["ntfy"])} for r in rows]
    items.sort(key=lambda i: (not i["current"], -(i["active"] or 0)))
    return items


def account_project_names(items):
    return {i["pid"]: i["name"] for i in items
            if isinstance(i, dict) and isinstance(i.get("pid"), str) and isinstance(i.get("name"), str)}


def account_computers(members, shares):
    return sorted({r["agent_id"] for r in members} | {r["agent_id"] for r in shares if r["agent_id"] is not None})


def account_access(members, chat_members, shares, names):
    def place(r):
        known = names.get(r["agent_id"])
        return {"name": None if known is None else known.get(r["project"]),
                "missing": None if known is None else r["project"] not in known}

    return {"members": [{"computer_id": r["agent_id"], "computer": r["computer"], "project": r["project"],
                         **place(r), "user_id": r["user_id"], "login": r["login"], "disabled": bool(r["disabled"]),
                         "created": r["created"], "role": r["role"], "expires": r["expires"]} for r in members],
            "chat_members": [dict(r, disabled=bool(r["disabled"])) for r in chat_members],
            "shares": [{"id": r["id"], "kind": r["section"] or ("code" if r["agent_id"] else "chat"),
                        "title": r["title"], "item_id": r["item_id"], "item_kind": r["item_kind"],
                        "chat_id": r["chat_id"], "computer_id": r["agent_id"], "session_id": r["session_id"],
                        "trashed": bool(r["trashed"]), "protected": bool(r["protected"]),
                        "computer": r["computer"], "project": r["project"], **(place(r) if r["agent_id"] else {}),
                        "created": r["created"], "expires": r["expires"], "views": r["views"], "viewed": r["viewed"],
                        "fails": r["fails"]} for r in shares]}


def account_events(rows, current, page):
    items = [dict(r) | {"current": r["session"] == current} for r in rows]
    return {"items": items, "next": items[-1]["id"] if len(items) == page else None}
