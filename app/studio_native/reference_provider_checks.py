"""Сохранённые профили подключения, диагностика и паспорта без сетевого ввода-вывода."""
from .reference_agent_json import json_decode
from .reference_diagnostics import browser_check, probe_discovery, probe_layers, probe_model_ids, probe_result
from .reference_gateway import cleaner_layers, gateway_words, key_state, route_outcome
from .reference_gateway_settings import profile_write
from .reference_generation import profile_params
from .reference_models import configured_models, passport_entries
from .reference_probes import passport_probe, passport_view
from .reference_providers import profile_view, saved_params


def provider_profile_document(db, conn, body, now, provider):
    if body is not None:
        db.execute(*profile_write(conn.id, body.model_dump(exclude_none=True), now))
    row = db.execute("SELECT system_text, params, suggestions, model_params FROM connection_profiles"
                     " WHERE connection_id = ?", (conn.id,)).fetchone()
    return profile_view(row, provider(conn))


def provider_profile_field(db, conn, field):
    columns = {"exists": "1", "system_text": "system_text", "suggestions": "suggestions"}
    if field not in columns:
        raise ValueError("field")
    row = None if conn.cleaner else db.execute(
        f"SELECT {columns[field]} FROM connection_profiles WHERE connection_id = ?", (conn.id,)).fetchone()
    if field == "exists":
        return row is not None
    if field == "system_text":
        return row[0] if row else ""
    return json_decode(row[0]) if row else []


def provider_profile_options(db, conn, model, provider):
    if conn.cleaner:
        return {}
    row = db.execute("SELECT params, model_params FROM connection_profiles WHERE connection_id = ?",
                     (conn.id,)).fetchone()
    saved = saved_params(row, model)
    return profile_params(saved, provider(conn)) if saved and provider is not None else saved


def gateway_response_object(response):
    try:
        body = json_decode(response.content)
    except (ValueError, RecursionError):
        return {}
    return body if isinstance(body, dict) else {}


def gateway_response_words(response, conn, key_place, down):
    code = response.status_code
    hidden = conn.shared and conn.user_id is not None
    body = {} if code == 401 or (hidden and code not in (429, 503)) else gateway_response_object(response)
    return gateway_words(code, body, conn, key_place, down)


def provider_key_state(response, labels, limit, cleaner):
    code = response.status_code
    if cleaner is not None and cleaner.refusal(response) is not None and code != 200:
        return {"state": "unknown", "code": code, "words": cleaner.words(response)[:limit]}
    body = {} if code in (200, 401, 403) else gateway_response_object(response)
    return key_state(code, body, labels, limit)


def provider_layers(row, response, words, limit):
    if response is not None:
        detail = words(response)[:limit] if response.status_code != 200 else cleaner_layers(gateway_response_object(response)) or None
        probe_layers(row, detail)


def provider_listing(row, response, rules):
    if response is None or response.status_code != 200:
        return None
    entries = passport_entries(gateway_response_object(response).get("data"), *rules)
    row["count"] = len(entries)
    return entries


def provider_sections(conn, slots, listed, sections):
    links = sections.sections_of(conn.user_id, conn.id)
    models = probe_discovery(links, conn.kind == "srvllm", slots, listed)
    return {section: sections.discovered(conn, section, ids) for section, ids in models.items()}


def provider_check_report(conn, snap, routes, listed, slots, maximum, callbacks):
    passport, probes, found = callbacks
    ids = probe_model_ids(listed)
    models = configured_models(conn.model_options, listed or [], slots, maximum)
    return passport(conn, "server", routes, models, probes(snap)), found(conn, slots, ids)


def provider_probe_answer(response, conn, params, ms, limit, callbacks):
    cleaner, refusal, other = callbacks
    code = response.status_code
    own = cleaner.refusal(response) if conn.routed and code != 200 else None
    if own is not None and code == 404 and own[0] == "chat":
        cleaner.forget(conn, "probe", str(conn.id))
    refused = refusal(response.text, params) if code == 400 and own is None else None
    reason = "" if code == 200 else cleaner.words(response) if own is not None else refused or other(response)
    return probe_result(code, ms, reason, limit)


def provider_browser_report(conn, body, previous, fresh, rules, hooks):
    now, profile, found_of = hooks
    found = {}
    if body.routes is None and body.models is None:
        built = passport_probe(previous, "browser", profile(conn), fresh)
    else:
        probes = {**((previous or {}).get("probes") or {}), **fresh}
        models, routes = browser_check(body.models, body.routes)
        listed = passport_entries(models, *rules)
        entries = configured_models(conn.model_options, listed, None, rules[-1])
        built = passport_view(now(), "browser", profile(conn), routes, entries, probes)
        if body.models is not None:
            found = found_of(conn, None, probe_model_ids(listed))
    outcome = route_outcome(built["routes"]) if body.routes is not None else "модели" if body.models is not None else "пробный-ответ"
    return built, found, outcome
