"""Эталон выгрузки. Доступ, отбор записей и чтение базы остаются в takeout."""
import json


def _maybe_json(text):
    try:
        return json.loads(text) if isinstance(text, str) else text
    except ValueError:
        return text


def _pick(row, *keys) -> dict:
    return {k: row[k] for k in keys}


def takeout_settings(user, data, memory):
    return {
        "profile": {"login": user["login"], "name": user["name"], "theme": user["theme"],
                    "views": _maybe_json(user["views"]), "screen_lock": bool(user["screen_lock"])},
        "connections": [_pick(r, "id", "name", "kind", "base_url") for r in data["connections"]],
        "sections": {
            "links": [_pick(r, "section", "connection_id") | {"models": _maybe_json(r["models"])}
                      for r in data["links"]],
            "defaults": [_pick(r, "section", "connection_id", "model") for r in data["defaults"]],
        },
        "presets": [{k: _maybe_json(r[k]) if k == "params" else r[k] for k in r.keys() if k != "user_id"}
                    for r in data["presets"]],
        "roles": [{k: r[k] for k in r.keys() if k != "user_id"} for r in data["roles"]],
        "skills": [{k: r[k] for k in r.keys() if k != "user_id"} for r in data["skills"]],
        "memory_on": bool(user["memory_on"]),
        "memory": memory,
        "translate": {"tone": user["translate_tone"],
                      "glossary": [_pick(r, "term", "translation") for r in data["glossary"]]},
    }


def takeout_chat(chat, files, attached, messages, media):
    meta = {key: chat[key] for key in ("id", "title", "model", "created", "updated", "project_id")}
    if chat["protected_used"]:                             # сработал защищённый источник — только сведения диалога
        return {**meta, "protected": True, "messages": [], "media": []}
    attachments: dict[str, list] = {}
    for a in attached:
        attachments.setdefault(a["message_id"], []).append(
            {"id": a["id"], "kind": a["kind"], "name": a["name"], "chars": a["chars"], "text": a["text"],
             "file": files.get(a["media_id"])})
    messages = [{"id": m["id"], "role": m["role"], "content": m["content"], "status": m["status"], "model": m["model"],
                 "created": m["created"], "attachments": attachments.get(m["id"], []),
                 "tools": _maybe_json(m["tools"] or "[]"),                 # шаги «Интернета» целиком
                 "reasoning": m["reasoning"], "reasoning_sec": m["reasoning_sec"],
                 "todo": _maybe_json(m["todo"]),                            # план ответа (todo_write)
                 "skill": _maybe_json(m["skill"])}                          # навык; его текст — в начале content
                for m in messages]
    chat_media = [{"id": r["id"], "name": r["name"], "mime": r["mime"], "size": r["size"], "created": r["created"],
                   "file": files.get(r["media_id"])} for r in media]
    return {**meta, "messages": messages, "media": chat_media}


def takeout_images(rows, files):
    return [_pick(r, "id", "kind", "model", "prompt", "size", "seed", "strength", "state", "detail", "created",
                  "finished")
            | {"chain": chain, "file": files.get(r["media_id"]),
               "source_file": files.get(r["source_media_id"]), "mask_file": files.get(r["mask_media_id"])}
            for r, chain in rows]


def takeout_videos(rows, files):
    return [_pick(r, "id", "model", "prompt", "prompt_source", "seconds", "quality", "smooth", "seed", "state", "progress",
                  "detail", "created", "finished")
            | {"chain": chain, "file": files.get(r["media_id"]),
               "source_file": files.get(r["source_media_id"])}
            for r, chain in rows]


