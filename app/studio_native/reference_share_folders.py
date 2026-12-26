"""Выдача ссылок на доступные файлы и списка участников проекта."""


def project_link_entries(roots, children):
    result = {}

    def add(items, prefix, root=False):
        for key, name, mid in items:
            if mid:
                result[key] = (prefix + name, mid)
            else:
                add(children(key), "" if root else prefix + name + "/")

    add(roots, "", True)
    return result


def project_link_logins(logins):
    return {login.strip().casefold() for login in logins if login.strip()}


def project_link_card(key, name, expires, remaining, audience, created):
    return {"id": key, "name": name, "server": "Studio", "url": None, "expires": expires,
            "remaining": remaining, "audience": audience, "created": created}


def project_link_listing(name, expires, remaining, entries):
    return {"name": name, "expires": expires, "remaining": remaining,
            "items": [{"id": key, "name": value[0]} for key, value in entries.items()]}


def project_members(rows):
    return {"items": [{key: row[key] for key in ("id", "login", "disabled", "role", "expires")} for row in rows]}
