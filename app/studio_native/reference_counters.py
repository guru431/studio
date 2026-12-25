"""Группировка статистики и сводка ранних ходов."""
from datetime import datetime
import json


def _add(total: "int | None", value) -> "int | None":
    return total if not isinstance(value, int) else (total or 0) + value


def chat_stats(rows, projects, by, zone):
    groups = {}
    for row in rows:
        date = datetime.fromtimestamp(row["created"], zone).date()
        day = date.isoformat()
        model = row["model"] or ""
        project_id = row["project_id"] if row["project_id"] in projects else ""
        label = {"project": projects.get(project_id, "")} if by == "project" else {"model": model}
        group = groups.setdefault((day, project_id if by == "project" else model), {
            "date": day, **label, "answers": 0, "in": None, "out": None, "gen_ms": None})
        usage = json.loads(row["usage"]) if row["usage"] else {}
        group["answers"] += 1
        group["in"] = _add(group["in"], usage.get("in"))
        group["out"] = _add(group["out"], usage.get("out"))
        group["gen_ms"] = _add(group["gen_ms"], row["gen_ms"])
    ordered = sorted(groups.values(), key=lambda g: g[by])
    ordered.sort(key=lambda g: g["date"], reverse=True)
    out = {"days": ordered}
    return out


def prior_dialog(messages, attachments, source_fields, running):
    count, usage, tokens, sources = 0, {}, None, {}
    for m in messages:
        count += not m["unchosen"]
        if m["role"] != "assistant":
            continue
        if m["usage"] and m["status"] != "streaming":
            values = json.loads(m["usage"])
            for key in ("in", "out", "cached"):
                if isinstance(values.get(key), int):
                    usage[key] = usage.get(key, 0) + values[key]
            if isinstance(values.get("in"), int) and isinstance(values.get("out"), int):
                tokens = (tokens or 0) + values["in"] + values["out"]
        if m["tools"]:
            for step in json.loads(m["tools"]):
                if step.get("error") or step.get("refused") or step.get("waiting"):
                    continue
                fields = source_fields.get(step.get("kind"))
                if fields:
                    source = {k: step[k] for k in ("kind", *fields) if k in step}
                    sources[json.dumps(source)] = source
    names, scans = [], []
    for a in attachments:
        names.append(a["name"])
        if a["state"] in running:
            scans.append(a["id"])
    return {"count": count, "usage": usage, "tokens": tokens, "sources": list(sources.values()),
            "names": list(dict.fromkeys(names)), "scans": scans}
