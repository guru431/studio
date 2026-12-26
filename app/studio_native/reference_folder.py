"""Содержимое каталога, поиск и план скачивания выбранных файлов."""
from .reference_events import project_path
from .reference_export import media_names


def path_suggestions(data, maximum):
    if not isinstance(data.get("items"), list):
        raise ValueError("bridge")
    return {"items": [path for path in data["items"][:50]
                      if isinstance(path, str) and len(path) <= maximum],
            "complete": data.get("complete") is True, "more": data.get("more") is True}


def path_search(data, path, maximum):
    items = []
    for row in data.get("items", [])[:100] if isinstance(data.get("items"), list) else ():
        if (not isinstance(row, dict) or not isinstance(row.get("path"), str) or not row["path"]
                or type(row.get("line")) is not int
                or row["line"] < 1 or not isinstance(row.get("text"), str)
                or path and not row["path"].startswith(path + "/")):
            continue
        if not project_path(row["path"], maximum):
            continue
        items.append({"path": row["path"], "line": row["line"], "text": row["text"][:400]})
    return {"items": items, "complete": data.get("complete") is True, "more": data.get("more") is True}


def bridge_strings(data, names):
    if not all(isinstance(data.get(n), str) for n in names):
        raise ValueError("bridge")
    return {n: data[n] for n in names}


def git_comparison(data, maximum):
    texts = bridge_strings(data, ("before", "after"))
    if type(data.get("exists")) is not bool or any(
            len(value.encode("utf-8", "surrogatepass")) > maximum for value in texts.values()):
        raise ValueError("bridge")
    return {**texts, "exists": data["exists"]}


def _names(names):
    return media_names([{"download_name": name.replace(":", "_").rstrip(" .")} for name in names])


class FolderArchive:
    def __init__(self, paths, directories, maximum, limit):
        self.maximum, self.limit = maximum, limit
        paths, directories = list(dict.fromkeys(paths)), set(directories)
        if (not all(project_path(path, maximum) and path for path in paths)
                or not directories.issubset(paths) or len({path.rpartition("/")[0] for path in paths}) != 1):
            raise ValueError("path")
        names = _names([path.rsplit("/", 1)[-1] for path in paths])
        self.pending = list(reversed([(path, name, path in directories) for path, name in zip(paths, names, strict=True)]))
        self.count = len(paths)

    def pop(self):
        return self.pending.pop() if self.pending else None

    def expand(self, path, name, listing):
        children = listing.get("items")
        if not isinstance(children, list):
            raise ValueError("bridge")
        if listing.get("truncated") or self.count + len(children) > self.limit:
            raise OverflowError("entries")
        if any(not isinstance(child, dict) or not isinstance(child.get("name"), str)
               or not child["name"] or "/" in child["name"] or type(child.get("dir")) is not bool
               for child in children):
            raise ValueError("bridge")
        files = [f"{path}/{child['name']}" for child in children]
        if not all(project_path(file, self.maximum) for file in files):
            raise ValueError("path")
        names = _names([child["name"] for child in children])
        self.pending.extend(reversed([(file, f"{name}/{short}", child["dir"])
                                      for file, short, child in zip(files, names, children, strict=True)]))
        self.count += len(children)
