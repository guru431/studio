"""Результаты проверки подключения и пробной генерации."""


def probe_millis(start, now):
    return max(0, round((now - start) * 1000))


def probe_down(timeout, connect, error, seconds):
    if timeout:
        why = f"нет ответа за {seconds} с"
    elif connect:
        why = "соединение не установлено"
    else:
        why = f"связь оборвалась ({error})"
    return "не отвечает: " + why


def probe_urls(models, slot, openrouter):
    if slot is not None:
        return [models, slot]
    if openrouter:
        return [models, models.removesuffix("/models") + "/key"]
    return [models]


def probe_route(path, ms, status, key, error):
    return {"path": path, "ms": ms, "status": status, "count": None,
            "reach": {"ok": error is None, "words": "отвечает" if error is None else error}, "key": key}


def probe_layers(row, words):
    if words is not None:
        row["reach"] = {"ok": False, "words": words}
    row["key"] = None


def probe_model_ids(listed):
    return None if listed is None else [m["id"] for m in listed]


def probe_discovery(sections, srvllm, slot_ids, listed):
    out = {}
    for section in sections:
        ids = slot_ids if srvllm and section in ("photo", "video") else listed
        if ids is not None:
            out[section] = ids
    return out


def probe_refused(status, keys, reason):
    if status in keys:
        return f"не ответила: ключ {keys[status]}"
    return f"не ответила: код {status}" + (f" — {reason}" if reason else "")


def probe_result(status, ms, reason, limit):
    return {"ok": status == 200, "ms": ms,
            "words": f"ответила за {ms} мс" if status == 200 else reason[:limit]}


def browser_check(models, routes):
    return ([m.model_dump(exclude_none=True) for m in models or []], [r.model_dump() for r in routes or []])


def profile_refusal(name, sampling, effort, messages):
    if name is None:
        return None
    if name in effort:
        return messages[0]
    return (messages[1] if name in sampling else messages[2]).format(name)
