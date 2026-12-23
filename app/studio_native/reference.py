"""Эталон для сравнения с ядром Rust и разработки без сборки. Исключён из поставки."""
from array import array
from collections import Counter
import heapq
import json
from itertools import groupby
import math
import operator
import re
import unicodedata


def pack(values, norm):
    if not values or not math.isfinite(norm) or norm <= 0 or not all(type(v) in (int, float) and math.isfinite(v) for v in values):
        raise ValueError("shape")
    return array("f", (v / norm for v in values)).tobytes()


def nearest(query: bytes, rows, limit) -> list[int]:
    """Держим в памяти только запрошенное число лучших совпадений."""
    q = array("f")
    q.frombytes(query)
    def scores():
        for chunk_id, raw in rows:
            v = array("f")
            v.frombytes(raw)
            if len(v) == len(q):
                yield sum(map(operator.mul, q, v)), chunk_id
    return [chunk_id for _, chunk_id in heapq.nlargest(limit, scores())]


def fuse(rankings, k, limit):
    fused = {}
    for ranked in rankings:
        for rank, chunk_id in enumerate(ranked):
            fused[chunk_id] = fused.get(chunk_id, 0.0) + 1 / (k + rank + 1)
    return sorted(fused.items(), key=lambda item: item[1], reverse=True)[:limit]


def chunks(text: str, size, overlap) -> list[str]:
    """Куски по size, соседние перекрываются на overlap; вместе (без перекрытий) — весь текст."""
    if size <= overlap:
        raise ValueError("overlap")
    out, start = [], 0
    while start < len(text):
        end = min(start + size, len(text))
        out.append(text[start:end])
        if end == len(text):
            break
        start = end - overlap
    return out


WORD = re.compile(r"[^\W_]+")


def fts_query(text, limit, knowledge):
    clean = text.replace("ё", "е").replace("Ё", "Е")
    if knowledge:
        words = dict.fromkeys(w for w in WORD.findall(clean) if len(w) > 1)
        return " OR ".join(f'"{w}"*' for w in list(words)[:limit])
    clauses = []
    end = 0
    for phrase in re.finditer(r'"([^"]*)"', clean):
        clauses.extend(f'"{word}"*' for word in WORD.findall(clean[end:phrase.start()]))
        if tokens := WORD.findall(phrase[1]):
            clauses.append('"' + " ".join(tokens) + '"')
        end = phrase.end()
    clauses.extend(f'"{word}"*' for word in WORD.findall(clean[end:]))
    return " AND ".join(clauses[:limit])

_SENTENCE = re.compile(r"(?<=[.!?…])\s+|(?<=[。！？])\s*")
_CUTS = (re.compile(r"\n\s*\n"), re.compile(r"(?<=</tr>)\s*", re.I), re.compile(r"\n"), _SENTENCE, re.compile(r"\s+"))
_GROW = (0, 2)
_NUMBERED = re.compile(r"\s*\[(\d+)\]\s?(.*)")
_LINES = re.compile(r"\s*\n\s*")


def _cuts(text: str, level: int):
    """(начало, конец) разрезов уровня; абзац и перевод строки — со всеми пробельными вокруг."""
    if level not in _GROW:
        yield from (m.span() for m in _CUTS[level].finditer(text))
        return
    pos = 0
    while (m := _CUTS[level].search(text, pos)) is not None:
        start, end = m.span()
        while start > pos and text[start - 1].isspace():
            start -= 1
        while end < len(text) and text[end].isspace():
            end += 1
        yield start, end
        pos = end


def _atoms(text: str, limit: int, level: int = 0) -> list[list[str]]:
    """Части текста не длиннее limit, каждая — [часть, разделитель после]: разрез по границам уровня
    `_CUTS[level]`, слишком длинная часть — следующим уровнем, после последнего — жёстко."""
    if len(text) <= limit:
        return [[text, ""]]
    if level == len(_CUTS):
        return [[text[i:i + limit], ""] for i in range(0, len(text), limit)]
    out, pos = [], 0
    for start, end in _cuts(text, level):
        out += _atoms(text[pos:start], limit, level + 1)
        out[-1][1] = text[start:end]
        pos = end
    tail = text[pos:]            # пусто — разрез без пробельных после «。» в самом конце
    return out + _atoms(tail, limit, level + 1) if tail else out


