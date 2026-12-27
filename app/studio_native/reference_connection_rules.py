"""Проверки настроек подключения после разбора адреса на сервере."""


def connection_secret(text):
    value = text.strip()
    if 1 <= len(value) <= 512 and all(" " <= c <= "~" for c in value):
        return value


def endpoint_problem(raw, url, ports, cleaner):
    if (url is None or url.scheme not in ports or not url.host or url.userinfo or "?" in raw or "#" in raw
            or cleaner and url.path not in ("", "/")):
        if cleaner:
            return "url", "адрес Cleaner — http(s)://хост[:порт], без пути, логина, ? и #"
        return "url", "адрес — http(s)://хост[:порт][/путь], без логина, ? и #"


def provider_problem(kind, url, listed, named, paths, local_hosts):
    if listed:
        if not named and url.path not in paths.get(kind, {"/"}):
            return "path", "адрес через сервер — без пути" + (" или с /v1" if kind == "openai" else "")
    elif kind == "srvllm":
        return "srvllm", "подключение srvllm — только к адресу из списка администратора"
    elif url.scheme != "https" and url.host not in local_hosts:
        return "https", "адрес без https браузер не откроет; внутренний адрес должен быть в списке администратора"


def gateway_problem(kind, cleaner, s06, listed, path, unsupported):
    if s06:
        if kind != "openai" or cleaner:
            return "s06", "шлюз s06 — отдельный вид OpenAI-совместимого подключения"
        if not listed:
            return "s06", "адрес шлюза s06 должен быть в списке администратора"
        if path != "/":
            return "path", "адрес шлюза s06 — без пути /v1"
    else:
        if kind != "openai" or unsupported:
            return "cleaner", "Cleaner поддерживает чат и перевод"
        if not listed:
            return "cleaner", "адрес Cleaner должен быть в списке администратора; запросы идут только через сервер"
        if path != "/":
            return "path", "адрес Cleaner — без пути /api/v1"


def via_problem(kind, cleaner, s06, external, unsupported):
    if kind != "openai" or cleaner or s06 or not external:
        return ("via_cleaner", "«Через Cleaner» — только для внешних подключений вида openai;"
                " внутренним (srvllm, s06, Cleaner, частный адрес из списка) он не нужен")
    if unsupported:
        return "via_cleaner", "через Cleaner работают чат и перевод — уберите подключение из прочих разделов"


def connection_flags(conn, body, kind, base, chosen, kept):
    s06 = body.s06 if body.s06 is not None else conn.s06
    cleaner = body.cleaner if body.cleaner is not None else conn.cleaner
    via = body.via_cleaner if body.via_cleaner is not None else conn.via_cleaner
    added = not set(chosen) <= conn.sections
    check_gateway = s06 and (not conn.s06 or cleaner != conn.cleaner or not kept)
    check_cleaner = cleaner and (kind != conn.kind or base != conn.base_url or added or not conn.cleaner)
    check_via = via and (not conn.via_cleaner or not kept or cleaner != conn.cleaner or s06 != conn.s06 or added)
    return cleaner, via, check_gateway, check_cleaner, check_via


def connection_effects(conn, after, listed_before, same_address, kept, token):
    same_protocol = (after.kind, after.cleaner, after.s06) == (conn.kind, conn.cleaner, conn.s06)
    moved = not same_protocol or after.proxied != listed_before or not same_address
    changed = not same_protocol or after.via_cleaner != conn.via_cleaner
    return moved, same_protocol, token or changed or after.base_url != conn.base_url, changed or not kept


def section_changes(sections, have, wanted):
    return ([s for s in sections if s in have and s not in wanted],
            [s for s in sections if s in wanted and s not in have])


def section_overview(section, names, links, chosen):
    return {"id": section, "name": names[section], "links": links,
            "default": {"connection_id": chosen[0].id, "model": chosen[1]} if chosen else None}


def cleaner_policy(policy, digest):
    if (isinstance(policy, dict) and policy.get("digest") == digest
            and type(policy.get("forced")) is bool and type(policy.get("web")) is bool):
        return {"forced": policy["forced"], "web": policy["web"]}
    return {}


def cleaner_config(saved):
    return {k: saved[k] for k in ("base_url", "key", "forced", "web") if k in saved}


def cleaner_public(config):
    return {"base_url": config["base_url"], "key_set": bool(config["key"]), "forced": config["forced"],
            "web": config["web"], "reenter": config["reenter"]}


def ntfy_origin(url):
    return bool(url.scheme == "https" and url.host and not url.userinfo and not url.query
                and not url.fragment and url.path == "/")
