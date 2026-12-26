"""Единицы перевода макета и правки текстовых узлов Office."""
import re

from .reference_speech import millis, subtitle_cues


def translation_batches(waiting, maximum):
    """Соседние блоки пачками суммой не длиннее CHUNK_CHARS (длинный блок — пачка сам)."""
    out: list[list] = []
    for part in waiting:
        if out and out[-1][-1]["n"] + 1 == part["n"] and sum(len(p["source"]) for p in out[-1]) + len(
                part["source"]) <= maximum:
            out[-1].append(part)
        else:
            out.append([part])
    return out


def office_part(suffix, path, rich):
    word = suffix == ".docx"
    slides = suffix == ".pptx"
    if word:
        match = re.fullmatch(r"word/(document|header\d+|footer\d+|footnotes|endnotes|comments)\.xml", path)
        match = match and (rich or not path.endswith("/comments.xml"))
    elif slides:
        match = re.fullmatch(r"ppt/(slides/slide|notesSlides/notesSlide)\d+\.xml", path)
    else:
        match = re.fullmatch(r"xl/(sharedStrings|worksheets/sheet\d+)\.xml", path)
    return bool(match)


def run_edits(texts, edits):
    texts = list(texts)
    changed = set()
    for start, end, value in reversed(edits):
        offset = 0
        for i, text in enumerate(texts):
            stop = offset + len(text)
            if start < stop and offset < end:
                texts[i] = text[:max(0, start-offset)] + (value if offset <= start else "") + text[max(0, end-offset):]
                changed.add(i)
            offset = stop
    return [(i, texts[i]) for i in sorted(changed)]


def layout_unit(text, suffix, blocks, pending):
    source = " ".join(text.split())
    if pending is None:
        if len(blocks) >= 12000 or len(source) > 3000:
            raise ValueError("слишком много фрагментов или длинный абзац для сохранения макета")
        blocks.append({"source": source, "box": {"layout": suffix}})
        return text
    original, translated = next(pending)
    if source != original or not translated:
        raise ValueError()
    if suffix in (".srt", ".docx", ".pptx"):
        return text[:len(text) - len(text.lstrip())] + translated.strip() + text[len(text.rstrip()):]
    return translated


def layout_srt(text, blocks, pending, bilingual, unescape):
    def unit(body):
        return layout_unit(body, ".srt", blocks, pending)

    lines = []
    for n, (a, b, extra, text) in enumerate(subtitle_cues(text, False, unescape), 1):
        previous = len(blocks)
        # Keep markup, cue positions and line breaks out of the model's output.
        body = "".join(
            p if not p.strip() or p.startswith("<") else unit(p) for p in re.split(r"(<[^>]*>|\n)", text))
        if pending is None:
            seconds = (millis(b)-millis(a))/1000
            total = sum(len(part["source"]) for part in blocks[previous:])
            for part in blocks[previous:]:
                part["box"].update(cue=n, budget=max(1, round(17*seconds*len(part["source"])/max(1, total))))
        if bilingual:
            body = text + "\n" + body
        lines.append(f"{n}\n{a} --> {b}{extra}\n{body}\n")
    return "\n".join(lines).encode()
