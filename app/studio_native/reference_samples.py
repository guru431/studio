"""Разбор фрагмента, проверка образцов и WAV без метаданных."""
from io import BytesIO
import math
import wave


def sample_range(fields, minimum, maximum) -> tuple[float, float]:
    try:
        start = float(fields.get("start") or 0)
        end = fields.get("end")
        length = float(end) - start if end is not None and end != "" else maximum
    except (TypeError, ValueError, OverflowError):
        start, length = -1, 0
    if not math.isfinite(start) or start < 0 or not minimum <= length <= maximum:
        raise ValueError("range")
    return start, length


def sample_text(text, limit) -> str:
    text = text.strip()
    if not 1 <= len(text) <= limit:
        raise ValueError("text", f"текст образца — от 1 до {limit} знаков: что именно сказано в записи")
    return text


def sample_plan(samples, old, first_id, load, new_id, now, limit):
    result, ids, mids = [], set(), set()
    for index, item in enumerate(samples):
        previous = old.get(item.id)
        if item.id is not None and (previous is None or item.id in ids):
            raise ValueError("samples", "неверный список образцов голоса")
        sample_id = item.id or (first_id if index == 0 else None) or new_id()
        if item.upload:
            draft = load(item.upload)
            if not draft or draft[0] in mids:
                raise ValueError("samples", "подготовленный образец недоступен — загрузите запись ещё раз")
            mid, duration = draft
        elif previous is not None:
            mid, duration = previous["media_id"], previous["duration"]
        else:
            raise ValueError("samples", "нужна запись образца: файл или с микрофона")
        ids.add(sample_id)
        mids.add(mid)
        result.append((sample_id, sample_text(item.text, limit), mid, duration, previous["created"] if previous else now()))
    return result


def clean_wav(rate, frames, width, channels, sample, read):
    if (not 8000 <= rate <= 96000 or channels not in (1, 2) or not 1 <= width <= 4 or
            not 0 < frames <= rate*(15 if sample else 300) or sample and frames < rate/2):
        raise ValueError()
    data = read(frames)
    if len(data) != frames*width*channels:
        raise ValueError()
    clean = BytesIO()
    with wave.open(clean, "wb") as target:
        target.setparams((channels, width, rate, frames, "NONE", ""))
        target.writeframes(data)
    return clean.getvalue()
