"""Проверки адреса и выдачи токена, выбор и публикация моделей."""
from .reference_agent_json import json_decode, json_encode
from .reference_connection_rules import endpoint_problem, provider_problem, section_changes, section_overview
from .reference_connection_state import section_resolve, section_ready
from .reference_history_sources import linked_model_options, linked_models
from .reference_provider_checks import provider_browser_report
from .reference_probes import probe_snapshot
from .reference_section_edits import edit_model
from .reference_section_links import transcript_choices
from .reference_sections import section_catalog, slot_models


def provider_endpoint(kind, text, upstream, paths, local_hosts):
    raw = text.strip().rstrip("/")
    url = upstream._parse(raw)
    if issue := endpoint_problem(raw, url, upstream.DEFAULT_PORTS, False):
        raise ValueError(*issue)
    listed = upstream.is_allowed(raw)
    if issue := provider_problem(kind, url, listed, listed and upstream.named(url), paths, local_hosts):
        raise ValueError(*issue)
    return raw


def provider_dropped(conn, direct):
    return not conn.proxied and (conn.server_only or conn.kind == "srvllm" or conn.s06 or not direct(conn.base_url))


def provider_direct_token(conn, direct, token, urls):
    if conn.shared or conn.proxied or provider_dropped(conn, direct):
        return None
    chat_url, models_url = urls
    return {"token": token(conn), "chat_url": chat_url(conn), "models_url": models_url(conn)}


def provider_local_models(conn, models, spark_url, external):
    local = transcript_choices(conn, models, conn.kind == "openai" and conn.base_url == spark_url)
    return local if local and not external(conn) else []


def provider_readiness(snapshot, servers, dropped):
    return section_ready(((section, chosen) for section, _, chosen in snapshot), servers, dropped)


def provider_model(section, available, chosen, conn_id, model, rules, checks):
    names, server = rules
    dropped, unlisted, refuse = checks
    conn, model = section_resolve(available, chosen, conn_id, model, names[section])
    if (section in server and not conn.proxied) or dropped(conn):
        raise ValueError("server", unlisted(conn), 409)
    refuse(conn, section, model)
    return conn, model


def provider_default_check(db, conn, section, model, dropped, unlisted):
    if conn.shared and dropped(conn):
        raise ValueError("server", unlisted(conn), 409)
    row = linked_models(db, conn.owner_id, section, conn.id)
    if row is None or model not in json_decode(row["models"]):
        raise ValueError("model", "по умолчанию — только отмеченная модель")


def provider_relink(uid, cid, wanted, order, check, current, actions):
    for section in wanted:
        check(section)
    removed, added = section_changes(order, set(current(uid, cid)), wanted)
    unlink, link = actions
    for section in removed:
        unlink(uid, section, cid)
    for section in added:
        link(uid, section, cid)


def provider_edit_options(db, conn, section, body, limit, hooks):
    clean, admin, external = hooks
    if conn.cleaner or conn.routed:
        raise ValueError("kind", "параметры моделей задаются в Cleaner")
    model, = clean([body.model])
    fields = body.options.model_dump(exclude_defaults=True) if body.options is not None else None
    try:
        options = edit_model(conn, section, model, fields, limit, admin(conn.owner_id), external)
    except ValueError as exc:
        raise ValueError("model", *exc.args) from None
    linked_model_options(db, json_encode(options, ensure_ascii=False), conn.id)


def provider_catalog(conn, section, get_options):
    if conn.s06 and section in ("chat", "translate"):
        return None
    options = get_options(conn, section)
    return section_catalog(options, options) or None


def provider_discovered(conn, section, ids, get_options, discovered):
    options = get_options(conn, section)
    if conn.kind == "srvllm" and section in ("photo", "video"):
        sibling = "video" if section == "photo" else "photo"
        ids = slot_models(ids, options, get_options(conn, sibling))
    return section_catalog(options, discovered(conn, section, ids))


def provider_section_card(uid, section, links, chosen, passport, names, card):
    return section_overview(section, names, [card(uid, section, link, passport) for link in links], chosen)


def provider_summary(uid, snapshot, passport, names, card, cleaner, configured):
    items = [provider_section_card(uid, section, links, chosen, passport, names, card)
             for section, links, chosen in snapshot]
    return {"sections": items, "cleaner_sections": list(cleaner) if configured() else []}


def provider_submit_report(conn, body, connections, rules, hooks):
    check, now, profile, found_of = hooks
    if conn.proxied or connections.dropped(conn):
        return "server", None
    for model in body.probes or {}:
        check(conn, model)
    fresh = probe_snapshot(body.probes, now)
    snap = connections.snapshot(conn)
    built, found, result = provider_browser_report(
        conn, body, connections.passport_at(snap), fresh, rules, (now, profile, found_of))
    if not connections.save_passport(snap, built):
        return "changed", None
    return result, {"passport": built, "found": found}
