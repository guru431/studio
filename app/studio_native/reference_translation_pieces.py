"""Переходы между фрагментами перевода, языки, окна выдачи и экспорт."""
import unicodedata


class TranslationPieces:
    def __init__(self, pieces, context, mode, limit, count):
        self.pieces, self.context, self.mode = pieces, context, mode
        self.limit, self.count = limit, count
        self.index, self.text = 0, ""

    @staticmethod
    def cut(text, context, limit, count):
        from .reference import split_translation
        pieces = split_translation(text, max(1, len(text) // 2))
        return TranslationPieces(pieces, context, "cut", limit, count)

    @staticmethod
    def tool(pieces, context, allow, limit, count):
        return TranslationPieces(pieces, context, "instructions" if allow else "plain", limit, count)

    def current(self):
        if self.index < len(self.pieces):
            return self.pieces[self.index][0], None if self.mode == "plain" else self.context

    def append(self, answer):
        from .reference import repeats, without_echo, translation_tail
        if self.index >= len(self.pieces):
            raise ValueError("parts")
        piece, sep = self.pieces[self.index]
        if self.mode != "cut":
            answer = unicodedata.normalize("NFC", answer.strip())
            if not answer:
                return False
            if self.mode == "instructions":
                answer = without_echo(answer, self.context)
        self.index += 1
        if self.mode != "plain":
            following = self.pieces[self.index][0] if self.index < len(self.pieces) else ""
            self.context = "" if repeats(piece, following) else translation_tail(answer, self.limit, self.count)
        self.text += answer + sep
        return True


def translation_detected(body, langs):
    from .reference import language_code
    try:
        content = body["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        return None
    return language_code(content.lower(), langs) if isinstance(content, str) else None


def translation_direction(row, auto, connected):
    from .reference_translation_io import scan_sample
    origin = row["source_lang"]
    if origin == auto:
        origin = row["detected_lang"]
        if origin is None and row["result_lang"] is None and connected:
            sample = row["source"] if row["scan_id"] is None else scan_sample(row["source"])
            return auto, sample
        origin = origin or auto
    return origin, None


def translation_prompt(source, target, langs, default, render, additions):
    origin = f"from {langs[source][1]}" if source in langs else "from its original language"
    lang = langs[target][1]
    prompt = render("translate_text", source=origin, lang=lang) or default.format(source=origin, target=lang)
    return f"{prompt}\n{additions}" if additions else prompt


def translation_export(row, stem, fmt, suffix, auto, rtl):
    target = row["result_lang"] or row["target_lang"]
    origin = row["detected_lang"] or row["source_lang"]
    if origin == auto:
        origin = "und"
    name = f"{stem}.{target}.{fmt}"
    if fmt in ("layout", "bilingual_srt"):
        if not row["has_layout"] or row["state"] != "done" or not row["source_media_id"]:
            raise ValueError(409, "нет готового перевода с макетом")
        if fmt == "bilingual_srt":
            if suffix != ".srt":
                raise ValueError(422, "ожидаются субтитры SRT")
            target = f"dual-{target}"
        name = f"{stem}.{target}{suffix}"
    elif fmt == "bilingual":
        name = f"{stem}.{origin}-{target}.docx"
    return name, row["scan_id"] is not None, (origin in rtl, target in rtl)


def translation_detail(row, out, parts, job):
    return out | {"connection_id": row["connection_id"], "media_id": row["source_media_id"],
                  "scan_id": row["scan_id"], "live": job.live if job is not None and row["state"] == "working" else "",
                  "parts": parts}


def translation_layout(kind, scanned, suffix, requested):
    return kind == "file" and not scanned and (suffix in (".srt", ".xlsx", ".xlsm", ".pptx")
                                                or suffix in (".pdf", ".docx") and requested)


def translation_blocks(content, scale, gap, heights):
    from .reference import spot_lines, spot_blocks
    return [{"source": text, "box": list(box)} for text, box in spot_blocks(spot_lines(content, scale), gap, heights)]


def translation_text_input(text, maximum):
    from .reference_translation_jobs import translation_normalize
    text = translation_normalize(text)
    if not text:
        raise ValueError("empty")
    if len(text) > maximum:
        raise ValueError("too_long")
    return text


def translation_preview_ids(rows):
    return [r["id"] for r in rows if r["kind"] == "photo"]


def translation_glossary_rows(uid, glossary):
    from .reference_translation_io import glossary_pairs
    return [(uid, n, *pair) for n, pair in enumerate(glossary_pairs(glossary), 1)]


def translation_preferences(rows, tone):
    return tuple((r["term"], r["translation"]) for r in rows), tone[0] if tone is not None else ""
