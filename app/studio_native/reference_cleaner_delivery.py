"""Ограничения доставки через Cleaner и проверка доступа к журналу."""
from .reference_cleaner_tickets import cleaner_journal
from .reference_gateway import cleaner_refusal, cleaner_words
from .reference_tool_policy import forced_cleaner_issue


def cleaner_studio_token(request, address, automatic, allowed, access, refused):
    if address != automatic or not allowed(address):
        raise refused("Настройте доверенный адрес Cleaner для входа через Studio")
    token = access(request.state.digest)
    if token is None:
        raise refused("Откройте сессию Studio заново", 401)
    return token


def cleaner_web_access(only, conn):
    return not only or (conn is not None and conn.routed)


def cleaner_forced_message(conn, section, model, forced, supported, hooks, messages):
    if not forced:
        return None
    outside, routes, local = hooks
    issue = forced_cleaner_issue(conn, section, model, section in supported, outside(conn), routes, local)
    return messages.get(issue)


def cleaner_dialog_route(uid, connection_id, get, error):
    if connection_id is None:
        return False
    try:
        return get(uid, connection_id, gate=False).routed
    except error:
        return False


def cleaner_check_delivery(conn, section, model, protected_ocr, hooks, words, error):
    forced, outside = hooks
    message = forced(conn, section, model)
    if message is not None:
        raise error(409, {"code": "cleaner_forced", "message": message})
    if protected_ocr and outside(conn):
        raise error(409, {"code": "cleaner_ocr", "message": words})


def cleaner_ready(config):
    return bool(config["base_url"] and config["key"])


def cleaner_request_target(config, conn, prefix, path, remote, hold, hooks):
    gateway, headers = hooks
    base = config["base_url"]
    return gateway(base), base + prefix + path, headers(config, conn, remote, hold)


def cleaner_failure_words(response, conn, upstream, role, key_refused):
    body = upstream.json_body(response)
    if cleaner_refusal(body) is not None:
        return cleaner_words(response.status_code, body, role, key_refused)
    return upstream.gateway_error(response, conn)


def cleaner_network_error(exc, seconds, http, unavailable):
    if isinstance(exc, http.TimeoutException):
        return f"Cleaner не ответил за {seconds:g} с"
    if isinstance(exc, http.ConnectError):
        return unavailable
    return f"связь с Cleaner оборвалась: {type(exc).__name__}"


def cleaner_journal_target(value, shared_mark, admin, settings, template, header, unset):
    parsed = cleaner_journal(value, shared_mark)
    if parsed is None:
        return None
    remote, rid, shared = parsed
    config = settings()
    if not cleaner_ready(config):
        raise unset()
    base = config["base_url"]
    return base, base + template.format(chat=remote, request=rid), {header: config["key"]}, shared and not admin
