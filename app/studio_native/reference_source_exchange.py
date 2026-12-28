"""Отбор и повторная проверка MCP, передача вложений, переходы Cleaner и Open WebUI."""
from .reference_mcp_exchange import mcp_row_query, mcp_rows_query, mcp_session_current, mcp_call_files
from .reference_mcp_work import mcp_history_item_query, mcp_transfer_query, mcp_transfer_files
from .reference_mcp_registry import mcp_catalog_rule
from .reference_mcp_catalogue import mcp_headers
from .reference_mcp_delivery import mcp_output
from .reference_mcp_attachments import mcp_file_consent
from .reference_tool_policy import mcp_upload_refusal
from .reference_cleaner_context import cleaner_parent
from .reference_cleaner_store import cleaner_context_existing
from .reference_owui_socket import owui_draft_cleanup, owui_sent
from .reference_mcp import mcp_card


def mcp_get_server(db, uid, sid, own, gate):
    return db.execute(*mcp_row_query(uid, sid, None if own else gate(uid))).fetchone()


def mcp_list_servers(db, uid, enabled, gate):
    return db.execute(*mcp_rows_query(uid, gate(uid), enabled, None)).fetchall()


def mcp_server_card(db, item, uid):
    out = mcp_card(item, uid is None)
    if item["user_id"] is None and uid is None:
        mode, approved, observed = mcp_catalog_rule(db, item["id"])
        out.update(default_new_tool_policy=mode, catalog_changed=approved != observed)
    return out


def mcp_current_headers(session, item, rpc, forbidden, handlers):
    if not mcp_session_current(session, item):
        return None
    secret, studio_user, headers = handlers
    values = secret(item)
    user = studio_user(session.uid, session.sid) if session.owner_id is None and session.uid is not None else None
    return mcp_headers(values, forbidden, user, session, rpc, headers)


def mcp_invocation_ready(tools, request, args, has_url, reached):
    session, tool, spec, unified = request
    item, chat = tools._check_call(session, tool, spec, unified)
    if chat["protected_used"] and has_url(args):
        return False
    if item["protected"]:
        tools.protected.add(session.sid)
    if reached is not None:
        tools.reached.add(session.sid)
        reached["sid"] = session.sid
    return True


def mcp_finish_call(result, step, source, formats, limits, words, handlers):
    session, found = source
    json_head, sources, files, features = handlers
    unknown, text, images = mcp_output(result, formats, limits, *words, json_head)
    if unknown:
        sources.forget(session.sid)
    step["error" if result.get("isError") else "text"] = text[:limits[0]]
    output = [] if result.get("isError") else files.result_files(result)
    if not output and not result.get("isError"):
        output = mcp_call_files(found, session, step, text, files, features)
    if output:
        step |= {"stamp": sources.stamp(session.stamp), "files": output}
    if images:
        step["images"] = images


def mcp_upload_issue(item, tool, row, handlers, errors):
    sources, web_only, offered = handlers
    rules = sources.policy(item["id"]) if item["user_id"] is None else {}
    _, on = sources.tool_state(row["mcp_tools_off"])
    restricted = web_only()
    web = bool(row["web"])
    offer = offered(item, tool, rules, web and not restricted)
    return mcp_upload_refusal(item, tool, on, offer, (web, restricted), errors)


def mcp_upload_target(uid, item, found, inputs, output, checks, handlers):
    files, row, consent = inputs
    notes, steps, labels = output
    source_stamp, upload_tool, allowed, policy = checks
    artifact_transfer, blocked, clean, accepts_name = handlers
    sid, stamp = item["id"], source_stamp(item["secret_enc"])
    upload = upload_tool(found)
    if not allowed(uid, sid, upload["name"]):
        return None
    eligible = mcp_transfer_files(files, policy.mcp_model_trusted(item), row["protected_used"], uid,
                                  policy.media_is_protected)
    if not eligible:
        return None
    transfer = artifact_transfer(found.tools)
    issue = blocked(item, upload, row)
    note, step = mcp_file_consent(item, eligible, issue, consent, stamp, clean, labels)
    if note is not None:
        notes.append(note)
        if step is not None:
            steps.append(step)
        return None
    return stamp, upload, eligible, transfer, accepts_name([upload])


def mcp_reuse_upload(db, report, file, sid, stamp, timing):
    if not report.size_ok(file):
        return True
    now, ttl = timing
    query = mcp_transfer_query(file, sid, stamp, now() - ttl, None)
    row = db.execute(*query).fetchone()
    if row is None:
        return False
    report.given_file(file, row["path"], row["artifact_id"])
    return True


def mcp_save_upload(db, report, file, sid, stamp, now, done):
    db.execute(*mcp_transfer_query(file, sid, stamp, now, done))
    report.given_file(file, done["path"], done["id"])


def mcp_history_record(db, uid, section, id, validate):
    validate(section)
    return db.execute(*mcp_history_item_query(uid, section, id)).fetchone()


def cleaner_route_owner(db, resource, item):
    row = db.execute(*cleaner_parent(resource, item, None, True)).fetchone()
    return row[0] if row is not None else None


def cleaner_resolve_route(db, key, config, decrypt, invalid):
    owner = cleaner_route_owner(db, key[0], key[1])
    remote = None
    if owner is not None:
        remote = cleaner_context_existing(db, key, config["base_url"], config["key"], decrypt, invalid)
    return owner, remote


def owui_sent_files(db, aid, items, response):
    cleanup = owui_draft_cleanup(aid, items, response.status_code if response is not None else None)
    if cleanup is not None:
        db.execute(*cleanup)


def owui_delivery_state(body, chat, aid, answer, links):
    queued, found = owui_sent(body, chat)
    if queued:
        links.untrack(aid, answer)
        link = links.LINKS.get(aid)
        if link is not None:
            link.publish({"type": "queued", "chat_id": chat})
    return queued, found
