"""Настройки MCP, отказ в передаче файлов и пределы инструментов."""
from .reference_mcp_session import mcp_connection_values
from .reference_turn_material import builtin_text
from .reference_web_inputs import web_model_text


def mcp_save_policy(shared, body, old):
    if shared and "?" in body.url:
        raise ValueError("Адрес общего MCP — без строки запроса. Передайте ключ в токене или HTTP-заголовке")
    if not shared and body.protected:
        raise ValueError("«Защищённый источник» — только у общих подключений MCP")
    if not shared and body.default_new_tool_policy not in (None, "inherit"):
        raise ValueError("Политика новых инструментов доступна только для общих MCP")
    dialog = old["dialog_default"] if old is not None and "dialog_default" not in body.model_fields_set else body.dialog_default
    mode = body.default_new_tool_policy or (old["default_new_tool_policy"] if old is not None else "inherit")
    return int(body.protected), int(dialog or not shared), mode


def mcp_keep_fields(body):
    return body.token is None or body.headers is None or None in body.headers.values()


def mcp_updated_fields(body, previous, moved, forbidden):
    if moved and ((body.token is None and previous.get("token")) or (body.headers is None and previous.get("headers"))
                  or (body.headers is not None and None in body.headers.values())):
        raise ValueError("Новый адрес MCP — введите токен и значения заголовков заново")
    values = mcp_connection_values(body.token, body.headers, previous, forbidden)
    if values is None:
        raise ValueError("Проверьте токен и дополнительные HTTP-заголовки")
    return values


def mcp_same_server(body, old):
    return old is not None and (body.url, bool(body.enabled), bool(body.protected)) == (
        old["url"], bool(old["enabled"]), bool(old["protected"]))


def mcp_upload_refusal(item, tool, on, offer, web, errors):
    hint, refusal = offer
    enabled, restricted = web
    off, cleaner, confirm = errors
    if refusal == off and enabled and restricted:
        return cleaner
    if refusal is None and hint["confirm"] is not None and tool["name"] not in on.get(item["id"], ()):
        return confirm
    return refusal


def mcp_copy_allowed(server, step, stamp):
    return not server["protected"] and bool(server["enabled"]) and stamp(server["secret_enc"]) == step["stamp"]


def mcp_source_current(item, source, stamp):
    return not (("stamp" in source and source["stamp"] != stamp(item["secret_enc"]))
                or (item["protected"] and source.get("protected") is False))


def mcp_contract_failure(code, body, maximum):
    value = body.get("message") if isinstance(body, dict) else None
    words = "".join(c for c in value if c.isprintable()).strip()[:maximum] if isinstance(value, str) else ""
    if code == 404:
        return words or "Файла нет на сервере MCP", "not_found", 404
    if code == 413:
        return words or "Файл больше предела сервера MCP", "too_big", 413
    return words or f"MCP ответил HTTP {code}", "mcp", 409


def contract_path(path):
    if not path.startswith("/") or not path.isascii() or "?" in path or "#" in path:
        raise ValueError("contract path")
    return path.encode()


def model_step_text(step, kinds, duplicate, cut, nothing):
    if step["kind"] == "duplicate":
        return duplicate
    return builtin_text(step, cut) if step["kind"] in kinds else web_model_text(step, nothing)


def profile_tool_count(conn, model, saved, local, maximum, is_local):
    if saved is not None:
        return saved
    return local if model is not None and is_local(conn, model) else maximum


def pending_tool_key(mcp, name):
    if mcp is not None and name in mcp.calls:
        session, tool, server, _ = mcp.calls[name]
        return [session.sid, tool, server, mcp.catalog_confirmation(name)]


def forced_cleaner_issue(conn, section, model, supported, external, routed, local):
    if not supported:
        if external:
            return "section"
        if (conn.kind == "srvllm" or conn.s06) and conn.model_options.get(section, {}).get(model, {}).get("local") is False:
            return "srvllm"
    elif external and not routed(conn):
        return "gateway"
    elif (conn.kind == "srvllm" or conn.s06) and not local(conn, model, section):
        return "srvllm"
