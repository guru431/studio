"""Каталоги копий, объединение групп и сверка адресов."""
from .reference_events import PID


def copy_computers(rows, without):
    """Имена компьютеров копий без компьютера `without`, по порядку копий, без повторов."""
    return list(dict.fromkeys(row["computer"] for row in rows if row["agent"] != without))


def copy_groups(copies):
    folders = {(row["agent"], row["root"], row["name_key"]): row["grp"] for row in copies if row["root"] is not None}
    projects = {(row["agent"], row["project"]): row["grp"] for row in copies if row["project"] is not None}
    names = {}
    for row in copies:
        names.setdefault(row["grp"], []).append(row)
    return folders, projects, names


def copy_identity(data):
    """`root`, `name`, `folder` копии из `mirror_identity`; проект не прямо в папке проектов — None."""
    root, name, folder = (data.get(key) for key in ("root", "name", "folder"))
    if not isinstance(name, str) or not 1 <= len(name) <= 120:
        raise ValueError("project")
    if root is None:
        return None
    if (not isinstance(root, str) or not PID.fullmatch(root)
            or not isinstance(folder, str) or not 1 <= len(folder) <= 4096):
        raise ValueError("project")
    return {"root": root, "name": name, "folder": folder}


def copy_candidates(data, aid, groups, shared, own, name_key):
    """Найденные папки компьютера `aid`. `folders` — `(компьютер, root, name_key) → группа`, `projects` —
    `(компьютер, pid) → группа`, `names` — группа → её копии с именами компьютеров; `own` — группа текущей копии."""
    folders, projects, names = groups
    raw = data.get("items")
    if not isinstance(raw, list):
        return []
    items = []
    for item in raw[:100]:
        if not isinstance(item, dict):
            continue
        project, root, name, folder, match = (item.get(key) for key in ("pid", "root", "name", "folder", "match"))
        if (not all(isinstance(value, str) and PID.fullmatch(value) for value in (project, root))
                or not isinstance(name, str) or not 1 <= len(name) <= 120
                or not isinstance(folder, str) or not 1 <= len(folder) <= 4096
                or match not in ("repository", "name")):
            continue
        grp = folders.get((aid, root, name_key(name))) or projects.get((aid, project))
        if grp is not None and grp == own or (aid, project) in shared:
            continue
        # Копия другой группы — с её компьютерами: привязка присоединит к ней (или сольёт группы).
        items.append({"root": root, "name": name, "folder": folder, "match": match,
                      **({"grouped": copy_computers(names[grp], aid)} if grp is not None else {})})
    return items


def copy_catalog(data):
    items = data.get("items")
    if not isinstance(items, list) or any(not isinstance(i, dict) or not isinstance(i.get("pid"), str)
                                          or not PID.fullmatch(i["pid"]) for i in items):
        raise ValueError("project")
    return {i["pid"]: i for i in items}, data.get("complete", True) is True


def copy_state(project, place, inventory, path):
    """Статус адреса, а не только pid: старый pid может указывать на папку в другом корне."""
    if isinstance(inventory, str):
        return inventory
    items, complete = inventory
    if place.get("reenter"):
        return "unknown"
    name, folder = place["name"], place["folder"]
    current = items.get(project)
    if name and folder:
        expected = path.normcase(path.normpath(path.join(folder, name)))
        actual = current.get("dir") if current is not None else None
        if current is not None and (not isinstance(actual, str) or path.normcase(path.normpath(actual)) == expected):
            return "present"
        if any(isinstance(actual := item.get("dir"), str) and path.normcase(path.normpath(actual)) == expected
               for item in items.values()):
            return "present"
    elif current is not None:
        return "present"
    elif project is None:
        return "unknown"
    return "missing" if complete else "partial"
