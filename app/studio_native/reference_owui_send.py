"""Параметры запроса Open WebUI и файлы предыдущих сообщений."""
def owui_raster(mime) -> bool:
    """Картинка, которую модель видит как картинку (как `isRasterImageContentType` страницы Open WebUI)."""
    return isinstance(mime, str) and mime.startswith("image/") and "svg" not in mime


def owui_features(config: dict, meta: dict, ui: dict) -> dict:
    """Возможности хода — как их ставит страница Open WebUI 0.13 по умолчанию модели (`Chat.svelte`: `setDefaults`,
    `getFeatures`): возможность включена на сервере, модель её умеет и она в `defaultFeatureIds` модели. Права
    пользователя Open WebUI перепроверяет сам (`utils/middleware.py`). Чего Студия не включает: интерпретатор кода,
    исполняемый в браузере собеседника (движок `pyodide` или пустой), и веб-поиск с подтверждением на странице."""
    enabled = config.get("features") if isinstance(config.get("features"), dict) else {}
    code = config.get("code") if isinstance(config.get("code"), dict) else {}
    caps = meta.get("capabilities") if isinstance(meta.get("capabilities"), dict) else {}
    defaults = meta.get("defaultFeatureIds") if isinstance(meta.get("defaultFeatureIds"), list) else []

    def on(name: str) -> bool:
        return bool(enabled.get(f"enable_{name}")) and caps.get(name, True) is not False and name in defaults

    features: dict = {"voice": False}
    for name, model_key in (("image_generation", "imageModelId"), ("video_generation", "videoModelId")):
        chosen = meta.get(model_key)
        features[name] = ({"model": chosen} if isinstance(chosen, str) and chosen else True) if on(name) else False
    if code.get("interpreter_engine") not in (None, "", "pyodide"):
        features["code_interpreter"] = on("code_interpreter")
    always = ui.get("webSearch") == "always" and enabled.get("enable_web_search") and caps.get("web_search", True) is not False
    features["web_search"] = bool((on("web_search") or always) and not enabled.get("enable_web_search_confirmation"))
    if ui.get("memory") if ui.get("memory") is not None else enabled.get("enable_memories"):
        features["memory"] = True
    return features


def owui_tool_ids(config: dict, meta: dict, ui: dict) -> list[str]:
    """Инструменты модели (`info.meta.toolIds`, иначе выбранные пользователем `settings.tools`), как у страницы:
    `server:*` — только при включённых серверах инструментов, прочие — при включённых инструментах."""
    enabled = config.get("features") if isinstance(config.get("features"), dict) else {}
    ids = meta.get("toolIds") if isinstance(meta.get("toolIds"), list) else ui.get("tools")
    ids = [i for i in ids if isinstance(i, str)] if isinstance(ids, list) else []
    return [i for i in ids if enabled.get("enable_tool_servers" if i.startswith("server:") else "enable_tools")]


def owui_payload(config, meta, ui, turn, previous, items, modes):
    model, text, sid, chat, parent, message_id, answer_id, now = turn
    user_message = {"id": message_id, "parentId": parent, "childrenIds": [], "role": "user", "content": text,
                    "timestamp": now, "models": [model]}
    if items:
        user_message["files"] = items
    messages = [{"role": "user", "content": text}]
    if isinstance(ui.get("system"), str) and ui["system"].strip():     # системный текст пользователя — как у страницы
        messages.insert(0, {"role": "system", "content": ui["system"]})
    payload = {"stream": True, "model": model, "messages": messages, "tool_ids": owui_tool_ids(config, meta, ui),
               "features": owui_features(config, meta, ui), "session_id": sid, "id": answer_id, "parent_id": parent,
               "user_message": user_message}
    files = {item["id"]: item for item in previous}
    for item in items:
        if not owui_raster(item["content_type"]):
            files.setdefault(item["id"], item)
    if files:
        payload["files"] = list(files.values())
    if chat is None:
        payload["background_tasks"] = {"title_generation": True}
    else:
        payload["chat_id"] = chat
    params = ui.get("params") if isinstance(ui.get("params"), dict) else {}
    if params.get("tool_approval_mode") in modes:            # `full` Студия не шлёт никогда
        payload["params"] = {"tool_approval_mode": params["tool_approval_mode"]}
    return payload
