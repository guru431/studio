"""Настройки после отбора подключений и проверки адресов сервером."""
import json

from .reference_generation import thinking_mode
from .reference_providers import moved_options
from .reference_section_links import model_local
from .reference_sections import section_pair
from .reference_tool_models import model_api_id


def connection_record(row, owner, sections, proxied, factory):
    linked = frozenset(json.loads(row["linked"])) & frozenset(sections)
    return factory(id=row["id"], user_id=owner, name=row["name"], kind=row["kind"], base_url=row["base_url"],
                   sections=linked, proxied=proxied, server_only=bool(row["server_only"]), cleaner=bool(row["cleaner"]),
                   s06=bool(row["s06"]), shared=row["user_id"] is None, via_cleaner=bool(row["via_cleaner"]),
                   model_options=json.loads(row["model_options"]), local_models=bool(row["local_models"]))


def connection_recipient(conn, model):
    endpoint = (conn.id, conn.owner_id, conn.kind, conn.base_url, conn.cleaner, conn.s06, conn.via_cleaner,
                conn.routed, conn.proxied)
    if model is not None:
        wire = model_api_id(conn.model_options.get("chat", {}), model)
        if wire != model:
            return *endpoint, wire
    return endpoint


def connection_snapshot(conn, row):
    return (conn.id, conn.owner_id, conn.kind, conn.base_url, row["token_enc"] if row is not None else None,
            int(conn.cleaner), int(conn.s06), int(conn.via_cleaner))


def connection_patch_values(conn, body):
    sent = body.model_fields_set
    kind = body.kind if "kind" in sent and body.kind is not None else conn.kind
    url = body.base_url if "base_url" in sent and body.base_url is not None else conn.base_url
    wanted = body.sections if "sections" in sent and body.sections is not None else list(conn.sections)
    s06 = body.s06 if body.s06 is not None else conn.s06
    return kind, url, wanted, s06, kind == conn.kind and url.strip().rstrip("/") == conn.base_url


def connection_moved(changes, conn, local, same, admin):
    changes["model_options"] = json.dumps(moved_options(conn.model_options) if same else {})
    if same and local is None:
        local = conn.local_models
    changes["local_models"] = int(bool(local) and admin)


def connection_display(item, conn, external, cleaner, suggestions, effort, controls):
    forced, configured = cleaner
    switchable = external and conn.kind == "openai" and not conn.s06
    item.update(external=external, cleaner_locked=switchable and forced(),
                cleaner_offer=switchable and (conn.via_cleaner or configured()), suggestions=suggestions, effort=effort)
    if controls is not None and not (conn.shared and conn.user_id is not None):
        item["profile_set"], item["local_models"], item["admin_model_controls"] = controls[0], conn.local_models, controls[1]
    if conn.shared:
        item["shared"] = True


def section_resolve(available, chosen, connection_id, model, title):
    if connection_id is None and not model:
        if chosen is None:
            raise ValueError("no_model", f"выберите модель в настройках раздела «{title}»", 409)
        return chosen
    pair = section_pair(available, chosen, connection_id, model)
    if pair is None:
        raise ValueError("model", "этой модели нет среди отмеченных в настройках раздела", 422)
    return pair


def section_ready(pairs, server, dropped):
    return {key: pair is not None and (pair[0].proxied if key in server else not dropped(pair[0]))
            for key, pair in pairs}


def thinking_models(conn, models, options, host, profile, spark):
    if conn.cleaner:
        return []
    return [model for model in models if thinking_mode(model_api_id(options, model), host, profile, conn.s06,
                                                      spark or model_local(conn, model, "chat"))]


def group_name(name):
    value = name.strip()
    if not value or len(value) > 60 or any(ord(c) < 32 for c in value):
        raise ValueError("имя группы — от 1 до 60 знаков")
    return value


def token_hint(secret):
    return "…" + secret[-4:] if len(secret) > 8 else "…"
