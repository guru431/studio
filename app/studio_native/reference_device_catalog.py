"""Карточки компьютеров и телефонов, обновления каталогов и история подключений."""
import re
import unicodedata


def enrollment_fields(data, maximum, rotate):
    fields = [data.get(k, "") for k in ("login", "password", "name")] if isinstance(data, dict) else None
    if fields is None or not all(isinstance(v, str) for v in fields):
        raise ValueError("invalid", "неверные данные запроса")
    login, password, name = fields[0].strip().lower(), fields[1], fields[2].strip()
    code = data.get("code", "")
    if not isinstance(code, str) or len(code) > 32:
        raise ValueError("invalid", "неверный код входа")
    if not 1 <= len(name) <= maximum or any(unicodedata.category(c).startswith("C") for c in name):
        raise ValueError("name", "имя компьютера — от 1 до 64 знаков без управляющих")
    next_hash = data.get("rotate_to")
    if rotate and (not isinstance(next_hash, str) or not re.fullmatch(r"[0-9a-f]{64}", next_hash)):
        raise ValueError("invalid", "неверный отпечаток ключа")
    return login, password, name, code, next_hash


def device_details(card, hello, owned, android, studio, allowed, warning, verified, apk):
    if studio and hello.get("studio") is True and allowed:
        card["studio"] = studio
    if android:
        card.update(latest_version=apk["version"] if apk else None, desktop_touch=hello.get("desktop_touch", False),
                    studio_runtime="android", android_system=hello.get("android_system", False))
    elif studio and "studio_install" in hello and owned:
        card["studio_install"] = hello["studio_install"]
        if warning:
            card["studio_warning"] = warning
        elif verified:
            card["studio_verified"] = verified
    if not owned:
        card.update(shared=True, projects_root="", has_pin=False, agent_update=False, agent_update_cancel=False,
                    computer_info=False, software_versions=False, self_check=False, agent_log=False, desktop=False,
                    terminal=False, subscription_usage=False, usage_reset=False, claude_usage_reset=False,
                    opencode_usage=False, deepseek_usage=False, worktrees=False, project_create=False, chat_manage=False)
        card.pop("antigravity_usage", None)
        if isinstance(card.get("deepseek"), dict):
            card["deepseek"] = {k: v for k, v in card["deepseek"].items() if k != "settings"}
    return card


def refresh_catalog(hello, engine, data, parse):
    if engine == "claude":
        found = data.get("claude")
        parsed = parse({**hello, "t": "hello", "v": 1, "models": found.get("models"),
                        "efforts": found.get("efforts")} if isinstance(found, dict) else None)
        catalog = {"models": parsed["models"], "efforts": parsed["efforts"]}
        if catalog["models"] and "claude_installed" in parsed:
            catalog["claude_installed"] = True
        hello.update(catalog)
    elif engine == "antigravity" and engine in data and data[engine] is None:
        hello.pop(engine, None)
    else:
        catalog = parse({**hello, "t": "hello", "v": 1, engine: data.get(engine)}).get(engine)
        if catalog is None:
            hello.pop(engine, None)
        else:
            hello[engine] = catalog


def device_event_filter(before, kinds, maximum):
    where, args = ("", ()) if before is None else (" AND id < ?", (before,))
    if kinds is not None:
        wanted = kinds.split(",")
        if not 0 < len(wanted) <= maximum or not all(re.fullmatch(r"[a-z_]{1,32}", k) for k in wanted):
            raise ValueError("kinds")
        where += f" AND kind IN ({','.join('?' * len(wanted))})"
        args += tuple(wanted)
    return where, args
