"""Правки моделей, сопоставление подключений и сохранение разделов прежних выпусков."""
import json

from .reference_section_links import model_local


def connection_key_change(conn, row, address):
    if row is None or row["user_id"] != conn.owner_id:
        return "deleted"
    if (row["kind"] != conn.kind or bool(row["cleaner"]) != conn.cleaner or bool(row["s06"]) != conn.s06
            or bool(row["via_cleaner"]) != conn.via_cleaner or address(row["base_url"]) != address(conn.base_url)):
        return "changed"


def connection_reachable(reachable, chosen, sections, kept, server_only):
    return reachable or not (set(chosen) - (sections if kept else set())) & server_only


def linked_sections(rows, sections):
    linked = {r["section"] for r in rows}
    return [s for s in sections if s in linked]


def adopt_links(uid, section, connections, rows, kinds):
    by_id = {c.id: c for c in connections}
    result = []
    for row in rows:
        conn = by_id.get(row["connection_id"])
        if conn is not None and conn.proxied and section in kinds[conn.kind]:
            result.append(("INSERT OR IGNORE INTO section_links(user_id, section, connection_id, models, created)"
                           " VALUES (?, ?, ?, ?, ?)", (uid, section, conn.id, row["models"], row["created"])))
    return result


def legacy_links(rows, legacy):
    groups = {}
    for cid, section in rows:
        linked = groups.setdefault(cid, set())
        if section in legacy:
            linked.add(section)
    return [(json.dumps(sorted(groups[cid])), cid) for cid in sorted(groups)]


def edit_model(conn, section, model, fields, limit, admin, external):
    all_options = dict(conn.model_options)
    section_options = dict(all_options.get(section, {}))
    previous = section_options.get(model, {})
    option = fields or {}
    if option.get("route") and (section != "speech" or conn.kind != "srvllm" or not option["route"].startswith("/speech/")):
        raise ValueError("путь озвучки должен начинаться с /speech/")
    if not admin and (
        option.get("local") != previous.get("local") or option.get("transcript") != previous.get("transcript")
        or (section in ("chat", "translate") and model_local(conn, model, section)
            and option.get("api_id") != previous.get("api_id"))
    ):
        raise ValueError("только администратор может менять доверенные параметры модели", 403)
    if fields is None:
        section_options.pop(model, None)
    else:
        if model not in section_options and len(section_options) >= limit:
            raise ValueError(f"настроено больше {limit} моделей")
        if option.get("transcript") and (not conn.proxied or external(conn)):
            raise ValueError("передача расшифровки доступна только внутреннему подключению через сервер")
        section_options[model] = option
    all_options[section] = section_options
    return all_options
