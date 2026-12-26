"""Страницы PDF и проекции маски для сверки с Rust."""
from itertools import groupby
import re

from PIL import Image

RANGE = re.compile(r"([0-9]{1,3})(?:\s*[-–]\s*([0-9]{1,3}))?")


def page_indices(spec: str, count: int) -> list[int]:
    selected: dict[int, None] = {}
    for item in spec.split(","):
        match = RANGE.fullmatch(item.strip())
        if match is None:
            raise ValueError("pages")
        first, last = (int(value) for value in (match[1], match[2] or match[1]))
        if not 1 <= first <= last <= count:
            raise ValueError("pages")
        selected.update(dict.fromkeys(range(first - 1, last)))
    return list(selected)


def pdf_tables(pages, limit, number):
    rows = []
    width = 0
    for n_page, text in pages:
        for line in text.splitlines():
            parts = re.split(r"(?:\s{2,}|\t|\s*\|\s*)", line.strip().strip("|").strip())
            if len(parts) < 2:
                continue
            width = max(width, len(parts))
            if (width+1)*(len(rows)+2) > limit:
                raise ValueError("cells")
            row = [n_page]
            for part in parts:
                n = number(part) if re.fullmatch(r"[+-]?(?:0|[1-9]\d{0,13})(?:[,.]\d+)?", part) else None
                row.append(n if n is not None else part)
            rows.append(row)
    return [["Страница", *range(1, width+1)], *rows] if rows else []


def has_layer(text, minimum):
    from .reference import garbled_chars
    if "camscanner" in text.casefold():
        # Длинный водяной знак не должен скрыть скан под ним.
        text = "\n".join(line for line in text.splitlines() if "camscanner" not in line.casefold())
    chars = sum(not c.isspace() for c in text)
    return chars >= minimum and garbled_chars(text) * 20 < chars


def scan_pages(pages):
    if any(text for text, _ in pages) and not any(scan for _, scan in pages):
        return [(text, False) for text, _ in pages]
    return [(text, not text or scan) for text, scan in pages]


def scan_plan(scanned, maximum):
    texts = [t for t, _ in scanned]
    pages = [{"n": n, "state": "waiting", "media_id": None, "detail": None, "text": None} if wanted
             else {"n": n, "state": "layer", "media_id": None, "detail": None, "text": t} for n, (t, wanted) in enumerate(scanned, 1)]
    waiting = sum(p["state"] == "waiting" for p in pages)
    if waiting > maximum:
        raise ValueError("pages")
    if waiting:
        return None, pages
    text = "\n\n".join(t for t in texts if t)
    return text, None


def scan_attachment(rows, marks, limit, cut):
    parts = []
    for p in rows:
        if p["state"] in ("done", "layer"):
            warning = f"\n\n[проверка OCR: {p['detail']}]" if marks and p["detail"] else ""
            parts.append(f"Страница {p['n']}\n\n{p['text'] or ''}{warning}")
        elif p["state"] == "failed" and marks:
            parts.append(f"[страница {p['n']} не распознана: {p['detail']}]")
    text = "\n\n".join(parts)
    return text[:max(0, limit - len(cut))] + cut[:limit] if len(text) > limit else text


def deskew_angle(pixels, w, h):
    mask = Image.frombytes("L", (w, h), pixels)
    # Поля с тёмными краями фотографии и рамки листа не должны задавать угол.
    core = (w // 8, h // 8, w - w // 8, h - h // 8)
    if mask.crop(core).histogram()[255] < 900:
        return 0

    def projection(angle: float) -> tuple[int, ...]:
        rows = mask.rotate(angle).crop(core)
        return rows.resize((1, rows.height), Image.Resampling.BOX).get_flattened_data()

    def score(angle: float) -> float:
        density = projection(angle)
        return sum(n * n for n in density) / max(1, sum(density))

    baseline = score(0)
    coarse = max(range(-8, 9), key=score)
    if abs(coarse) == 8:             # оптимум за пределом уверенного небольшого наклона
        return 0
    angle = max((coarse + step / 4 for step in range(-3, 4)), key=score)
    if abs(angle) < 0.5 or score(angle) < baseline * 1.18:
        return 0
    density = projection(angle)
    floor = max(4, max(density) / 5)
    bands = sum(1 for ink, rows in groupby(density, key=lambda count: count >= floor)
                if ink and sum(1 for _ in rows) >= 2)
    if bands < 3:                  # одиночная косая надпись или печать не задаёт наклон листа
        return 0
    return angle


def scan_glyphs(pixels, w, h):
    mask = Image.frombytes("L", (w, h), pixels)
    projected = mask.resize((1, mask.height), Image.Resampling.BOX).get_flattened_data()
    row_count = glyphs = 0
    for ink, rows in groupby(enumerate(projected), key=lambda row: row[1] >= 4):
        if not ink:
            continue
        band = [y for y, _ in rows]
        if not 4 <= len(band) <= 36:
            continue
        xs, _ = mask.crop((0, band[0], mask.width, band[-1] + 1)).getprojection()
        count = sum(1 for on, run in groupby(xs) if on and 1 <= sum(run) <= 35)
        if count >= 8:
            row_count += 1
            glyphs += count
    return glyphs if row_count >= 8 else 0