def split_translation(text: str, limit: int) -> list[tuple[str, str]]:
    """Куски текста после `normalize` — (кусок, разделитель после): соседние части пакуются, пока кусок
    не длиннее limit. Края кусков — не пробельные (их несут разделители), склейка — исходный текст."""
    if not text:
        return []
    chunks: list[list[str]] = []
    for part, sep in _atoms(text, limit):
        if chunks and len(chunks[-1][0]) + len(chunks[-1][1]) + len(part) <= limit:
            chunks[-1] = [chunks[-1][0] + chunks[-1][1] + part, sep]
        else:
            chunks.append([part, sep])
    return [(c, s) for c, s in chunks]


def glossary_indices(text, keys, stem):
    return [i for i, key in enumerate(keys) if key and re.search(
        rf"(?<!\w){re.escape(key)}" + ("" if len(key) >= stem else r"(?!\w)"), text)]


def _starts(text: str) -> list[int]:
    """Начала предложений текста без пробельных снаружи (разрезы — как у `split`)."""
    return [0] + [m.end() for m in _SENTENCE.finditer(text) if m.end() < len(text)]


def translation_tail(text: str, limit, count) -> str:
    """Контекст следующего куска: последние count предложений перевода, не длиннее limit;
    длиннее и одно — его конец с начала слова."""
    text = text.strip()
    for start in _starts(text)[-count:]:
        if len(text) - start <= limit:
            return text[start:].strip()
    end = text[-limit:]
    space = re.search(r"\s", end)
    return end[space.end():].strip() if space is not None and end[space.end():].strip() else end


def repeats(previous: str, text: str) -> bool:
    """Исходник куска начинается тем же предложением, каким кончился предыдущий (припев, повтор строки): его
    перевод вправе начаться концом прежнего перевода, и снять «повтор контекста» значило бы потерять текст —
    такому куску контекст не дают."""
    previous, text = previous.strip(), text.strip()
    if not previous or not text:
        return False
    last = previous[_starts(previous)[-1]:].strip()
    starts = _starts(text)
    first = text[:starts[1]] if len(starts) > 1 else text
    return first.strip() == last


def numbered(fragments: list[str]) -> str:
    """Фрагменты снимка строками «[n] текст»; переносы внутри фрагмента — пробелом."""
    return "\n".join(f"[{n}] " + _LINES.sub(" ", f.strip()) for n, f in enumerate(fragments, 1))


def parse_numbered(answer: str, count: int) -> "list[str] | None":
    """Переводы фрагментов по номерам 1…count. Строка без номера между номерами — продолжение предыдущего
    фрагмента (модель перенесла), до первого номера — пропускается, после последнего — None: это скорее
    примечание модели, чем перенос, и на снимок его не наложить. Номер дважды, лишний, пропущенный или пустой
    перевод — None."""
    found: dict[int, str] = {}
    current, tail = None, False
    for line in answer.splitlines():
        m = _NUMBERED.fullmatch(line)
        if m is not None:
            current, tail = int(m.group(1)), False
            if current in found:
                return None
            found[current] = m.group(2).strip()
        elif current is not None and line.strip():
            found[current] = f"{found[current]} {line.strip()}".strip()
            tail = True
    if tail or set(found) != set(range(1, count + 1)) or not all(found.values()):
        return None
    return [found[n] for n in range(1, count + 1)]

_LINE_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_WORD = re.compile(r"(?<![^\s(«])[^\W\d_]{4,}(?=[\s,!?;:)»]|\.(?:\s|$)|$)")
_PROTECTED = re.compile(r"[<>{}\[\]`|$@\\/_*=:#~]")
_MARKERS = re.compile(r"^\s*(?:[-+>#]|\d+\.)\s", re.M)
_LOOKALIKE = str.maketrans("aceopxy", "асеорху")
_CYRILLIC = re.compile(r"[а-яё]")
_LATIN = re.compile(r"[a-z]")
_CYR_WORD = re.compile(r"(?<!\w)[А-Яа-яЁё]{4,}(?!\w)")


def garbled_chars(text: str) -> int:
    return text.count("(cid:") + sum(c == "\ufffd" or unicodedata.category(c) == "Co" for c in text)


