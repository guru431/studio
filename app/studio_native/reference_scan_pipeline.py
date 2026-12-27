"""Выбор источника, страниц и вариантов распознавания."""


def document_stage(stage, elapsed):
    if stage != "жду карту":
        return stage
    seconds = max(0, int(elapsed))
    return f"{stage} · {seconds // 60}:{seconds % 60:02d}"


def photo_reader(links, reader):
    if reader is not None and reader[0].s06:
        found = sorted(((l.connection, l.models[0]) for l in links
                        if not l.connection.s06 and l.models), key=lambda r: not r[0].proxied)
        if not found:
            raise ValueError()
        return found[0]
    return reader


def scan_tiff(image, pages, name, limits, transpose, png):
    pixels, side, maximum = limits
    converted, size = [], 0
    for n in pages:
        image.seek(n-1)
        if image.width * image.height > pixels:
            return "pixels"
        frame = transpose(image).convert("RGB")
        frame.thumbnail((side, side))
        raw = png(frame)
        size += len(raw)
        if size > maximum:
            return "size"
        converted.append((f"{name}.{n}.png", raw))
    return converted


def scan_uploads(files, formats, mime):
    if formats:
        return [(name, data, mime[fmt]) for (name, data), fmt in zip(files, formats)]
    return [(files[0][0], files[0][1], "application/pdf")]


def scan_edited(text, maximum):
    text = text.strip()
    if not text:
        raise ValueError("текст страницы пуст")
    if len(text) > maximum:
        raise ValueError(f"текст страницы длиннее {maximum:,} знаков".replace(",", " "))
    return text


def scan_box_rows(lines):
    return [[line.text, *line.box] for line in lines]


def scan_page_ref(page, has_source):
    if has_source:
        return page["n"] - 1, False
    if page["media_id"] is None and page["state"] in ("failed", "blank"):
        return None, False
    return None, True


def scan_progress(name, count):
    stem = name.rsplit(".", 1)[0] if "." in name else name
    return stem, max(3, count // 4)


def scan_attempt(original, failure, short, retries, warnings):
    if failure:
        return (original, warnings[0], retries) if original else (None, str(failure), retries)
    if short:
        return original, warnings[1], retries


def scan_mcp_result(text, maximum, empty):
    if not text:
        raise ValueError(empty)
    if len(text) > maximum:
        raise ValueError("ответ модели обрезан — страница слишком плотная")
    return text
