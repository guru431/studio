"""План презентации, размеры столбцов, пути ZIP и правки Word."""
import difflib
import re
from itertools import zip_longest


def slide_plan(text, heading, available, wrap):
    result = []
    notes = []
    cover = bool(heading) or bool(re.search(r"(?m)^##\s", text))
    title = heading[:90]
    lines = []
    picture = None

    def flush():
        nonlocal picture
        is_title = cover and not result and not picture
        result.append((is_title, title or str(len(result) + 1), "\n".join(notes), lines, picture))
        notes.clear()
        picture = None
        if len(result) > 120:
            raise ValueError("больше 120 слайдов — сократите текст")

    for line in text.splitlines():
        if not line.strip():
            continue
        if line.startswith(("> ", "Notes:", "Заметки:")):
            notes.append(re.split(r"^> |^[^:]+:", line, maxsplit=1)[1].strip())
            continue
        image = re.fullmatch(r"!\[[^\]]*]\(([^)]+)\)", line.strip())
        if image:
            if image[1] not in available:
                raise ValueError("добавьте иллюстрацию с указанным именем")
            if picture:
                flush()
                lines = []
            picture = image[1]
            title = title or image[1][:90]
            continue
        if line.strip() == "---":
            if title:
                flush()
                title, lines = "", []
            continue
        if not title or line.startswith("#"):
            if title:
                flush()
            title, lines = line.strip("# ")[:90], []
            line = line.strip("# ")[90:]
        level = min(4, (len(line)-len(line.lstrip()))//2)
        for part in wrap(re.sub(r"^[-*]\s+", "", line.strip()), 54):
            if len(lines) == 9:
                flush()
                lines = []
            lines.append((level, part))
    if not title:
        raise ValueError("нет текста для презентации")
    flush()
    return result


def sheet_plan(rows, title, maximum):
    rows = list(rows)
    widths = []
    if title:
        if len(title) > 31 or re.search(r"[\\/?*:\[\]]", title):
            raise ValueError("проверьте имя листа Excel")
    count = 0
    for i, row in enumerate(rows, 1):
        count += len(row)
        if count > maximum or len(row) > 16384:
            raise ValueError("слишком большая таблица")
        for j, value in enumerate(row, 1):
            if isinstance(value, str) and len(value) > 32767:
                raise ValueError("слишком длинный текст ячейки")
            if i <= 100:
                if j > len(widths):
                    widths.append(13)
                widths[j - 1] = min(60, max(widths[j - 1], len(str(value)) + 3))
    return rows, widths


class PackageNames:
    def __init__(self, limit, expanded):
        self.seen = set()
        self.limit, self.expanded = limit, expanded
        self.size = 0

    @property
    def count(self):
        return len(self.seen)

    def add(self, name, length):
        parts = name.replace("\\", "/").split("/")
        if any(not p or p in {".", ".."} or ":" in p or "\x00" in p for p in parts):
            raise ValueError("недопустимый путь в архиве")
        self.size += length
        normalized = "/".join(parts)
        if normalized.casefold() in self.seen or len(self.seen) >= self.limit or self.size > self.expanded:
            raise ValueError("слишком много данных или повтор имени")
        self.seen.add(normalized.casefold())
        return normalized


def revision_plan(before, after):
    result, pairs = [], []
    count = 0
    a, b = before.splitlines(), after.splitlines()
    if len(a) + len(b) > 20000:
        raise ValueError("слишком много строк для сравнения")
    for op, i, j, k, end in difflib.SequenceMatcher(None, a, b).get_opcodes():
        if op == "equal":
            for line in a[i:j]:
                result.append((line, []))
            continue
        for left, right in zip_longest(a[i:j], b[k:end], fillvalue=""):
            count += 1
            if count <= 30:
                pairs.append([left[:400], right[:400]])
            runs = []
            result.append((None, runs))
            old, new = (re.findall(r"\w+|\s+|[^\w\s]", line) for line in (left, right))
            for tag, x, y, u, v in difflib.SequenceMatcher(None, old, new).get_opcodes():
                if tag == "equal":
                    runs.append(("equal", "".join(old[x:y])))
                else:
                    if y > x:
                        runs.append(("del", "".join(old[x:y])))
                    if v > u:
                        runs.append(("ins", "".join(new[u:v])))
    return result, count, pairs
