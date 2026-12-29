"""Валидация получателей, проверка снимка и статусы отказов шлюза."""
from .reference_connection_state import connection_recipient
from .reference_provider_cards import provider_key


def provider_requested_count(wanted, sections):
    if wanted is not None and len(wanted) > len(sections):
        raise ValueError("разделов больше, чем их есть")
    return wanted


def provider_destination_current(conn, get, error):
    try:
        current = get(conn.user_id, conn.id, gate=False)
        return connection_recipient(current, None) == connection_recipient(conn, None)
    except error:
        return False


def provider_secret_for_request(db, conn, address, route, cleaner, crypto, upstream):
    decrypt, invalid = crypto
    changed, encrypted = provider_key(db, conn, address, route, cleaner.routes, cleaner.forced, cleaner.is_external)
    if changed:
        raise upstream.ConnectionChanged(conn, deleted=changed == "deleted", route=changed == "route")
    try:
        return decrypt(encrypted)
    except invalid:
        raise upstream.UpstreamRefused(f"подключение {conn.id}: токен не расшифрован", "token") from None


def provider_browser_allowed(base, parse, local):
    url = parse(base)
    return url.scheme == "https" or url.host in local


def provider_address(base, parse, ports):
    url = parse(base)
    return url.scheme, url.host, url.port or ports.get(url.scheme), url.path


def provider_model_access(conn, dropped, refused, upstream, error):
    if dropped(conn):
        raise refused(conn, upstream(f"подключение {conn.id}: адрес не из списка администратора"))
    if not conn.proxied:
        raise error(409, {"code": "direct", "message": "список моделей прямого подключения берёт браузер"})


def provider_model_data(conn, response, upstream, error):
    if not response.is_success:
        raise error(502, {"code": "upstream", "message": upstream.gateway_error(response, conn)})
    return upstream.json_body(response).get("data")


def provider_failure_message(exc, conn, upstream, unreachable):
    if isinstance(exc, upstream.ConnectionChanged):
        return "подключение удалено — откройте заново" if exc.deleted else "подключение изменено — откройте заново"
    if conn.routed:
        return unreachable(exc, conn)
    return upstream.refused_words(exc, conn)


def provider_previous_probes(snap, read):
    return (read(snap) or {}).get("probes") or {}


def owui_bad_shape(version):
    name = f"Open WebUI {version}" if version else "Open WebUI"
    return {"code": "owui_shape", "message": name + " ответил не так, как ожидает Студия"}


def owui_response_status(status, missing, issues):
    busy, offline, refused = issues
    if missing is not None and status in (401, 403, 404):
        return 404, missing
    if status == 429:
        return 429, busy
    if status >= 500:
        return 503, offline
    if missing is not None and status in (400, 413, 422):
        return 422, refused
