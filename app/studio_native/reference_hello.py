"""Проверка полей приветствия моста без привязки устройства."""


def bridge_hello(frame, flags, catalogs, ENGINE_FEATURES, DEEPSEEK_SKIPPED, VERSION):
    ProtocolError = ValueError
    MODELS_MAX, MODEL_ID, EFFORTS, _ = catalogs["claude"]
    CODEX_EFFORTS = catalogs["codex"][2]
    OPENCODE_MODELS_MAX, OPENCODE_MODEL_ID, OPENCODE_EFFORT, _ = catalogs["opencode"]
    DEEPSEEK_MODEL_ID = catalogs["deepseek"][1]
    ACP_CATALOGS = [key for key in catalogs if key not in ("claude", "codex", "deepseek")]

    def _string(value, limit: int) -> str:
        if not isinstance(value, str) or len(value) > limit:
            raise ProtocolError("hello")
        return value


    def _codex_efforts(levels):
        if not isinstance(levels, list) or not all(isinstance(e, str) and e in CODEX_EFFORTS for e in levels):
            raise ProtocolError("hello")
        return list(dict.fromkeys(levels))


    def _deepseek(catalog) -> dict:
        """`hello.deepseek` — пределы `opencode`, свои id моделей и сводка настроек DSH человека (`settings`)."""
        if not isinstance(catalog, dict):
            raise ProtocolError("hello")
        models, efforts, settings = catalog.get("models"), catalog.get("efforts"), catalog.get("settings")
        if (not isinstance(models, list) or len(models) > OPENCODE_MODELS_MAX or not isinstance(efforts, list)
                or len(efforts) > 100 or not all(isinstance(e, str) and OPENCODE_EFFORT.fullmatch(e) for e in efforts)
                or not isinstance(settings, dict) or "profile" not in settings
                or settings["profile"] not in ("web", "desktop", None)):
            raise ProtocolError("hello")
        applied, skipped = settings.get("applied"), settings.get("skipped")
        if (not isinstance(applied, list) or len(applied) > 100 or not isinstance(skipped, list) or len(skipped) > 100
                or not all(isinstance(row, dict) and row.get("reason") in DEEPSEEK_SKIPPED for row in skipped)):
            raise ProtocolError("hello")
        out_models = []
        for model in models:
            if not isinstance(model, dict) or not isinstance(model.get("id"), str) or not DEEPSEEK_MODEL_ID.fullmatch(model["id"]):
                raise ProtocolError("hello")
            out_models.append({"id": model["id"], "label": _string(model.get("label"), 100)})
        result = {"version": _string(catalog.get("version"), 64), "models": out_models,
                  "efforts": list(dict.fromkeys(efforts)),
                  "settings": {"profile": settings["profile"], "applied": [_string(name, 100) for name in applied],
                               "skipped": [{"name": _string(row.get("name"), 100), "reason": row["reason"]}
                                           for row in skipped]}}
        if isinstance(catalog.get("defaults"), dict):
            result["defaults"] = {k: v for k, v in catalog["defaults"].items()
                                  if k in ("model", "effort", "access") and (v is None or isinstance(v, str) and len(v) <= 310)}
        return result

    def parse_hello(frame: dict) -> dict:
        """Кадр `hello` (протокол §2.1) → поля, которые студия держит; иначе `ProtocolError`."""
        if not isinstance(frame, dict) or frame.get("t") != "hello" or type(frame.get("v")) is not int \
                or frame["v"] != 1 or not isinstance(frame.get("has_pin"), bool):
            raise ProtocolError("hello")
        models, efforts = frame.get("models"), frame.get("efforts")
        if not isinstance(models, list) or len(models) > MODELS_MAX or not isinstance(efforts, list):
            raise ProtocolError("hello")
        out_models = []
        for m in models:
            if not isinstance(m, dict) or not isinstance(m.get("id"), str) or not MODEL_ID.fullmatch(m["id"]):
                raise ProtocolError("hello")
            out_models.append({"id": m["id"], "label": _string(m.get("label"), 100)})
        if not all(isinstance(e, str) and e in EFFORTS for e in efforts):
            raise ProtocolError("hello")
        result = {"cc_version": _string(frame.get("cc_version"), 64),
                  "projects_root": _string(frame.get("projects_root"), 1024),
                  "has_pin": frame["has_pin"], "models": out_models, "efforts": list(dict.fromkeys(efforts))}
        if "platform" in frame:
            if frame["platform"] not in ("win32", "darwin", "linux", "android"):
                raise ProtocolError("hello")
            result["platform"] = frame["platform"]
        if "agent_version" in frame:
            value = frame["agent_version"]
            if not isinstance(value, str) or not VERSION.fullmatch(value):
                raise ProtocolError("hello")
            result["agent_version"] = value
        for capability in flags:
            if capability in frame:
                if type(frame[capability]) is not bool:
                    raise ProtocolError("hello")
                result[capability] = frame[capability]
        if "studio_install" in frame:
            if frame["studio_install"] not in ("available", "outdated", "installing", "ready", "error"):
                raise ProtocolError("hello")
            result["studio_install"] = frame["studio_install"]
            result["studio"] = frame["studio_install"] == "ready"
        if "limits" in frame:
            limits = frame["limits"]
            images, attachments = (limits.get("images"), limits.get("attachments")) if isinstance(limits, dict) else (None, None)
            if type(images) is not int or type(attachments) is not int or not 1 <= images <= attachments <= 100:
                raise ProtocolError("hello")
            result["limits"] = {"images": images, "attachments": attachments}
        if isinstance(frame.get("defaults"), dict):
            result["defaults"] = {k: v for k, v in frame["defaults"].items() if k in ("model", "effort", "access")
                                  and (v is None or isinstance(v, str) and len(v) <= 100)}
        if "codex" in frame:
            codex = frame["codex"]
            if not isinstance(codex, dict):
                raise ProtocolError("hello")
            levels = _codex_efforts(codex.get("efforts"))
            parsed = parse_hello({"t": "hello", "v": 1, "has_pin": False, "projects_root": "",
                                  "cc_version": codex.get("version"), "models": codex.get("models"), "efforts": []})
            for raw, model in zip(codex["models"], parsed["models"]):
                if "efforts" in raw:
                    model["efforts"] = _codex_efforts(raw["efforts"])
                    levels.extend(e for e in model["efforts"] if e not in levels)
            result["codex"] = {"version": parsed["cc_version"], "models": parsed["models"],
                               "efforts": levels}
            if isinstance(codex.get("defaults"), dict):
                result["codex"]["defaults"] = {k: v for k, v in codex["defaults"].items()
                    if k in ("model", "effort", "access") and (v is None or isinstance(v, str) and len(v) <= 100)}
        for engine in ACP_CATALOGS:
            if engine not in frame:
                continue
            catalog = frame[engine]
            if not isinstance(catalog, dict):
                raise ProtocolError("hello")
            models, efforts = catalog.get("models"), catalog.get("efforts")
            if (not isinstance(models, list) or len(models) > OPENCODE_MODELS_MAX or not isinstance(efforts, list)
                    or len(efforts) > 100 or not all(isinstance(e, str) and OPENCODE_EFFORT.fullmatch(e) for e in efforts)):
                raise ProtocolError("hello")
            out_models = []
            for model in models:
                if (not isinstance(model, dict) or not isinstance(model.get("id"), str)
                        or not OPENCODE_MODEL_ID.fullmatch(model["id"])):
                    raise ProtocolError("hello")
                out_models.append({"id": model["id"], "label": _string(model.get("label"), 100)})
            if engine == "antigravity" and not out_models:
                continue
            result[engine] = {"version": _string(catalog.get("version"), 64), "models": out_models,
                              "efforts": list(dict.fromkeys(efforts))}
            features = catalog.get("features")
            if engine in ENGINE_FEATURES and isinstance(features, list):
                result[engine]["features"] = [item for item in ENGINE_FEATURES[engine] if item in features[:32]]
            if isinstance(catalog.get("defaults"), dict):
                result[engine]["defaults"] = {k: v for k, v in catalog["defaults"].items()
                    if k in ("model", "effort", "access") and (v is None or isinstance(v, str) and len(v) <= 300)}
        if "deepseek" in frame:
            result["deepseek"] = _deepseek(frame["deepseek"])
        return result

    return parse_hello(frame)
