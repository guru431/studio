"""Опись прикреплённых файлов для сверки снимков."""
import hashlib


def share_inventory(snapshot):
    attachments = []
    item = snapshot.get("item") or {}
    messages = snapshot.get("messages") or []
    for group in [item, *messages]:
        for name in group.get("files") or []:
            if isinstance(name, str):
                attachments.append({"name": name, "file": ""})
        for image in group.get("images") or []:
            if isinstance(image, dict):
                digest = hashlib.sha256(image["data"].encode()).hexdigest() if image.get("data") else ""
                attachments.append({"name": image.get("name") or "image", "file": digest})
        for entry in group.get("attachments") or []:
            attachments.append({"name": entry.get("name", ""), "file": entry.get("file", "")})
    for file in [item.get("file"), *(record.get("file") for record in item.get("records", []))]:
        if isinstance(file, dict):
            attachments.append({"name": file.get("name", ""), "file": file.get("file", "")})
    return {**({"segments": len(item["segments"])} if "segments" in item else {}),
            "files": attachments, "reasoning": any(m.get("reasoning") for m in messages),
            "source": bool(item.get("attachments")), "messages": len(messages) if not item else 0}
