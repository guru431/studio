"""Списки зеркал и подбор папок по каталогу моста."""
import re

from .reference_events import project_path


def copy_repositories(repositories):
    return isinstance(repositories, list) and len(repositories) <= 16 and all(
        isinstance(repo, str) and re.fullmatch("[0-9a-f]{64}", repo) for repo in repositories)


def copy_choices(name, path, items, reserved):
    output = []
    for project, item in items.items():
        folder = item.get("dir")
        if project in reserved or not isinstance(folder, str) or not 1 <= len(folder) <= 4096:
            continue
        actual = path.basename(folder)
        if actual:
            output.append({"project": project, "folder": folder,
                   "match": "name" if name and actual.casefold() == name.casefold() else None})
    return output


def copy_matches(items, raw):
    matches = {i["pid"] for i in (raw if isinstance(raw, list) else []) if isinstance(i, dict)
               and isinstance(i.get("pid"), str) and i.get("match") == "repository"}
    for item in items:
        if item["project"] in matches:
            item["match"] = "repository"


def mirror_exclusions(paths, patterns, limit):
    def checked(path):
        if not project_path(path, limit):
            raise ValueError("path")
        return path
    exclude = list(dict.fromkeys(checked(path.strip("/")) for path in paths if path.strip("/")))
    if any(path.split("/")[0].casefold() == ".git" for path in exclude):
        raise ValueError("git")
    patterns = None if patterns is None else list(dict.fromkeys(checked(pattern) for pattern in patterns))
    if patterns and any(not pattern or any(char in pattern for char in "[]:")
                        or "**" in pattern.removeprefix("**/") or not pattern.removeprefix("**/") for pattern in patterns):
        raise ValueError("pattern")
    return exclude, patterns


def mirror_peer(row, online, place, synced, job):
    return {"id": row["id"], "destination": row["agent"], "computer": row["computer"],
            "online": online, **place, "synced": synced, "job": job}


def mirror_overview(rows, places, states, online, times, jobs):
    groups = {}
    for row in rows:
        groups.setdefault(row["grp"], []).append(row)
    items = []
    for row in rows:
        ident = row["id"]
        folder_state, suggested = states[ident]
        peers = [{"id": peer["id"], "computer": peer["computer"], "online": peer["agent"] in online,
                  **places[peer["id"]], "synced": times.get(tuple(sorted((ident, peer["id"])))),
                  "job": jobs.get((ident, peer["id"]))} for peer in groups[row["grp"]] if peer["id"] != ident]
        items.append({"id": ident, "agent": row["agent"], "computer": row["computer"],
                      "online": row["agent"] in online, "project": row["project"], **places[ident],
                      "auto": bool(row["auto"]), "review": bool(row["review_after_turn"]),
                      "missing": folder_state == "missing", "folder_state": folder_state, "suggested": suggested,
                      "peers": peers})
    return {"items": items}
