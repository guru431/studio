"""История сканов, переводов, расшифровок и озвучки."""


def _fields(row, keys):
    return {key: row[key] for key in keys.split()}


def scan_view(row, detail):
    return {**_fields(row, "id name state connection_id model pages done_pages failed_pages origin created finished"),
            "detail": detail}


def can_continue(row):
    return row["state"] in ("error", "cancelled") and bool(row["has_source"]) and row["done_parts"] < row["parts"]


def translation_view(row, detail, heads, done):
    return {**_fields(row, "id kind name state model source_lang target_lang detected_lang result_lang parts "
                      "done_parts created finished scan_id"),
            "detail": detail, "source_head": heads[0], "text_head": heads[1], "can_continue": can_continue(row),
            "scan_shared": bool(row["scan_shared"]), **({"layout": True} if row["has_layout"] else {}),
            "scan_owned": row["scan_id"] is not None and row["source_media_id"] is not None,
            "notice": row["detail"] if row["state"] == "done" and row["detail"] != done else None,
            **({"mcp_share_blocked": True} if row["mcp_share_blocked"] else {})}


def transcript_view(row, detail, edits, label):
    count = edits["speaker_count"]
    names = edits["names"]
    if count is None:
        count = row["speakers"]
        if count and names:
            count = len({names.get(key, key) for key in (label.format(n) for n in range(1, count + 1))})
    return {**_fields(row, "id name state model connection_id duration source_media_id created finished "
                      "listen_media_id language"), "detail": detail, "speakers": count, "names": names,
            "edited": any(edits[key] for key in ("texts", "names", "speakers"))}


def speech_view(row, detail, ready):
    return {**_fields(row, "id chat_id voice_name connection_id language text voice model state media_id "
                      "duration created finished"), "detail": detail, "parts": ready}


def speech_summary(row, items, terminal, full):
    current = next((i for i in items if i["state"] not in terminal), items[-1])
    summary = {"id": row["chat_id"], "created": row["chat_created"], "text": items[0]["text"],
               "voice_name": items[0]["voice_name"] or items[0]["voice"], "media_id": items[0]["media_id"],
               "state": current["state"], "detail": current["detail"],
               "revision": [(i["id"], i["state"], i["detail"], i["media_id"], i["parts"], i["finished"]) for i in items]}
    if full:
        summary["items"] = items
    return summary
