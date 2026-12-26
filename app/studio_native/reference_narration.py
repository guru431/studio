"""Карточки голосов, план очереди озвучки и реплики видеодорожки."""
import json
import re
import unicodedata

from .reference_activity import speech_view
from .reference_speech import speech_parts, voiced_pcm


def voice_card(row, with_text=False):
    out = {"id": row["id"], "name": row["name"], "duration": row["duration"], "created": row["created"],
           "sample_count": row["sample_count"]}
    if with_text:
        out["text"] = row["ref_text"]
    return out


def voice_catalog(rows):
    ordered = sorted(rows, key=lambda r: unicodedata.normalize("NFC", r["name"]).casefold().replace("ё", "е"))
    return {"items": [voice_card(r) for r in ordered]}


def voice_details(row, samples, revision):
    return voice_card(row, with_text=True) | {"revision": revision, "samples": [
        {"id": s["id"], "media_id": s["media_id"], "text": s["ref_text"], "duration": s["duration"], "created": s["created"],
         "active": s["media_id"] == row["media_id"]}
        for s in samples]}


def voice_first(rows):
    first = min(rows, key=lambda r: (r["name"].casefold(), r["id"]))
    return first["id"], first["name"]


def voice_default(presets, last, no_default, fallback):
    if presets:
        voice = last["voice"] if last is not None and last["voice"] in presets else next(iter(presets))
        return voice, presets[voice]
    if last is not None:
        return last["voice"], last["voice"]
    return None if no_default else (fallback, fallback)


def speech_service_voice(presets, voice):
    if presets:
        if voice not in presets:
            raise ValueError("Выберите голос")
        return presets[voice]
    if not voice:
        raise ValueError("назовите голос сервиса")
    return voice


def speech_card(row, job, position, queued, waiting):
    working = job is not None and row["state"] == "working"
    stage = job.stage if working else row["detail"]
    if row["state"] == "queued":
        stage = f"{queued} · {position}" if position else waiting(row)
    return speech_view(row, stage, job.ready if working else 0)


def speech_outcome(row, state_, detail, now, extra, kept_note):
    cols, dropped = {"state": state_, "detail": detail, "finished": now, **extra}, None
    if row is not None and row["previous"] is not None:
        if state_ == "done":
            dropped = row["previous_media_id"]
        else:
            cols = json.loads(row["previous"]) | {"media_id": row["previous_media_id"]}
            cols.setdefault("mcp_source", None)
            if state_ == "error":
                cols |= {"state": "error", "detail": f"{detail} — {kept_note}", "finished": now}
        cols |= {"previous": None, "previous_media_id": None}
    return cols, dropped


def speech_capacity(tool, maximum):
    cap = tool["schema"].get("properties", {}).get("text", {}).get("maxLength")
    return min(cap, maximum) if type(cap) is int and cap > 0 else maximum


def speech_options(source, language, voice):
    values = source["arguments"].copy()
    if language is not None:
        values["language"] = language
    if source.get("voice_id"):
        values.pop("voice", None)
    elif voice:
        values["voice"] = voice
    return values


def speech_input(raw, limit):
    text = unicodedata.normalize("NFC", raw).strip()
    return text if 0 < len(text) <= limit else None


def speech_queue(text, limit, remote, chat, now, step, new_id):
    if remote and len(text) > 256 * limit:
        return None
    pieces = speech_parts(text, limit) if len(text) > limit else [text]
    if len(pieces) > 256:
        return None
    chat_id, chat_created = (chat["chat_id"], chat["chat_created"]) if chat else (None, now)
    plan = []
    for n, piece in enumerate(pieces):
        sid = new_id()
        chat_id = chat_id or sid
        plan.append((sid, piece, now + n * step, chat_id, chat_created))
    return plan


def speech_filename(text, limit):
    head = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "", " ".join(text.split()))[:limit].strip(" .")
    return f"{head or 'speech'}.mp3"


def speech_ready(rows):
    return [r["media_id"] for r in rows if r["state"] == "done" and r["media_id"]]


def asr_tool_seconds(tool):
    meta = tool.get("_meta") if isinstance(tool, dict) else None
    raw = meta.get("studio/limits") if isinstance(meta, dict) else None
    seconds = raw.get("max_seconds") if isinstance(raw, dict) else None
    return seconds if type(seconds) is int and seconds > 0 else None


def asr_language(value, languages):
    if value in (None, "", "auto"):
        return None
    if value not in languages:
        raise ValueError(value)
    return value


def dub_batches(cues):
    return [[text for _, _, text in cues[start:start+6]] for start in range(0, len(cues), 6)]


def dub_compact(text, compact):
    if 0 < len(compact.strip()) < len(text):
        return " ".join(compact.split()).replace("-->", "→")
    return text


def dub_audible(width, channels, rate, frames, seconds, read):
    if width != 2 or channels != 1 or not 0.75 * seconds <= frames/rate <= seconds*1.15:
        return False
    blocks = voiced = 0
    while raw := read(rate//4):
        blocks += 1
        if voiced_pcm(raw):
            voiced += 1
    return blocks > 0 and voiced >= blocks*0.1
