"""Эталон списка диалогов, сборки запроса, черновиков и ссылок в ответах ветки."""
import json

from .reference_chat import merge_content
from .reference_response import dialog_marks
from .reference_dialog_output import dialog_card


def dialog_list(rows, uid, inbox, alive):
    return {"items": [(dialog_card(row, row["project_id"] or inbox(row["user_id"])) | dialog_marks(row, alive)
                       if row["writable"] else
                       {key: row[key] for key in ("id", "title", "updated", "project_id")} | {"readonly": True}
                       | ({"can_reclaim": True} if row["user_id"] == uid else {}))
                      | {"last_message_at": row["last_message_at"]} for row in rows]}


def message_parts(row, atts, views, task, file_step, attachment_view, card):
    live = None
    if task:
        reasoning, seconds = task.thought_out()
        live = {"content": task.content, "reasoning": reasoning, "reasoning_sec": seconds,
                "ocr": task.scan_state, "wait": task.waited(), "recovery": task.recovery,
                "turn_tokens": task.reported_tokens,
                "card": card("chat", row["id"]) if task.card_wait is not None else None}
    steps = task.steps if task else json.loads(row["tools"] or "[]")
    if file_step:
        steps = [file_step(s) for s in steps]
    attachments = [views[a["id"]] if views is not None else attachment_view(a) for a in atts]
    return attachments, steps, live


def append_user(messages, content):
    if messages and messages[-1]["role"] == "user":
        messages[-1]["content"] = merge_content(messages[-1]["content"], content)
    else:
        messages.append({"role": "user", "content": content})


def pending_scans(atts, rows, removed):
    return [a["id"] for a in atts if a["kind"] == "document"] + [row["id"] for row in rows if row["id"] not in removed]


def pending_table(attachments, maximum):
    return any(a["name"].lower().endswith((".csv", ".tsv")) and a["kind"] == "document" and not a["cleaner_used"]
               and a["source_transcript_id"] is None and 0 < a["chars"] <= maximum for a in attachments)


def draft_files(rows, expected):
    if expected is not None and expected != [a["id"] for a in rows]:
        return None
    return [a["id"] for a in rows if a["kind"] == "document" and a["text"] is None]


def fork_references(rows, ids, attachments):
    updates = []
    for message in rows:
        if not attachments or not message["tools"]:
            continue
        steps = json.loads(message["tools"])
        changed = False
        for step in steps:
            if not isinstance(step, dict) or step.get("kind") != "knowledge":
                continue
            for hit in step.get("hits") or []:
                ref = hit.get("id", "").split(":") if isinstance(hit, dict) else []
                if len(ref) == 3 and ref[0] == "attachment" and ref[1] in attachments:
                    hit["id"] = f"attachment:{attachments[ref[1]]}:{ref[2]}"
                    changed = True
        if changed:
            updates.append((json.dumps(steps, ensure_ascii=False), ids[message["id"]]))
    return updates


def turn_signature(body):
    fields = [body.text, body.attachment_ids, body.regenerate]
    if body.edit is not None:
        fields += [body.edit.id, body.edit.last_id]
        if body.edit.remove_attachment_ids:
            fields.append(body.edit.remove_attachment_ids)
    if body.skill_id is not None or body.skill_keep:
        fields.append([body.skill_id, body.skill_keep])
    return json.dumps(fields, ensure_ascii=False, separators=(",", ":"))


def turn_check(body, attachments, saved, maximum):
    if (not body.regenerate and not body.text.strip() and not attachments and not saved
            and body.skill_id is None and not body.skill_keep):
        return "empty"
    if len(attachments) + len(saved) > maximum:
        return "attachments"


def dialog_diff(name, revisions, texts):
    if not texts or None in texts:
        return {"change": None, "revisions": revisions}
    return {"revisions": revisions, "change": {"path": name, "before": texts[0] if len(texts) == 2 else "",
                                              "after": texts[-1], "whole": True}}


def observed_ratio(chars, usage, minimum, bounds):
    tokens = usage.get("in")
    if tokens is None or tokens < minimum or chars <= 0:
        return None
    ratio = chars / tokens
    if bounds[0] <= ratio <= bounds[1]:
        return ratio


def usage_budget(tokens, used):
    return {"tokens": tokens, "used": used, "reached": tokens > 0 and (used or 0) >= tokens}
