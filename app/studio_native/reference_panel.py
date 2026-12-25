"""Подписи, статусы и адреса заданий."""


def history_job(section, row, detail, states, cancel, models, speech):
    finished = row["finished"]
    state = states.get(row["state"], "running") if finished is not None else "running"
    if section == "photo":
        kind = "Правка" if row["kind"] == "edit" else "Картинка"
        title = f"{kind} · {models.get(row['model'], row['model'])}"
    elif section == "video":
        title = f"Ролик · {row['seconds']} с"
    elif section == "transcribe":
        title = f"Расшифровка «{row['name']}»"
    elif section == "translate":
        title = f"Перевод «{row['name']}»"
    elif section == "ocr":
        title = f"PDF со слоем «{row['name']}»" if row["layer_prior"] else f"Распознавание «{row['name']}»"
    elif section == "speech":
        title = f"Озвучка · {speech}"
    else:
        raise ValueError("section")
    out = {"section": section, "id": row["id"], "state": state, "title": title, "detail": detail,
           "started": row["created"], "finished": finished, "href": f"{section}?id={row['id']}"}
    if finished is None:
        out["cancel"] = cancel.format(row["id"])
        if section == "speech" and row["chat_id"]:
            out["cancel"] = f"/api/speeches/chats/{row['chat_id']}/cancel"
    if section == "video":
        out["progress"] = row["progress"]
    return out


def chat_job(row, answer, writing):
    out = {"section": "chat", "id": row["id"], "title": f"Ответ · {row['title'] or 'новый диалог'}",
           "started": row["created"]}
    if answer is None:
        out.update(state="running", finished=None, detail="пишет ответ" if writing else "жду ответ модели",
                   href=f"chat/{row['chat_id']}", cancel=f"/api/chats/{row['chat_id']}/stop")
    else:
        out.update(state=answer[3], finished=answer[2], detail="", href=f"chat/{answer[1]}")
    return out


def media_job(id, job, info, finished, states, ttl):
    kind = job["kind"].removeprefix("doctor-")
    item = {"section": "media", "id": id, "state": states.get(info["state"], "running"),
            "title": "Медиа", "detail": "Загрузка" if kind == "download" else "Обработка",
            "started": job["created"], "finished": finished, "href": f"media/{kind}?id={id}",
            "progress": info.get("progress")}
    if finished:
        item["expires"] = finished + ttl
    else:
        item["cancel"] = f"/api/media-workbench/jobs/{id}"
    return item
