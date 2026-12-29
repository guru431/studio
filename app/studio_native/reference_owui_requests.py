"""Вход и запросы Open WebUI, ожидание загрузки и отзыв доступа."""
from .reference_owui_events import owui_upload_mime
from .reference_owui_session import owui_fingerprint, owui_host, owui_session_valid, owui_signin
from .reference_owui_store import owui_complete_refresh, owui_send_request
from .reference_owui_accounts import owui_remove_account


def owui_listing_issue(base, upstream, parse):
    if upstream.is_allowed(base):
        return None
    entry = owui_host(parse(base), upstream.DEFAULT_PORTS)
    return "" if entry in upstream.allowlist() else entry


def owui_certificate_info(der, fingerprint, load):
    info = {"sha256": fingerprint(der), "subject": None, "not_after": None}
    try:
        cert = load(der)
        info["subject"], info["not_after"] = cert.subject.rfc4514_string(), int(cert.not_valid_after_utc.timestamp())
    except ValueError:
        pass
    return info


def owui_verify_certificate(der, pinned, sha256, ssl, info):
    if pinned and der == ssl.PEM_cert_to_DER_cert(pinned):
        return None, None
    public = info(der)
    if not sha256 or owui_fingerprint(sha256) != owui_fingerprint(public["sha256"]):
        return None, public
    return ssl.DER_cert_to_PEM_cert(der), None


def owui_login_result(acc, response, refused, json_body):
    if response.status_code in (400, 401, 403):
        return "login", None
    refused(acc, response)
    body = json_body(response)
    return owui_signin(response.status_code, body), body


def owui_login_conflict(acc, known, found, duplicate):
    if known and found["id"] != known:
        return "other"
    if not known and duplicate(acc.user_id, acc.base_url, found["id"], skip=acc.id):
        return "exists"


def owui_optional_secret(tokens, aid):
    try:
        return tokens.load(aid)
    except tokens.Relogin:
        return None


def owui_disconnect(db, tokens, aid, uid):
    secret = owui_optional_secret(tokens, aid)
    token = tokens._fresh(aid)
    tokens.forget(aid)
    owui_remove_account(db, aid, uid)
    return secret, token


def owui_revoke_refresh(secret, new):
    return {"refresh_token": secret.refresh_token, "request_id": secret.pending_request_id or new().hex}


def owui_refreshed(db, aid, session_id, response, json_body, hooks, cache):
    if response.status_code == 401:
        return "rejected", None
    body = json_body(response)
    if not owui_session_valid(response.status_code, body, False):
        return "unavailable", None
    return "ok", owui_complete_refresh(db, aid, session_id, body, hooks, cache)


def owui_tree_view(acc, pinned, folders, chats, read_chats, read_folders):
    return {"pinned": read_chats(acc, pinned),
            "folders": [] if folders.status_code in (403, 404) else read_folders(acc, folders),
            "chats": read_chats(acc, chats)}


def owui_send_input(body):
    if not body.text.strip() and not body.files:
        return None
    return body.model.strip(), body.text


def owui_message_request(acc, responses, fields, previous, items, readers, handlers):
    ok, refused, json_body = readers
    config_r, settings_r, models_r = responses
    config = ok(acc, config_r, dict)
    refused(acc, settings_r)
    settings = json_body(settings_r) if settings_r.status_code == 200 else {}
    models = ok(acc, models_r, dict).get("data")
    return owui_send_request(config, models, settings, fields, previous, items, handlers)


def owui_resolved(acc, chat, message_id, response, link, status, ok):
    if response.status_code == 409:
        link.WAITING.pop((acc.id, chat), None)
        return False
    check, missing = status
    check(acc, response, missing)
    result = ok(acc, response, dict)
    if not result.get("task_ids"):
        link.untrack(acc.id, message_id)
    else:
        link.WAITING.pop((acc.id, chat), None)
    return True


def owui_upload_request(headers, data, decode, clean):
    name = clean(decode(headers.get("x-studio-name", "")))
    mime, image = owui_upload_mime(headers.get("content-type", ""))
    path = "/api/v1/files/?process=false" if image else "/api/v1/files/"
    return name, image, path, {"file": (name, data, mime)}


def owui_processing(acc, response, deadline, now, status, ok):
    check, missing = status
    check(acc, response, missing)
    stage = ok(acc, response, dict).get("status")
    if stage in ("completed", "failed"):
        return stage
    return "timeout" if now() >= deadline else "pending"


def owui_upload_too_large(headers, maximum):
    length = headers.get("content-length", "").strip()
    return length.isdigit() and int(length) > maximum
