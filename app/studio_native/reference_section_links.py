"""Подключения раздела, параметры доступных моделей и умолчания."""
import json

from .reference_sections import section_fields, section_caps
from .reference_tool_models import model_api_id


def section_links(rows, connections, section, link):
    by_id = {c.id: c for c in connections}
    return [link(section, by_id[r["connection_id"]], tuple(json.loads(r["models"])))
            for r in rows if r["connection_id"] in by_id]


def model_local(conn, model, section):
    if not conn.proxied:
        return False
    current = conn.model_options.get(section, {})
    chat = conn.model_options.get("chat", {})
    own = current.get(model, {})
    if "local" in own:
        return own["local"]
    if section == "translate" and model_api_id(current, model) == model_api_id(chat, model):
        return chat.get(model, {}).get("local", conn.local_models)
    return conn.local_models


def transcript_choices(conn, models, spark):
    options = conn.model_options.get("chat", {})
    return [model for model in models if options.get(model, {}).get("transcript", spark or model_local(conn, model, "chat"))]


def accepted_sections(sections, kinds, routed, cleaner):
    return [s for s in sections if s in kinds and (not routed or s in cleaner)]


def section_denial(conn, section, accepts, names, server):
    if section not in accepts:
        if conn.cleaner:
            return ("kind", "Cleaner поддерживает чат и перевод")
        if conn.routed:
            return ("kind", "через Cleaner работают чат и перевод")
        if conn.s06:
            return ("kind", "шлюз s06 поддерживает чат, перевод, расшифровку, сканы и голосовой ввод")
        return ("kind", f"раздел «{names[section]}» — только через шлюз srvllm")
    if not conn.proxied and (section in server or conn.shared):
        return ("server", f"раздел «{names[section]}» — только через сервер: попросите администратора"
                             " внести адрес в список разрешённых")


def section_kept(row, links):
    return any(r["connection_id"] == row["connection_id"] and row["model"] in json.loads(r["models"])
               for r in links)


def section_first(links):
    for row in links:
        models = json.loads(row["models"])
        if models:
            return row["connection_id"], models[0]


def section_link_view(conn, section, item, models, catalog, inherited, options):
    result = {"connection": item, "models": list(models), "catalog": None if inherited else catalog,
              "local_models": [m for m in models if model_local(conn, m, section)]}
    if not inherited:
        result["model_options"] = options
    result.update(section_fields(section, models, options, conn.kind, conn.proxied, conn.s06))
    return result


def granted_capabilities(checked, models, options):
    granted = (model for model in (checked or {}).get("models", ()) if model["id"] in models)
    return section_caps(granted, models, options)
