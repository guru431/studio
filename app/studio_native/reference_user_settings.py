"""Изменения профиля, выбор помощников и состав групп доступа."""
import unicodedata


def agent_choices(value, models, fallback, studio_efforts, codex_efforts, access):
    if value is None or any(engine == "claude" and choice.effort not in
                           (None, "low", "medium", "high", "xhigh", "max") for engine, choice in value.items()):
        raise ValueError("code_defaults")
    for engine, choice in value.items():
        if engine == "studio" and (choice.model is not None or choice.effort not in (None, *studio_efforts)):
            raise ValueError("studio")
        if choice.model is not None and not (models.get(engine) or fallback).fullmatch(choice.model):
            raise ValueError("model")
        if engine == "codex" and choice.effort is not None and choice.effort not in codex_efforts:
            raise ValueError("effort")
        if choice.access is not None and choice.access not in access[engine]:
            raise ValueError("access")
    return value


def profile_patch(body, themes, accents, sections, modes):
    sent = body.model_fields_set
    changes = {}
    if "name" in sent:
        name = (body.name or "").strip()
        if not name or any(unicodedata.category(char).startswith("C") for char in name):
            raise ValueError("name", "Введите имя без управляющих символов.")
        changes["name"] = name
    if "timezone" in sent:
        if body.timezone is None:
            raise ValueError("timezone", "укажите часовой пояс")
        changes["timezone"] = body.timezone
    if "computer_pin_timeout" in sent:
        if body.computer_pin_timeout is None:
            raise ValueError("timeout", "укажите таймер PIN компьютера")
        changes["computer_pin_timeout"] = body.computer_pin_timeout
    if "theme" in sent:
        if body.theme not in themes:
            raise ValueError("theme", "тема — auto, dark или light")
        changes["theme"] = body.theme
    if "accent" in sent and (not isinstance(body.accent, str) or body.accent not in accents):
        raise ValueError("accent", "акцент — " + ", ".join(accents))
    update_views = "views" in sent or "accent" in sent or body.model_source_order is not None
    update_defaults = "code_defaults" in sent
    if body.memory_on is not None:
        changes["memory_on"] = int(body.memory_on)
    views = None
    if update_views:
        if "views" in sent and (body.views is None or any(k not in sections or v not in modes for k, v in body.views.items())):
            raise ValueError("views", "вид ленты — preview, tiles или table у photo, video и speech")
        views = dict(body.views or {})
        if "accent" in sent:
            views["accent"] = body.accent
    choices = {k: v.model_dump(exclude_unset=True) for k, v in body.code_defaults.items()} if update_defaults else None
    return changes, views, choices


def access_groups(rows):
    groups = {}
    for row in rows:
        ident = row["id"]
        if ident not in groups:
            group = {"id": ident, "name": row["name"], "members": []}
            if row["system_key"] is not None:
                group.update(fixed=True, system_key=row["system_key"])
            groups[ident] = group
        if row["user_id"] is not None:
            groups[ident]["members"].append(row["user_id"])
    return list(groups.values())


def access_tools(rows):
    tools = {}
    for tool, group in rows:
        values = tools.setdefault(tool, [])
        if group is not None:
            values.append(group)
    return tools