def takeout_transcripts(rows, files, related):
    extra = {}
    for row in related:
        if (file := files.get(row["media_id"])) is not None:
            extra.setdefault(row["transcript_id"], []).append({"name": row["download_name"], "file": file})
    return [_pick(r, "id", "model", "name", "duration", "speakers", "state", "detail", "created", "finished")
            | {"file": files.get(r["source_media_id"]), "listen_file": files.get(r["listen_media_id"]),
               "result_file": files.get(r["result_media_id"]),
                "edits": _maybe_json(r["edits"]), "files": extra.get(r["id"], [])}
            | ({"result": json.loads(r["legacy_result"])} if r["legacy_result"] is not None else {})
            for r in rows]


def takeout_scans(rows, files, related):
    pages: dict[str, list] = {}
    for p in related:
        pages.setdefault(p["scan_id"], []).append(_pick(p, "n", "state", "text", "recognized", "detail")
                                                  | {"file": files.get(p["media_id"])})
    return [_pick(r, "id", "model", "name", "origin", "state", "detail", "created", "finished")
            | {"file": files.get(r["source_media_id"]), "pages": pages.get(r["id"], [])}
            for r in rows]


def takeout_speeches(rows, files):
    return [_pick(r, "id", "chat_id", "chat_created", "model", "voice", "voice_name", "text", "duration",
                  "state", "detail", "created", "finished")
            | {"file": files.get(r["media_id"])} for r in rows]


def takeout_voices(rows, files, related):
    samples: dict[str, list] = {}
    for sample in related:
        samples.setdefault(sample["voice_id"], []).append(
            _pick(sample, "id", "ref_text", "duration", "created") | {"file": files.get(sample["media_id"])})
    return [_pick(r, "id", "name", "ref_text", "duration", "created") | {"file": files.get(r["media_id"])}
            | {"samples": samples.get(r["id"], [])}
            for r in rows]


def takeout_translations(rows, files, related):
    parts: dict[str, list] = {}
    for p in related:
        part = (_pick(p, "n", "source", "text", "state", "detail") | {"box": _maybe_json(p["box"])} if p["photo"]
                else _pick(p, "n", "state", "detail"))
        parts.setdefault(p["translation_id"], []).append(part)
    return [_pick(r, "id", "kind", "model", "name", "source_lang", "target_lang", "detected_lang", "result_lang",
                  "source", "text", "state", "detail", "created", "finished")
            | {"file": files.get(r["source_media_id"]), "parts": parts.get(r["id"], [])}
            for r in rows]


def takeout_knowledge(rows, documents, chunks, overlap):
    bases = {row["id"]: _pick(row, "id", "name", "created") | {"documents": []} for row in rows}
    if not bases:
        return []
    docs = {}
    for row in documents:
        doc = docs[row["id"]] = _pick(row, "id", "name", "chars", "state", "created") | {"chunks": [], "original": False}
        bases[row["kb_id"]]["documents"].append(doc)
    for row in chunks:
        docs[row["doc_id"]]["chunks"].append(_pick(row, "n", "text"))
    for doc in docs.values():
        pieces = doc["chunks"]
        length = sum(len(part["text"]) for part in pieces) - max(0, len(pieces) - 1) * overlap
        doc["extraction"] = ("unavailable" if not pieces else "complete" if length == doc["chars"]
                             and all(part["n"] == n for n, part in enumerate(pieces, 1)) else "partial")
    return list(bases.values())


def takeout_code_chats(rows):
    """Отметки студии о чатах Claude Code — без текста: он на компьютере."""
    return [_pick(r, "agent_id", "project", "session_id", "state", "created", "updated", "engine") for r in rows]


def takeout_agent_events(rows):
    """История подключений компьютеров (с именем компьютера на момент события); ключа устройства тут нет."""
    return [_pick(r, "id", "created", "kind", "agent_id", "agent_name", "device", "ip") for r in rows]


def takeout_security_events(rows):
    """Журнал безопасности учётки (security_log.py): входы, отпирания, сессии, ссылки — без секретов."""
    return [_pick(r, "id", "created", "kind", "detail", "device", "session", "ip", "count", "first") for r in rows]
