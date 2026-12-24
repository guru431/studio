"""Проверка полученного манифеста и просмотр исключений."""
import re

DIR = ["dir", "", 0, 0]
SKIP = ["skip", "", 0, 0]
SHA256 = re.compile(r"[0-9a-f]{64}")
REVISION = re.compile(r"[0-9a-f]{32}")
WINDOWS_DEVICE = r"(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|COM[1-9¹²³]|LPT[1-9¹²³]) *(?:\..*)?"
_DEVICE = re.compile(WINDOWS_DEVICE, re.IGNORECASE)
WINDOWS_BAD = set(':*?"<>|')


def mirror_entries(entries, limit, path_max, allowed, reasons, revisions):
    if not isinstance(entries, dict) or len(entries) > limit:
        raise ValueError("entries")
    entries = dict(entries)
    for path, info in list(entries.items()):
        if revisions is not None and isinstance(info, list) and len(info) == 5 and info[0] == "file":
            stamp = info[4]
            if stamp is not None:
                if not isinstance(stamp, str) or not REVISION.fullmatch(stamp):
                    raise ValueError("entries")
                revisions[path] = stamp
            entries[path] = info = info[:4]
        if not path or path.startswith("/") or len(path) > path_max or not isinstance(info, list) or len(info) != 4:
            raise ValueError("entries")
        kind, value, size, mode = info
        if kind == "skip" and isinstance(value, str) and len(value) <= 32 and size == 0 and mode == 0:
            if reasons is not None and value in allowed:
                reasons[path] = value
            entries[path] = info = SKIP
        valid = (info in (DIR, SKIP) or
                 kind == "file" and isinstance(value, str) and SHA256.fullmatch(value) and
                 type(size) is int and 0 <= size < 2**63 and type(mode) is int and mode in (0, 1) or
                 kind == "link" and isinstance(value, str) and 0 < len(value) <= path_max and
                 size == 0 and type(mode) is int and mode in (0, 1))
        if not valid:
            raise ValueError("entries")
    return entries


def _windows_name(path):
    """Путь, который Windows может создать: без `: * ? " < > |`, имён устройств и точки или пробела в конце части."""
    return not WINDOWS_BAD.intersection(path) and not any(
        part[-1:] in (".", " ") or _DEVICE.fullmatch(part) for part in path.split("/"))


def portable_entries(entries, platform, source_platform):
    if platform == "win32":
        # Windows без режима разработчика не создаёт символических ссылок (`node_modules/.bin`, `.venv/bin`), а
        # имён вроде `aux.c` или `a:b` не создаёт вовсе: такие пути — «пропущен», а не откат всей синхронизации.
        for path, item in entries.items():
            if item[0] == "link" or not _windows_name(path):
                entries[path] = SKIP
        folded = set()
        for path, item in entries.items():
            if item == SKIP:
                continue
            key = path.casefold()
            if key in folded:
                raise ValueError("conflict")
            folded.add(key)
    if platform == "win32" or source_platform == "win32":
        for path, item in entries.items():
            if item[0] == "file":
                entries[path] = [*item[:3], 0 if platform == "win32" else None]
    return entries


def preview_exclusions(entries, prior, proposed, windows):
    from fnmatch import fnmatchcase

    def matches(path, pattern):
        if path.split("/", 1)[0].casefold() == ".git":
            return False
        if windows:
            path, pattern = path.casefold(), pattern.casefold()
        parts = path.split("/")
        expected = pattern.removeprefix("**/").split("/")
        return ((len(parts) >= len(expected) if pattern.startswith("**/") else len(parts) == len(expected))
                and all(fnmatchcase(part, wanted) for part, wanted in zip(parts[-len(expected):], expected)))

    def excluded(policy):
        exact, patterns = policy
        ignored, used = set(), set()
        for path in sorted(entries):
            if path in exact:
                used.add(path)
            hits = {p for p in patterns if matches(path, p)}
            used.update(hits)
            if path in exact or hits or path.rpartition("/")[0] in ignored:
                ignored.add(path)
        return {p for p in ignored if entries[p][0] not in ("dir", "skip")}, sorted(set(exact + patterns) - used)

    old, _ = excluded(prior)
    new, unused = excluded(proposed)
    return {"added": len(new - old), "returned": len(old - new), "unused": unused,
            "examples": sorted(new - old)[:4], "restored": sorted(old - new)[:4]}
