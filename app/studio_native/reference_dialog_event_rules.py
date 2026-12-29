"""Состояние потока, параметры рассуждения, ограничения изображений и экспорта."""
def dialog_gateway_message(detail):
    return str(detail.get("message") or "Ошибка запроса") if isinstance(detail, dict) else str(detail)


def dialog_card_accepted(task):
    if task.card_wait is not None:
        task.card_wait = None
        task.fresh = True
        task.put("wait", None)


def dialog_short_reasoning(task, payload, local):
    if task.conn is not None and task.thinking is not None and local(task.conn, task.model):
        payload["chat_template_kwargs"] = {"enable_thinking": False}
    return payload


def dialog_recovery_event(task, stage):
    if task.recovery != stage:
        task.recovery = stage
        task.put("recovery", {"stage": stage})


def dialog_tool_polls(mcp, call):
    hint = mcp.confirm_hint(call.name) if mcp else None
    return bool(hint and hint["poll"])


def dialog_image_limit(conn, model, profiles, none):
    if conn is None:
        return profiles.DEFAULT_MAX_IMAGES
    return none if conn.routed else profiles.max_images(conn, model)


def dialog_reasoning_mode(conn, model, mode, api, local):
    if conn is None or not model:
        return ""
    return mode(conn, api(conn, "chat", model), local=local(conn, model))


def dialog_consent_exempt(conn, model, local):
    return conn.cleaner or conn.routed or bool(local(conn, (model,)))


def dialog_export_selection(body):
    if body.selection is not None and body.format != "pdf":
        raise ValueError("selection requires PDF")
    return body


def dialog_export_error(detail):
    if isinstance(detail, dict) and detail.get("code") == "share_size":
        return {"code": "export_size", "message": "переписка слишком большая для экспорта — выделите часть и скачайте её PDF"}


def dialog_selection_document(parser, fragment, css):
    parser.feed(fragment)
    parser.close()
    return '<style>' + css + '</style><div class="chat-export">' + parser.selection.finish() + '</div>'
