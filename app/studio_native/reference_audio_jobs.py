"""Проверка задания, части расшифровки и озвучка ролика."""
from dataclasses import asdict
import math
import re

from .reference_media import validate_dub
from .reference_speech import speech_turns


def check_audio_job(name, operation, count, options, types, maximum):
    if not (isinstance(name, str) and name.startswith("job-") and name[4:].isascii()
            and name[4:].replace("_", "").isalnum()):
        raise ValueError("audio job")
    if operation not in types or type(count) is not int or not 0 < count <= maximum:
        raise ValueError("audio operation")
    if operation == "concat_video" and count != 2:
        raise ValueError("video inputs")
    if operation not in {"join", "concat", "concat_video", "dub"} and count != 1:
        raise ValueError("audio inputs")
    expected = {"start", "length"} if operation in {"cut", "wav"} else set()
    if operation.startswith("speech-"):
        expected = {"speed"}
    if operation == "dub":
        expected = {"cues", "duration", "mix", "volume"}
    if not isinstance(options, dict) or set(options) != expected:
        raise ValueError("audio options")
    if operation == "dub":
        try:
            validate_dub(options, count)
        except (ValueError, TypeError):
            raise ValueError("audio options") from None
    elif operation.startswith("speech-"):
        speed = options["speed"]
        if type(speed) not in (int, float) or not 0.5 <= speed <= 2:
            raise ValueError("audio speed")
    elif options:
        start, length = options["start"], options["length"]
        if start is None and operation == "wav":
            start = 0
        if (type(start) not in (int, float) or type(length) not in (int, float)
                or not math.isfinite(start) or not math.isfinite(length) or not 0 <= start or not 0 < length):
            raise ValueError("audio timing")


def recording_parts(duration, step, marker):
    total = math.ceil(duration / step)
    length = duration / total
    parts = []
    for n in range(total):
        start = n * length
        s = int(start)
        stamp = f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}"
        parts.append((start, length if n < total - 1 else duration - start, f"часть {n + 1} из {total}",
                      marker.format(n + 1, stamp)))
    return parts


def recording_turns(segments, start, marker, previous):
    part, raw = speech_turns([(s.start + start, s.end + start, s.speaker, s.text) for s in segments])
    if part and previous:
        part.insert(0, (start, start, None, marker))
        previous += 1
    return part, [{**r, "turn": r["turn"] + previous} for r in raw]


def recording_result(replicas, minutes):
    draft = "\n".join(f"{r.speaker or ''} {r.text}".strip() for r in replicas) if minutes else None
    return ([asdict(s) for s in replicas], len({s.speaker for s in replicas if s.speaker}),
            " ".join(s.text for s in replicas), draft)


def dub_line(text, duration, limit):
    text = " ".join(text.split()).replace("-->", "→")
    if not text or len(text) > limit:
        return "", None
    if len(text) > 17 * duration / 1000:
        text = re.sub(r"(?i)\bв настоящее время\b", "сейчас", text)
        text = re.sub(r"(?i)\bдля того чтобы\b", "чтобы", text)
        return text, max(1, round(17 * duration / 1000))
    return text, None


def dub_timing(start, end, next_start, length):
    if not math.isfinite(length) or length > 120:
        return None
    if next_start is not None:
        end = min(end, max(start + 100, next_start))
    else:
        end = max(end, start + math.ceil(length * 500))
    speed = min(8.0, max(1.0, length * 1000 / (end - start)))
    return [start, end, round(speed, 4)]
