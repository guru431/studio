"""Эталон формирования ответа чата, перечней файлов, архива и печати."""
import html
import json
import re

from .reference_chat import edit_content
from .reference_mcp import clean_instructions
from .reference_selection import html_block


def system_text(date, profile, role, context, memory, labels, limits):
    role_head, project_head, note, cut = labels
    max_profile, max_name, max_role, max_project = limits
    pieces = [date]
    if profile:
        pieces.append(profile[:max_profile])
    if role is not None:
        name = clean_instructions(role["name"], max_name, cut)
        pieces.append(role_head.format(name) + "\n" + clean_instructions(role["text"], max_role, cut))
    if context:
        pieces.append(project_head + clean_instructions(context, max_project, cut))
    if memory:
        pieces.append(memory)
    if note:
        pieces.append(note)
    return "\n\n".join(pieces)


def attachment_groups(rows):
    groups = {}
    for row in rows:
        groups.setdefault(row["message_id"], []).append(row)
    return groups


def dialog_card(row, project):
    return {"id": row["id"], "title": row["title"], "connection_id": row["connection_id"], "model": row["model"],
            "updated": row["updated"], "protected": bool(row["protected_used"]), "mcp_model_sid": row["mcp_model_sid"],
            "pinned": bool(row["pinned"]), "project_id": project}


def knowledge_step(hits):
    if hits:
        return {"kind": "knowledge", "auto": True, "found": len(hits),
                "sources": list(dict.fromkeys(h["doc"] for h in hits)), "hits": hits, "text": ""}


def knowledge_prefix(messages, block):
    if block and messages and messages[-1]["role"] == "user":
        messages[-1]["content"] = edit_content(messages[-1]["content"], block, True)
    return messages


def model_windows(items):
    return {m["id"]: m["context_length"] for m in reversed(items) if "context_length" in m}


def request_size(payload):
    from .reference import message_size
    chars, _, plain = message_size(payload.get("messages") or [])
    if not plain:
        return None
    if payload.get("tools"):
        chars += len(json.dumps(payload["tools"], ensure_ascii=False))
    return chars


def print_chat(parts, css, render):
    body = "".join(render(text) if kind == "md" else
                   '<div class="chat-export-plain">' + html.escape(re.sub(r"\r\n?", "\n", text)).replace("\n", "&#10;")
                   + "</div>\n" for kind, text in parts)
    return html_block("<style>" + css + "</style>" + body)


def print_file(text, css, markdown, render):
    body = render(text) if markdown else f"<pre><code>{html.escape(text)}</code></pre>"
    return html_block(f'<style>{css}</style><div class="chat-export">{body}</div>')


def export_stem(title):
    return re.sub(r'[<>:"/\\|?*\x00-\x1f\x7f]', "_", title).strip(" .")[:100]


def chat_archive_results(messages, resolve):
    local, results, copied = [], [], set()
    for row in messages:
        try:
            steps = json.loads(row["tools"] or "[]")
        except ValueError:
            continue
        for step in steps if isinstance(steps, list) else ():
            files = step.get("files") if isinstance(step, dict) else None
            for entry in files if isinstance(files, list) else ():
                if not isinstance(entry, dict):
                    continue
                mid = entry.get("local_media")
                if mid in copied:
                    continue
                file = resolve(mid) if mid else None
                if file is not None:
                    local.append(file)
                    copied.add(mid)
                else:
                    results.append((entry.get("name"), step.get("sid"), step.get("stamp"), entry.get("aid"), entry.get("mime")))
    return local, results


def project_entries(pid, rows, totals, results_folder, chat, preview_kind):
    entries = []
    for row in rows:
        ident = row["id"]
        if not chat and row["media_id"] is None:
            entries.append({"id": ident, "name": row["name"], "dir": True, "created": row["created"],
                            "mtime": row["mtime"], **totals[ident]})
            if ident == results_folder:
                entries[-1]["chat_results"] = True
            continue
        name = row["download_name"] if chat else row["name"]
        if chat:
            ident = f"chat-{ident}"
        kind = preview_kind(name, row["mime"])
        source = f"/api/chat-projects/{pid}/files/content/{ident}"
        preview = f"/api/chat-projects/{pid}/files/preview/{ident}" if kind in ("pdf", "text", "html", "svg", "office") else source
        entries.append({"id": ident, "name": name, "dir": False, "size": row["size"], "from_chat": chat,
                        "created": row["created"], "mtime": None if chat else row["mtime"],
                        "download": source + "?download=1", "preview": {"url": preview, "kind": kind} if kind else None})
        if not chat and row["expires_at"]:
            entries[-1].update(expires_at=row["expires_at"], ttl_days=row["ttl_days"])
    return entries
