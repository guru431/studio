"""Эталон страниц диалога, вложений, сжатия и продолжения хода."""


def conversation_title(text, limit):
    lines = text.strip().splitlines()
    return (lines[0].strip()[:limit].rstrip() or None) if lines else None


def edited_files(original, removed):
    if removed.issubset(a["id"] for a in original):
        return [a for a in original if a["id"] not in removed]


def conversation_page(rows, limit, since):
    result, count = [], 0
    rows = iter(rows)
    for row in rows:
        result.append(row)
        if not row["unchosen"]:
            count += 1
        if row["id"] == since:
            since = None
        if row["role"] == "user" and count >= limit and since is None:
            if next(rows, None) is not None:
                return result[::-1], row["id"]
            break
    return result[::-1], None


def scan_groups(rows, running):
    scans, rescan = {}, set()
    for scan in rows:
        if scan["state"] in running:
            scans.setdefault(scan["attachment_id"], []).append(scan["id"])
        elif scan["unread"]:
            rescan.add(scan["attachment_id"])
    return scans, rescan - set(scans)


def attachment_view(a, pending, rescan, excerpts, exists):
    out = {"id": a["id"], "kind": a["kind"], "name": a["name"], "media_id": a["media_id"], "chars": a["chars"]}
    if a["kind"] == "document" and a["text"] is None and pending:
        out["ocr"] = {"id": pending[0]}
    if rescan:
        out["rescan"] = True
    if excerpts:
        out["excerpts"] = True
    if a["source_transcript_id"] is not None:
        out["source"] = {"transcript_id": a["source_transcript_id"], "exists": exists}
    return out


def attachment_views(rows, scans, sources, rescan, excerpts, protected, preview_kind):
    views = {}
    for a in rows:
        aid = a["id"]
        view = attachment_view(a, scans.get(aid, []), aid in rescan, aid in excerpts, a["source_transcript_id"] in sources)
        if a["message_role"] == "assistant" and a["mime"]:
            if a["artifact_name"]:
                view["saved_to_project"] = True
            kind = preview_kind(a["name"], a["mime"])
            if kind and not (kind in ("html", "svg") and protected):
                view["preview_kind"] = kind
        views[aid] = view
    return views


def summary_boundary(request, end, ratio, target, overhead, skill_of):
    from .reference import estimate_tokens
    boundary = None
    remaining = estimate_tokens(request[end:], ratio)
    for i in range(end, 1, -1):
        cost = remaining + overhead
        if cost > target:
            break
        if request[i]["role"] == "user":
            skill = skill_of(i)
            skill_cost = estimate_tokens([{"content": skill[1]}], ratio) if skill is not None else 0
            if cost + skill_cost <= target:
                boundary = i
        remaining += estimate_tokens([request[i - 1]], ratio)
    return boundary


def summary_candidate(text, previous, chunk, limit):
    candidate = text.strip()
    if not candidate:
        return None
    if len(candidate) < len(previous) and chunk.rstrip().endswith("\n\nassistant: " + candidate):
        return ""
    return candidate[:limit]


def resumed_calls(resume, available):
    names = {(session.sid, tool): name for name, (session, tool, _, _) in available.items()}
    calls = []
    for raw in [resume["call"], *resume["rest"]]:
        name = raw["name"]
        target = resume["targets"].get(name)
        gone = None
        if target is not None:
            found = names.get((target[0], target[1]))
            if found is None:
                gone = (target[2], target[1])
            else:
                name = found
        calls.append((raw["id"], name, raw["arguments"], gone))
    return calls


def tool_message(calls, text, count, args_of):
    for n, c in enumerate(calls):
        c.id = c.id or f"call_{count}_{n}"
    return {"role": "assistant", "content": text or None, "tool_calls": [
        {"id": c.id, "type": "function",
         "function": {"name": c.name, "arguments": c.arguments if args_of(c.arguments) is not None else "{}"}}
        for c in calls]}


def memory_entry(text, maximum):
    text = " ".join(text.split())
    return text if 1 <= len(text) <= maximum else None


def memory_target(ids, handle):
    handle = handle.strip().lower() if isinstance(handle, str) else ""
    if handle.startswith("[") and handle.endswith("]"):
        handle = handle[1:-1].strip()
    found = [item_id for item_id in ids if item_id.startswith(handle)] if len(handle) >= 6 else []
    return found[0] if len(found) == 1 else None


def knowledge_arguments(args, limit):
    query, ids = args.get("query"), args.get("kb_ids")
    if (not isinstance(query, str) or not query.strip() or len(query) > limit
            or (ids is not None and (not isinstance(ids, list) or len(ids) > 16
                                     or any(not isinstance(i, str) for i in ids)))):
        return None
    return query.strip(), ids, bool(set(args) - {"query", "kb_ids"})
