"""Настройки шлюза, чтение ответов и выбор учётки для ручной очистки."""
from .reference_connection_rules import endpoint_problem
from .reference_cleaner_records import cleaner_begin_manual
from .reference_cleaner_data import cleaner_preview_fields
from .reference_cleaner_store import cleaner_store_settings
from .reference_cleaner_tickets import cleaner_changed_settings, cleaner_identifier, cleaner_ticket_space


def cleaner_address(text, upstream):
    raw = text.strip().rstrip("/")
    if not raw:
        return ""
    if issue := endpoint_problem(raw, upstream._parse(raw), upstream.DEFAULT_PORTS, True):
        raise ValueError(*issue)
    if not upstream.is_allowed(raw):
        raise ValueError("server", "адрес Cleaner должен быть в списке разрешённых адресов")
    return raw


def cleaner_apply_settings(db, body, previous, keys, hooks):
    address, secret, encrypt = hooks
    base = address(body.base_url)
    submitted = secret(body.key) if body.key and body.key.strip() else None
    config, issue = cleaner_changed_settings(previous, base, submitted, body.forced, body.web)
    if issue == "address":
        raise ValueError("Для другого адреса введите служебный ключ Cleaner заново")
    if issue == "forced":
        raise ValueError("принудительный режим требует адрес и служебный ключ Cleaner")
    if issue == "web":
        raise ValueError("веб только через Cleaner требует адрес и служебный ключ Cleaner")
    cleaner_store_settings(db, config, previous, *keys, encrypt)
    return (base != previous["base_url"], config["key"] != previous["key"], config["forced"], config["web"])


def cleaner_self_check(response, upstream, refusal, role):
    if response.status_code == 403 and (refusal(response) or ("",))[0] == "client_role":
        raise ValueError("cleaner_role", role)
    if response.status_code in (401, 403):
        raise ValueError("cleaner", "Cleaner не принял служебный ключ")
    if not response.is_success:
        raise ValueError("cleaner", upstream.message(response) or f"Cleaner ответил кодом {response.status_code}")
    body = upstream.json_body(response)
    checks = body.get("checks")
    return {"ok": body.get("ok") is True, "checks": checks if isinstance(checks, list) else []}


def cleaner_created_context(response, json_body, words, messages):
    key, role, invalid = messages
    if not response.is_success:
        if response.status_code == 401:
            raise ValueError("cleaner_key", key)
        if response.status_code == 403:
            raise ValueError("cleaner_role", role)
        raise ValueError("cleaner", words(response))
    remote = json_body(response).get("id")
    if not cleaner_identifier(remote, 128):
        raise ValueError("cleaner", invalid)
    return remote


def cleaner_client_result(response, conn, auth_message, preserve_missing, upstream):
    if not response.is_success:
        message = ((auth_message or upstream.gateway_error(response, conn)) if response.status_code in (401, 403)
                   else upstream.message(response))
        status = (404 if preserve_missing and response.status_code == 404
                  else 502 if response.status_code >= 500 else 409)
        raise ValueError(message or "Cleaner отказал: запрос не отправлен", status)
    return upstream.json_body(response) if response.status_code != 204 else {}


def cleaner_prepare_preview(conn, shown, local, fields, hooks):
    item_id, snap, model, messages, remote = fields
    snapshot, preview_type, now, lifetime = hooks
    if snapshot(conn) != snap:
        raise ValueError("Подключение изменилось: проверьте запрос ещё раз", 409)
    if not isinstance(shown.get("receipt"), str):
        raise ValueError("Cleaner вернул неверный предпросмотр", 502)
    try:
        result = cleaner_preview_fields(shown, local)
    except ValueError as exc:
        raise ValueError(str(exc), 502) from None
    preview = preview_type(conn.user_id, item_id, conn, snap, model, messages, remote, shown["receipt"], now() + lifetime)
    if local:
        preview.route, preview.local_model = "local", result["destination"]["model"]
    return preview, result


def cleaner_add_ticket(tickets, preview, now, per_user, maximum, new):
    if not cleaner_ticket_space(tickets, preview, now, per_user, maximum):
        return None
    ticket = new().hex
    tickets[ticket] = preview
    return ticket


def cleaner_send_request(preview, snapshot):
    if snapshot(preview.conn) != preview.snapshot:
        return None
    path = "local-requests" if preview.route == "local" else "requests"
    return f"/chats/{preview.remote_id}/{path}/send", {"receipt": preview.receipt}


def cleaner_events_url(conn, remote, answer):
    answer_id = answer.get("item_id")
    if isinstance(answer_id, str) and answer_id.isalnum():
        return answer_id, f"{conn.base_url}/api/v1/chats/{remote}/answers/{answer_id}/events"


def cleaner_workspace_address(cfg, address, url, allowed):
    if not address or url(address) == url(cfg.issuer) or not allowed(address):
        return ""
    return address


def cleaner_manual_credentials(request, uid, automatic, hooks):
    studio_token, active, secret = hooks
    if automatic:
        return automatic, studio_token(request, automatic), None
    access = active(uid)
    if access is not None:
        return access["base_url"], secret(access), access


def cleaner_manual_settings(uid, body, connections, url, active, secret):
    address = connections.check_base_url("openai", body.base_url)
    connections._check_cleaner("openai", address, [])
    address = str(url(address)).rstrip("/")
    current = active(uid)
    if body.key.strip() or current is None or current["base_url"] != address:
        key = connections.check_token(body.key)
    else:
        key = secret(current)
    return address, key, current


def cleaner_manual_draft(db, identifier, uid, created, credentials, studio, security):
    base_url, token, access = credentials
    body = {"id": identifier}
    if access is None:
        deletion = "sd1_" + security.new_token()
        encrypted = security.encrypt(deletion)
        body["cleanup_digest"] = security.digest(deletion)
        connection_id = studio
    else:
        encrypted = access["token_enc"]
        connection_id = -access["id"]
    cleaner_begin_manual(db, identifier, uid, connection_id, (base_url, encrypted), created)
    return body, encrypted
