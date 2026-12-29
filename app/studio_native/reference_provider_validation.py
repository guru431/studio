"""Проверка маршрута и ограничений до пробы модели и записи её результата."""
from .reference_agent_json import json_encode
from .reference_connection_rules import gateway_problem, via_problem
from .reference_connection_state import connection_record
from .reference_diagnostics import probe_refused, probe_route, probe_urls
from .reference_generation import thinking_mode
from .reference_history_sources import provider_presets
from .reference_provider_store import provider_preset
from .reference_providers import connection_sections, effort_params
from .reference_section_links import accepted_sections, section_denial
from .reference_tool_models import preset_items


def provider_route_record(row, owner, sections, factory, allowed, routed, replace):
    conn = connection_record(row, owner, sections, allowed(row["base_url"]), factory)
    return replace(conn, routed=True, proxied=True) if routed(conn) else conn


def provider_filter(uid, gate, shared):
    if uid is None or not gate:
        return "", ()
    clause, args = shared(uid, "connection", "connections.id")
    return f" AND {clause}", args


def provider_section_request(kind, wanted, s06, kinds, native, order):
    if kind not in kinds:
        raise ValueError("kind", "вид подключения — openai или srvllm")
    try:
        return connection_sections(wanted, native if s06 else kinds[kind], order)
    except ValueError as exc:
        raise ValueError("sections", str(exc)) from None


def provider_gateway_issue(kind, base, cleaner, s06, wanted, supported, hooks):
    allowed, url = hooks
    return gateway_problem(kind, cleaner, s06, allowed(base), url(base).path, bool(set(wanted) - set(supported)))


def provider_routing_issue(kind, base, cleaner, s06, wanted, supported, outside):
    external = kind == "openai" and not cleaner and not s06 and outside(base)
    return via_problem(kind, cleaner, s06, external, bool(set(wanted) - set(supported)))


def provider_supported_sections(conn, order, native, kinds, cleaner):
    allowed = native if conn.s06 else kinds[conn.kind]
    return accepted_sections(order, allowed, conn.cleaner or conn.routed, cleaner)


def provider_link_issue(conn, section, cleaner, names, server, refuse, accepts):
    if section not in cleaner:
        refuse(conn, section, "")
    return section_denial(conn, section, accepts(conn), names, server)


def provider_effort_enabled(conn, profile, providers):
    return not conn.cleaner and not conn.routed and profile(conn) in providers


def provider_effort_fields(conn, level, profile, providers):
    if level is None or not provider_effort_enabled(conn, profile, providers):
        return {}
    return effort_params(profile(conn), level)


def provider_thinking_mode(conn, model, local, spark, url, profile):
    if conn.cleaner:
        return ""
    local = local or conn.base_url == spark
    return thinking_mode(model, url(conn.base_url).host, profile(conn), conn.s06, local)


def provider_probe_urls(conn, slot_url, models_url, profile):
    slot = slot_url(conn, "/models") if conn.kind == "srvllm" else None
    return probe_urls(models_url(conn), slot, slot is None and profile(conn) == "openrouter")


def provider_unreachable_routes(urls, url, words):
    return [probe_route(url(u).path, None, None, None, words) for u in urls]


def provider_probe_models(conn, links):
    return next((list(link.models) for link in links if link.connection.id == conn.id), [])


def provider_probe_refusal(response, keys, message):
    reason = None if response.status_code in keys else message(response)
    return probe_refused(response.status_code, keys, reason)


def provider_probe_gate(conn, model, dropped, local, forced, check):
    if conn.kind == "srvllm":
        raise ValueError("srvllm", "у шлюза srvllm пробного ответа нет: он занял бы карту")
    if conn.cleaner:
        raise ValueError("cleaner", "Пробный ответ Cleaner — через предпросмотр в чате")
    if dropped(conn):
        return False
    if not conn.proxied:
        raise ValueError("direct", "пробный ответ прямого подключения отправляет браузер")
    if local(conn, model):
        raise ValueError("srvllm", "пробный ответ локальной модели занял бы карту")
    forced(conn, "chat", model)
    check(conn, model)
    return True


def provider_record_probe(conn, snap, model, result, now, report, save):
    result.update(at=now(), source="server")
    built = report(conn, snap, "server", {model: result})
    if save(snap, built):
        return {"passport": built, "probe": result}


def provider_saved_presets(db, uid, section):
    return preset_items(provider_presets(db, uid, section).fetchall())


def provider_write_preset(db, uid, section, name, values, maximum, hooks):
    now, new = hooks
    params = json_encode(values, ensure_ascii=False)
    return provider_preset(db, uid, section, name, (params, now()), maximum, new)