def repeated(text: str) -> bool:
    """Узкий случай Translate: 8 одинаковых соседних строк от 12 знаков."""
    for line, run in groupby(map(str.strip, text.splitlines())):
        if len(line) >= 12 and sum(c.isalnum() for c in line) >= 6 and sum(1 for _ in run) >= 8:
            return True
    return False


def alnum_count(text):
    return sum(c.isalnum() for c in text)


def preserves_lines(original, candidate):
    lines = iter(candidate.splitlines())
    return all(any(line == expected for line in lines)
               for expected in original.splitlines() if expected.strip())


def correct_heading(title, crop):
    first = list(_CYR_WORD.finditer(title))
    original = tuple(word[0] for word in first)
    words = list(_CYR_WORD.finditer(crop))
    changes = set()
    for i in range(len(words) - len(original) + 1):
        span = words[i:i + len(original)]
        if not all(crop[left.end():right.start()].isspace() for left, right in zip(span, span[1:])):
            continue
        seen = tuple(word[0].upper() for word in span)
        diff = [k for k, (a, b) in enumerate(zip(original, seen)) if a != b]
        if not diff:
            return None  # вырезка подтвердила исходное чтение
        if len(diff) == 1:
            k = diff[0]
            a, b = original[k], seen[k]
            if len(a) == len(b) and sum(x != y for x, y in zip(a, b)) == 1:
                changes.add((k, b))
    if len(changes) != 1:
        return None
    k, replacement = changes.pop()
    word = first[k]
    return title[:word.start()] + replacement + title[word.end():]


def _plain_lines(text: str):
    fence = None
    for index, line in enumerate(text.splitlines(keepends=True)):
        marker = _LINE_FENCE.match(line)
        if fence:
            if marker and marker[1].startswith(fence) and not marker[2].strip():
                fence = None
        elif marker:
            fence = marker[1]
        elif not (_PROTECTED.search(line) or _MARKERS.match(line) or line.startswith(("    ", "\t"))):
            yield index, line


def _variant(word: str) -> str:
    if len(_LATIN.findall(word)) != 1 or len(_CYRILLIC.findall(word)) != len(word) - 1:
        return word
    return word.translate(_LOOKALIKE)


def suspect_words(text):
    return any(_variant(m[0]) != m[0] for _, line in _plain_lines(text) for m in _WORD.finditer(line))


def reconcile(pages: dict[int, str], targets: set[int]) -> dict[int, str]:
    """Сверить свежие страницы с двумя другими версиями той же строки.

    Меняется одна визуально похожая строчная буква в слове обычного текста.
    Реквизиты, разметка, имена с заглавной и строки без двух свидетелей остаются посимвольно прежними.
    """
    if len(pages) < 3:
        return {}
    page_lines = {n: {line.strip() for _, line in _plain_lines(text)} for n, text in pages.items()}
    witnesses = Counter(line for lines in page_lines.values() for line in lines)
    result = {}
    for n in targets:
        text = pages[n]
        lines = text.splitlines(keepends=True)
        own = page_lines[n]
        for index, line in _plain_lines(text):
            candidate = _WORD.sub(lambda m: _variant(m[0]), line)
            if candidate != line and witnesses[candidate.strip()] - (candidate.strip() in own) >= 2:
                lines[index] = candidate
        corrected = "".join(lines)
        if corrected != text:
            result[n] = corrected
    return result

MARK = re.compile(r"(?i)\b(срок\w*|дедлайн|выполнить до|до|deadline|due)\b")
MEETING = re.compile(r"(?i)встреч|совещани|протокол|заседани|meeting")
DATE = re.compile(r"\b(?:\d{4}-\d\d-\d\d|\d{1,2}[./]\d{1,2}[./]\d{4})\b")
SHEET_ROW = re.compile(r"^(.+?) \[(\d+)] (.*)$")


def table_day(value):
    from datetime import datetime
    text = str(value).strip().split(" ", 1)[0].split("T", 1)[0]
    for pattern in ("%Y-%m-%d", "%d.%m.%Y", "%d/%m/%Y"):
        try:
            value = datetime.strptime(text, pattern)
            return value.year, value.month, value.day
        except ValueError:
            pass
    return None


