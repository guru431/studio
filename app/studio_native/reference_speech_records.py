"""Представление очереди синтеза, история расшифровок и правки образцов."""
import json

from .reference_export import transcript_stamp
from .reference_speech import speech_turns


def speech_batch(source, order, render):
    rows = list(source)
    queued = next((r for r in rows if r["state"] == "queued"), None)
    positions = {}
    if queued is not None:
        positions = {sid: i for i, (sid,) in enumerate(order(queued["user_id"]), 1)}
    return [render(row, positions.get(row["id"])) for row in rows]


def speech_notice(failed, chat, state, pending):
    if state == "error":
        failed.add(chat)
    if pending:
        return None
    error = chat in failed
    failed.discard(chat)
    return error if state != "cancelled" else None


def speech_previous(row, kept):
    return json.dumps({k: row[k] for k in kept}, ensure_ascii=False) if row["media_id"] else None


def speech_chat_cursor(uid, before, ident, limit):
    where, args = "", [uid]
    if before is not None:
        where = " AND (chat_created < ? OR (chat_created = ? AND chat_id < ?))" if ident else " AND chat_created < ?"
        args.extend((before, before, ident) if ident else (before,))
    return where, (*args, limit)


def speech_release_models(options):
    return [name for name, option in options.items() if option.get("format") == "description"]


def speech_clip_limit(status, body, minimum):
    if status not in (200, 404):
        return False, None
    value = body.get("max_seconds") if status == 200 else None
    return True, value if type(value) is int and value >= minimum else None


def speech_group(segments, segment):
    rows, raw = speech_turns([(s.start, s.end, s.speaker, s.text) for s in segments])
    return [segment(*s) for s in rows], raw


def transcript_detail(job, now):
    if job.stage in ("распознаю", "жду карту"):
        part = f" · {job.part}" if job.part else ""
        seconds = max(0, int(now - job.stage_at))
        return f"{job.stage}{part} · {seconds // 60}:{seconds % 60:02d}"
    return job.stage


def transcript_stored(raw):
    try:
        saved = json.loads(raw or "{}")
        if isinstance(saved, dict):
            return saved, True
    except ValueError:
        pass
    return {}, False


def transcript_legacy_values(row, item):
    result = json.dumps({"segments": item["segments"]}, ensure_ascii=False)
    return (row["id"], row["user_id"], row["model"] or row["tool"], item["name"],
            item["playback"], item["speakers"] or None, item["state"], row["error"] or item["label"],
            row["created"], row["created"], item["text"], json.dumps(item["source"]), result)


def transcript_ready(row):
    return row["state"] == "done" and (row["result_media_id"] is not None or bool(row["legacy"]))


def transcript_stem(name):
    return name.rsplit(".", 1)[0]


def transcript_attachment(row, body, limit):
    head = f"Расшифровка «{row['name']}»" + (f" · {transcript_stamp(row['duration'])}" if row["duration"] else "")
    text = f"{head}\n\n{body}"
    if len(text) > limit:
        return None
    return transcript_stem(row["name"]) + ".txt", text


def transcript_attachment_view(ident, name, mid, text, tokens):
    return {"id": ident, "kind": "document", "name": name, "chars": len(text), "media_id": mid, "text": text,
            "tokens": tokens([{"role": "user", "content": text}])}


def voice_gateway(chosen, links):
    if chosen is None or chosen[0].kind != "srvllm":
        for link in links():
            if link.connection.kind == "srvllm" and link.models:
                return link.connection.id, link.models[0]
    return None, None


def voice_changes(plan, old, selected, new_id):
    changes = []
    for sid, text, mid, duration, created in plan:
        if sid in old:
            archive = old[sid] if old[sid]["media_id"] != mid else None
            changes.append((False, archive, (text, mid, duration, sid)))
        elif new_id is None or sid != new_id:
            changes.append((True, None, (sid, text, mid, duration, created)))
    active = plan[selected][1:4] if new_id is None or selected != 0 else None
    retired = old.keys() - {s[0] for s in plan}
    return changes, active, retired
