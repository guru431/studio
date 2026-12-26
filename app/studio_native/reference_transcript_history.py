"""Представление правок и перенос старых расшифровок из MCP."""
import json
import unicodedata
from urllib.parse import unquote

from .reference_speech import speech_segments


def transcript_edits(raw):
    data = json.loads(raw) if raw else {}
    return {key: dict(data.get(key) or {}) for key in ("texts", "names", "speakers")} | {
        "speaker_count": data.get("speaker_count")}


def speaker_names(rows, limit):
    names = {}
    if limit:
        for row in rows:
            for name in transcript_edits(row["edits"])["names"].values():
                names.setdefault(name.casefold(), name)
                if len(names) == limit:
                    return list(names.values())
    return list(names.values())


def transcript_name(raw, limit):
    name = unicodedata.normalize("NFC", unquote(raw)).strip().replace("\x00", "")[:limit]
    return name or "запись"


def transcript_limits(step, options, minimum, language):
    if type(seconds := options.get("max_seconds")) is int and seconds >= minimum:
        step = min(step, seconds)
    return step, {"language": language} if language is not None else {}


def legacy_transcript(row, saved, valid, files, limit):
    status = {"completed": "done", "cancelled": "cancelled"}.get(row["status"], "error") if valid else "error"
    replicas = speech_segments({"segments": saved.get("turns"), "text": saved.get("text")})
    segments = [dict(start=start, end=end, speaker=speaker, text=text) for start, end, speaker, text in replicas]
    playback = next((file for file in files if file["mime"].startswith("audio/")), None)
    name = (playback["download_name"] if playback else None) or f"Расшифровка · {row['server']}"
    return {"name": transcript_name(name, limit), "state": status,
            "label": {"done": "готово", "cancelled": "отменено", "error": "ошибка"}[status],
            "segments": segments, "text": " ".join(s["text"] for s in segments),
            "speakers": len({s["speaker"] for s in segments if s["speaker"]}),
            "playback": playback["id"] if playback else None,
            "attachments": [(row["id"], row["user_id"], f["id"]) for f in files if playback is None or f["id"] != playback["id"]],
            "source": {"server_id": row["server_id"], "tool": row["tool"], "arguments": {}, "protected": True}}
