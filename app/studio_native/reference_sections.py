"""Выбор и показ уже разрешённых моделей разделов."""


def section_default(eligible, row):
    first = None
    for link in eligible:
        if row is not None and link.connection.id == row["connection_id"] and row["model"] in link.models:
            return link.connection, row["model"]
        if first is None:
            first = (link.connection, link.models[0])
    return first


def section_pair(available, chosen, connection_id, model):
    found = sorted(available, key=lambda link: chosen is None or link.connection.id != chosen[0].id)
    if connection_id is not None:
        found = [link for link in found if link.connection.id == connection_id]
    if not model and found:
        model = chosen[1] if chosen and chosen[0].id == connection_id else (found[0].models or ("",))[0]
    link = next((link for link in found if model and model in link.models), None)
    return (link.connection, model) if link is not None else None


def checked_models(models, limit, maximum):
    out = []
    for raw in models:
        model = raw.strip() if isinstance(raw, str) else ""
        if (not model or len(model) > limit or model in out
                or any(ord(char) < 32 or 0xD800 <= ord(char) <= 0xDFFF for char in model)):
            raise ValueError(f"модель — от 1 до {limit} знаков, без повторов")
        out.append(model)
    if len(out) > maximum:
        raise ValueError(f"отмечено больше {maximum} моделей")
    return out


def section_catalog(options, ids):
    return [model for model in ids
            if options.get(model, {}).get("format") not in ("description", "upscale_fast", "upscale_restore")]


def slot_models(ids, options, sibling):
    own_ids = {option.get("api_id") or model for model, option in options.items()}
    other_ids = {option.get("api_id") or model for model, option in sibling.items()}
    return [model for model in ids if model in own_ids or model not in other_ids]


def section_fields(section, models, options, kind, proxied, s06):
    result = {"model_labels": {m: options[m]["label"] for m in models if options.get(m, {}).get("label")}}
    if section == "photo":
        def permits(model, capability):
            capabilities = options.get(model, {}).get("capabilities")
            return kind == "srvllm" and (capabilities is None or capability in capabilities)

        result["strength_models"] = [m for m in models if kind == "srvllm"
                                     and "strength" in options.get(m, {}).get("capabilities", ())]
        result["mask_models"] = [m for m in models if permits(m, "mask")]
        sizes = {m: options[m]["image_sizes"] for m in models if options.get(m, {}).get("image_sizes")}
        if sizes:
            result["image_sizes"] = sizes
        result["seed_models"] = [m for m in models if permits(m, "seed")]
        descriptions = [option for option in options.values() if option.get("format") == "description"]
        result["operations"] = [
            *[cap for cap in ("describe", "translate") if any(cap in option.get("capabilities", ()) for option in descriptions)],
            *[op for op in ("upscale_fast", "upscale_restore") if any(o.get("format") == op for o in options.values())],
        ] if kind == "srvllm" and proxied else []
    if section == "video":
        result["video_options"] = {m: {"native": options[m].get("format") == "video_native",
                                       "fixed_seconds": options[m].get("fixed_seconds")}
                                   for m in models if m in options}
    if section in ("transcribe", "dictation"):
        result["russian_only"] = [m for m in models if "dictation_ru" in options.get(m, {}).get("capabilities", ())]
    if section == "speech":
        result["preset_voices"] = {m: options[m]["voices"] for m in models
                                   if kind == "openai" and not s06 and options.get(m, {}).get("voices")}
    return result


def section_caps(granted, models, options):
    caps = {model["id"]: [cap["name"] for cap in model["caps"]] for model in granted}
    caps.update({m: options[m]["capabilities"] for m in models if "capabilities" in options.get(m, {})})
    return caps


def card_jobs(photos, videos, stages, chats, labels, now, add):
    text, queued_scan, queued_translation, scanning = labels
    transcripts, speeches, scans, translations = stages
    for job_id, job in photos.items():
        if job.finished_at is None and job.state == "working":
            add("photo", job_id, job.conn, job.kind if job.kind in text else "image", job.model, "maybe", job.started)
    for row, conn in videos:
        add("video", row["id"], conn, "video", row["model"], "busy" if row["state"] == "in_progress" else "queued",
            row["created"])
    for job_id, job in transcripts.items():
        if job.stage in ("распознаю", "жду карту"):
            add("transcribe", job_id, job.conn, "transcript", None, "wait" if job.stage == "жду карту" else "busy",
                job.stage_at)
    for job_id, job in speeches.items():
        if job.stage.startswith(("озвучиваю", "жду карту")):
            add("speech", job_id, job.conn, "speech", None, "wait" if job.stage.startswith("жду") else "busy",
                job.stage_at)
    for job_id, job in scans.items():
        if job.stage not in (queued_scan, "готовлю страницы"):
            add("ocr", job_id, job.conn, "scan", None, "wait" if job.stage == "жду карту" else "busy", job.stage_at)
    for job_id, job in translations.items():
        if job.stage in (queued_translation, "готовлю") or job.stage.startswith(scanning):
            continue
        if job.stage == "распознаю снимок":
            add("translate", job_id, job.ocr_conn, "scan", None, "busy", job.stage_at)
        else:
            add("translate", job_id, job.conn, "translate", None, "wait" if job.stage == "жду карту" else "busy",
                job.stage_at, job.model)
    current = now()
    for message_id, stream in chats.items():
        wait = stream.card_wait
        add("chat", message_id, stream.conn, "chat", stream.model, "busy" if wait is None else "wait",
            current if wait is None else wait[0], stream.model)
