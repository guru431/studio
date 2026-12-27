"""Согласование параметров канала, карточки и наблюдатели."""


def bridge_runtime(frame, result, engines):
    models, efforts = result["models"], result["efforts"]
    if result.get("platform") == "android":
        if (not result.get("android_v1") or frame.get("studio_runtime") != "android"
                or not result.get("studio") or not result.get("agent_version") or not result["has_pin"]
                or not result.get("pin_timeout") or not result.get("passive_requests")
                or result.get("claude_installed") is not False or models or efforts or result["projects_root"]
                or any(result.get(key) for key in ("project_sharing", "project_mirror", "terminal", "worktrees",
                                                    "agent_update", "codex", "deepseek", *engines))
                or result.get("desktop_touch") and not result.get("desktop")):
            raise ValueError("hello")
        result["studio_runtime"] = "android"
    elif ("studio_runtime" in frame or result.get("android_v1") or result.get("desktop_touch")
          or result.get("android_system")):
        raise ValueError("hello")
    return result


def turn_answers(value, maximum, length):
    if value is not None:
        if len(value) > maximum:
            raise ValueError("answers")
        for key, answer in value.items():
            parts = answer if isinstance(answer, list) else [answer]
            if (len(key) > length or len(parts) > 100
                    or sum(map(len, parts)) > length):
                raise ValueError("answers")
    return value


def attachment_error(counts, images, attachments):
    if images > counts["images"]:
        return f"можно прикрепить до {counts['images']} изображений"
    if images + attachments > counts["attachments"]:
        return f"можно прикрепить до {counts['attachments']} файлов"


def completion_notice(item, held, question):
    status = item["status"]
    if question:
        event = {"k": "ask", "kind": status, "request_id": item.get("request_id")}
        if held is not None:
            held.pop("check", None)
        notify = item.get("known") is not True
        if not notify and held is not None and held["request_id"] in (None, event["request_id"]):
            return None, False
    else:
        event = {"k": "done", "status": status}
        notify = True
    return {"project": item["project"], "chat": item["chat"], "project_name": item.get("project_name"),
            "e": event}, notify


def reminder_due(card, intervals, muted, now, maximum):
    due = set()
    for digest, interval in intervals.items():
        times, last = card["sent"].get(digest, (0, card["at"]))
        if interval and times < maximum and digest not in muted and now - max(last, card["seen"]) >= interval:
            due.add(digest)
            card["sent"][digest] = (times + 1, now)
    return due


def watching_chat(queues, user_id, project):
    return any((user_id is None or q.user_id == user_id) and (project is None or q.project in (None, project)) for q in queues)


def chat_windows(queues, project, limit):
    return sorted({q.window for q in queues if q.window and q.project == project})[:limit]
