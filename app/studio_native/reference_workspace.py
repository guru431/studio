"""Каталог компьютера, активность проекта и состояние обновления."""
import math
import re

from .reference_events import PID, UUID


def event_time(value):
    ok = isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
    return value if ok else None


def _code_size(data, key):
    size = data.get(key)
    return size if data.get("code_size_version") == 3 and type(size) is int and size >= 0 else None


def agent_projects(items, owner, android, mirrors, shared, grants, path_max):
    return {"items": [{"pid": i["pid"], "name": i["name"], "shared": i["pid"] in shared,
                       **({"member_count": shared[i["pid"]]} if owner and i["pid"] in shared else {}),
                       **({"mirror_count": copies} if (copies := mirrors.get(i["pid"])) else {}),
                       **({"readonly": grants[i["pid"]]["role"] == "viewer", "expires": grants[i["pid"]]["expires"]}
                          if i["pid"] in grants else {}),
                       **({"virtual": i.get("virtual") is True, "available": i.get("available") is not False,
                           "upload": i.get("upload") is True} if android else {}),
                       **({"edit": True} if android and i.get("edit") is True and i.get("upload") is True
                          and i.get("virtual") is not True else {}),
                       **({"dir": folder} if owner and not android and isinstance(folder := i.get("dir"), str)
                          and 0 < len(folder) <= path_max and not re.search(r"[\x00-\x1f\x7f]", folder) else {}),
                       **({"last_code_bytes": size} if (size := _code_size(i, "last_code_bytes")) is not None else {})}
                      for i in (items if isinstance(items, list) else [])
                      if isinstance(i, dict) and isinstance(i.get("pid"), str) and PID.fullmatch(i["pid"])
                      and isinstance(i.get("name"), str)]}


def _remote_status(value) -> dict | None:
    if not isinstance(value, dict):
        return None
    counts = {key: count if type(count := value.get(key)) is int and count >= 0 else None
              for key in ("behind", "ahead")}
    state = value.get("state")
    valid = {"current": counts == {"behind": 0, "ahead": 0},
             "behind": counts["behind"] is not None and counts["behind"] > 0 and counts["ahead"] == 0,
             "ahead": counts["ahead"] is not None and counts["ahead"] > 0 and counts["behind"] == 0,
             "diverged": all(count is not None and count > 0 for count in counts.values())}
    if not isinstance(state, str) or not valid.get(state, state in ("missing", "unknown")):
        state = "unknown"
    return {"state": state, **(counts if state not in ("missing", "unknown")
                              else {"behind": None, "ahead": None})}


def project_status(data, code_size):
    result = {key: value if type(value := data.get(key)) is int and value >= 0 else None
              for key in ("findings", "ideas", "changed", "unpushed")}
    if code_size:
        result["code_bytes"] = _code_size(data, "code_bytes")
    if "github" in data:
        result["github"] = _remote_status(data["github"])
    if 'github_checked_at' in data:
        result['github_checked_at'] = event_time(data['github_checked_at'])
    if "remotes" in data:
        result["remotes"] = []
        seen = set()
        remotes = data["remotes"]
        for item in remotes[:64] if isinstance(remotes, list) else []:
            if not isinstance(item, dict):
                continue
            name = item.get("name")
            if not isinstance(name, str) or not 1 <= len(name) <= 128 or name in seen:
                continue
            if any(ord(char) < 32 or ord(char) == 127 for char in name):
                continue
            seen.add(name)
            result["remotes"].append({"name": name, **_remote_status(item)})
    return {**result, **({"github_pending": True} if data.get("github_pending") is True else {}),
            "modified": event_time(data.get("modified")), "checked_at": event_time(data.get("checked_at")),
            "git": data.get("git") if data.get("git") in ("ok", "not_git", "error") else "error"}


def project_last(listing):
    rows = listing.get("items")
    if isinstance(rows, list):
        stamps = (event_time(row.get("modified")) for row in rows if isinstance(row, dict)
                  and isinstance(row.get("chat"), str) and UUID.fullmatch(row["chat"]))
        latest = max((stamp for stamp in stamps if stamp is not None), default=None)
        if latest is not None or listing.get("complete") is not False:
            return {"last_message": latest}
    return {}


def update_status(data: dict) -> dict:
    """Стадия обновления; `holds` (мост ≥ 0.20.0, только в `waiting`) — что держит ожидание: числа и признак;
    `message` (мост ≥ 0.42.0, только в `failed`) — слова моста об итоге прошлого перехода (откат, неподтверждённый
    запуск, прежний мост не вышел)."""
    result = {"state": data.get("state") if data.get("state") in
              ("idle", "preparing", "waiting", "restarting", "failed") else "failed",
              "version": data.get("version") if isinstance(data.get("version"), str) else None}
    message = data.get("message")
    if result["state"] == "failed" and isinstance(message, str) and 0 < len(message) <= 300:
        result["message"] = message
    holds = data.get("holds")
    if result["state"] == "waiting" and isinstance(holds, dict):
        counts = {key: holds.get(key) for key in ("tasks", "asking", "requests")}
        if all(type(v) is int and 0 <= v <= 10_000 for v in counts.values()) and type(holds.get("desktop")) is bool:
            result["holds"] = {**counts, "desktop": holds["desktop"]}
    return result
