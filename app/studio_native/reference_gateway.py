"""Ответы шлюзов и проверка подключения."""


def gateway_message(body):
    error = body.get("error")
    text = error.get("message") if isinstance(error, dict) else error
    if not text and isinstance(body.get("detail"), dict):
        text = body["detail"].get("message") or body["detail"].get("error")
    text = text or body.get("detail")
    return str(text)[:300] if text else None


def deployment_failure(body):
    error = body.get("error")
    if not isinstance(error, dict):
        return False
    labels = {v.lower() for k in ("type", "code") if isinstance(v := error.get(k), str)}
    reason = (gateway_message(body) or "").lower()
    if labels & {"slot_busy", "queue_full", "gpu_busy"} or any(
            word in reason for word in ("slot busy", "slot is busy", "gpu busy", "gpu is busy", "queue full",
                                        "карта занята", "слот занят", "очередь заполнена")):
        return False
    return bool(labels & {"internal_server_error", "apiconnectionerror", "api_connection_error",
                          "all_deployments_in_cooldown"} or "litellm.apiconnectionerror" in reason)


def gateway_words(code, body, conn, key_place, down):
    reason = gateway_message(body) or f"код {code}"
    if code in (429, 503) and deployment_failure(body):
        words = f"{down} ({code})"
        return (words + " — обратитесь к администратору" if conn.shared and conn.user_id is not None
                else f"{words}: {reason}")
    if conn.shared and conn.user_id is not None:
        return f"общее подключение «{conn.name}» ответило HTTP {code} — обратитесь к администратору"
    if code == 401:
        return f"ключ подключения «{conn.name}» не принят (401) — замените его: {key_place}"
    if code == 429:
        return f"«{conn.name}»: слишком много запросов или исчерпан лимит (429) — {reason}"
    if code == 402:
        return f"«{conn.name}»: закончились средства или лимит оплаты (402) — {reason}"
    if not (conn.kind == "srvllm" or conn.s06):
        if code == 403:
            return f"сервис «{conn.name}» отказал ключу в доступе (403): {reason}"
        if code == 400:
            return f"сервис «{conn.name}» отклонил запрос: {reason}"
        if code == 404:
            return f"сервис «{conn.name}» не нашёл адрес или модель (404): {reason}"
        if code in (502, 503, 504):
            return f"сервис «{conn.name}» временно недоступен ({code}): {reason}"
        return f"сервис «{conn.name}» ответил {code}: {reason}"
    if code == 403:
        return "ключу закрыт этот маршрут шлюза"
    if code == 400:
        return f"шлюз отклонил запрос: {reason}"
    if code == 409:
        # slot-gate и переводчик говорят, чем занята карта («идут ролики: 2»)
        return gateway_message(body) or "карта занята генерацией"
    if code == 503:
        return f"карта занята или недоступна: {reason}"
    if code in (502, 504):
        return f"шлюз не дождался службы: {reason}"
    return f"шлюз ответил {code}: {reason}"


def cleaner_refusal(body):
    error = body.get("error")
    message = error.get("message") if isinstance(error, dict) else None
    if not isinstance(message, str) or not message.startswith("Cleaner"):
        return None
    code = error.get("code")
    return (code if isinstance(code, str) else ""), message.removeprefix("Cleaner:").strip()[:300]


def cleaner_words(status, body, role, key_refused):
    code, message = cleaner_refusal(body) or ("", gateway_message(body) or "")
    if status == 400 and code == "upstream":
        return ("Cleaner ходит только на публичные https-адреса; "
                "локальную модель администратор может добавить в список разрешённых")
    if status == 400 and code == "hold_tools":
        return "Cleaner не принял список веб-инструментов хода — обратитесь к администратору"
    if status == 401 and code == "client_login":
        return ("Cleaner не принял ключи запроса: ключ подключения пустой или начинается с ck_, либо служебный ключ"
                " не тот — проверьте ключ подключения или обратитесь к администратору")
    if status == 403 and code == "client_role":
        return role
    if status in (401, 403):
        return key_refused
    if status == 404 and code == "chat":
        return "Cleaner не нашёл контекст диалога — отправьте запрос ещё раз"
    if status == 429 or (status == 503 and code == "busy"):
        return "Cleaner занят — повторите запрос через минуту"
    if status == 503:
        return "Cleaner: слой очистки недоступен — данные не отправлены, повторите позже"
    if status in (502, 504):
        return f"Cleaner не дождался провайдера ({status}): {message}" if message else \
            f"Cleaner не дождался провайдера ({status})"
    return f"Cleaner отклонил запрос ({status}): {message}" if message else f"Cleaner отклонил запрос ({status})"


def key_state(code, body, labels, limit):
    if code == 200:
        return {"state": "accepted", "code": code, "words": "принят"}
    if code == 401:
        return {"state": "refused", "code": code, "words": labels[401]}
    if code == 403:
        return {"state": "limited", "code": code, "words": labels[403]}
    reason = gateway_message(body)
    return {"state": "unknown", "code": code,
            "words": (f"неясно: сервис ответил {code}" + (f" — {reason}" if reason else ""))[:limit]}


def cleaner_layers(body):
    failed = [str(c.get("name"))[:32] for c in body.get("checks") or [] if isinstance(c, dict) and c.get("ok") is False]
    if body.get("ok") is False or failed:
        return f"Cleaner: не пройдено — {', '.join(failed[:8]) or '?'}"


def route_outcome(routes: list[dict]) -> str:
    """Итог одним словом — для журнала."""
    if not all(r["reach"]["ok"] for r in routes):
        return "нет-ответа"
    if any((r["key"] or {}).get("state") == "refused" for r in routes):
        return "ключ-не-принят"
    return "ok"