def dated(line):
    from datetime import date
    match = DATE.search(line)
    if match:
        try:
            value = match[0]
            if "-" in value:
                return date.fromisoformat(value).timetuple()[:3]
            d, m, y = map(int, re.split("[./]", value))
            return date(y, m, d).timetuple()[:3]
        except ValueError:
            pass
    return None


def record_hits(text, folded, term, limit):
    found = [(i, pos, line) for i, line in enumerate(text.splitlines()) if (pos := line.casefold().find(term)) >= 0]
    return len(found), found[:limit]


def record_dates(name, text, folded, deadlines, who, term):
    dates = []
    lines = text.splitlines()
    meeting = MEETING.search(name)
    columns = {}
    for i, line in enumerate(lines):
        date_source = line
        sheet = SHEET_ROW.match(line) if name.lower().endswith(".xlsx") else None
        if sheet:
            cells = sheet[3].split("\t")
            label = MARK if deadlines else MEETING
            if sheet[1] not in columns:
                columns[sheet[1]] = next((j for j, cell in enumerate(cells) if label.search(cell)), None)
            col = columns[sheet[1]]
            if col is not None and col < len(cells):
                date_source = cells[col]
                if not deadlines and not dated(date_source):
                    date_source = line
        if deadlines:
            if who and who not in line.casefold():
                continue
            if term not in line.casefold():
                continue
            if not MARK.search(line) and date_source == line:
                continue
            if marker := MARK.search(date_source):
                date_source = date_source[marker.end():] if dated(date_source[marker.end():]) else date_source
        elif not (MEETING.search(line) or (meeting and i < 4 and not MARK.search(line))
                  or (sheet and columns.get(sheet[1]) is not None)):
            continue
        day = dated(date_source) or (dated(name) if i == 0 else None)
        if day:
            dates.append((i, day, line))
    return dates


def filter_rows(rows, tests, number):
    def match(row):
        for col, op, target in tests:
            value = row[col] if col < len(row) else ""
            if op.startswith("date"):
                value = table_day(value)
            elif op.startswith("number"):
                value = number(value)
            else:
                value = value.strip().casefold()
            if (value is None or (op == "eq" and value != target) or (op == "ne" and value == target)
                    or (op == "contains" and target not in value) or (op == "not_contains" and target in value)
                    or (op == "number_gt" and value <= target) or (op == "number_lt" and value >= target)
                    or (op in ("number_gte", "date_from") and value < target)
                    or (op in ("number_lte", "date_to") and value > target)):
                return False
        return True
    return [i for i, row in enumerate(rows) if match(row)]


def groups(rows, by):
    grouped = {}
    for i, row in enumerate(rows):
        key = tuple(row[j] or "—" for j in by)
        grouped.setdefault(key, []).append(i)
    return [(list(key), indices) for key, indices in grouped.items()]


def sheet_rows(text, sheet):
    sheets = {}
    for line in text.splitlines():
        if match := SHEET_ROW.match(line):
            sheets.setdefault(match[1], []).append((int(match[2]), match[3].split("\t")))
    names = list(sheets)
    return names, sheets[names[sheet-1]] if 1 <= sheet <= len(names) else []


def message_size(messages):
    chars, pics, plain = 0, 0, True
    for message in messages:
        content = message.get("content")
        if isinstance(content, str):
            chars += len(content)
        elif isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and part.get("type") == "text":
                    chars += len(part.get("text") or "")
                else:
                    plain = False
                    if isinstance(part, dict) and part.get("type") == "image_url":
                        pics += 1
        for tc in message.get("tool_calls") or []:
            chars += len((tc.get("function") or {}).get("arguments") or "")
    return chars, pics, plain


def summary_transcript(messages):
    parts = []
    for item in messages:
        content = item["content"]
        if isinstance(content, list):
            content = "\n".join(p["text"] if p["type"] == "text" else "[image]" for p in content)
        parts.append(f'{item["role"]}: {content}')
    return "\n\n".join(parts)


def text_parts(lengths, stride, count):
    if not stride:
        return None
    needed = sum(max(1, (size + stride - 1) // stride) for size in lengths)
    return needed if needed <= count else None


def frame_within_budget(text, limit):
    return text.count(",") + text.count("[") + text.count("{") <= limit


def mp3_offset(head):
    if len(head) == 10 and head[:3] == b"ID3":
        return 10 + sum((b & 0x7F) << s for b, s in zip(head[6:10], (21, 14, 7, 0))) + (10 if head[5] & 0x10 else 0)
    return 0


def mp3_header(data):
    for i in range(len(data) - 3):
        if data[i] == 0xFF and data[i + 1] & 0xE0 == 0xE0:
            version, layer, rate = (data[i + 1] >> 3) & 3, (data[i + 1] >> 1) & 3, (data[i + 2] >> 2) & 3
            if version != 1 and layer and rate != 3 and data[i + 2] >> 4 != 15:
                return version, layer, rate, data[i + 3] >> 6 == 3
    return None


def rpc_json(data, max_depth):
    return json.loads(data)


class Events:
    def __init__(self):
        self.data = bytearray()
        self.cr = False
        self.seen = 0

    def feed(self, chunk):
        if not chunk:
            return []
        if self.cr and chunk.startswith(b"\n"):
            chunk = chunk[1:]
        self.cr = chunk.endswith(b"\r")
        self.data.extend(chunk.replace(b"\r\n", b"\n").replace(b"\r", b"\n"))
        events = []
        while True:
            end = self.data.find(b"\n\n", max(self.seen - 1, 0))
            if end < 0:
                self.seen = len(self.data)
                return events
            event = bytes(self.data[:end])
            del self.data[:end + 2]
            self.seen = 0
            raw = b"\n".join(line[5:].lstrip(b" ") for line in event.split(b"\n") if line.startswith(b"data:"))
            if raw:
                events.append(raw)


_END = object()


def _json_float(v: float) -> str:
    """Число с точкой, как у `json.dumps` (allow_nan)."""
    if v != v:
        return "NaN"
    if v in (float("inf"), float("-inf")):
        return "Infinity" if v > 0 else "-Infinity"
    return float.__repr__(v)


def json_head(value, room: int) -> str:
    """Начало `json.dumps(value, ensure_ascii=True)` не длиннее `room` знаков без сериализации остального. Обход —
    своим стеком, а не рекурсией (`structuredContent` любой глубины: `[[[…]]]` глубже предела рекурсии Python не
    роняет ход), и ленивый: каждый пройденный элемент даёт хотя бы знак, поэтому работа — не больше `room` шагов;
    строки и ключи режутся до `room` знаков заранее (знак даёт до 6 знаков JSON)."""
    if room <= 0:
        return ""
    encode = json.encoder.encode_basestring_ascii

    def scalar(v) -> str:
        if isinstance(v, str):
            return encode(v[:room])
        if v is None:
            return "null"
        if v is True:
            return "true"
        if v is False:
            return "false"
        if isinstance(v, int):
            return int.__repr__(v)
        if isinstance(v, float):
            return _json_float(v)
        raise TypeError(f"Object of type {type(v).__name__} is not JSON serializable")

    def key(k) -> str:
        if isinstance(k, str):
            return encode(k[:room])
        if isinstance(k, float):
            return encode(_json_float(k))
        if k is True or k is False or k is None:
            return f'"{scalar(k)}"'
        if isinstance(k, int):
            return f'"{int.__repr__(k)}"'
        raise TypeError(f"keys must be str, int, float, bool or None, not {type(k).__name__}")

    parts, size = [], 0

    def full(piece: str) -> bool:
        nonlocal size
        parts.append(piece)
        size += len(piece)
        return size >= room

    stack = []                           # [итератор, словарь?, первый элемент?]
    item, fresh = value, True
    while True:
        if fresh:
            if isinstance(item, (list, tuple)):
                stop = full("[")
                stack.append([iter(item), False, True])
            elif isinstance(item, dict):
                stop = full("{")
                stack.append([iter(item.items()), True, True])
            else:
                stop = full(scalar(item))
            if stop:
                break
        if not stack:
            break
        frame = stack[-1]
        nxt = next(frame[0], _END)
        if nxt is _END:
            stack.pop()
            if full("}" if frame[1] else "]"):
                break
            fresh = False
            continue
        sep = "" if frame[2] else ", "
        frame[2] = False
        if frame[1]:
            k, item = nxt
            stop = full(sep + key(k) + ": ")
        else:
            item = nxt
            stop = bool(sep) and full(sep)
        if stop:
            break
        fresh = True
    return "".join(parts)[:room]
