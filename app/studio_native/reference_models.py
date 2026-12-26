"""Списки и паспорта моделей. Эталон разработки без сборки Rust."""
import fnmatch


def context_size(raw, names) -> int | None:
    """Предел контекста модели из записи списка моделей: первое из CONTEXT_FIELDS — целое больше нуля."""
    for fields in (raw, raw.get("model_info")):
        if isinstance(fields, dict):
            for name in names:
                value = fields.get(name)
                if type(value) is int and value > 0:
                    return value
    return None


def model_items(data, names, catalogue) -> list[dict]:
    """Записи `data` списка моделей — `{"id"[, "context_length"]}`; прочее пропускается."""
    items = []
    for m in data if isinstance(data, list) else []:
        if isinstance(m, dict) and isinstance(m.get("id"), str):
            item = {"id": m["id"]}
            if parameters := catalogue(m.get("parameters")):
                item["parameters"] = parameters
            if (length := context_size(m, names)) is not None:
                item["context_length"] = length
            items.append(item)
    return items


def resolve_aliases(items, services, catalogue):
    if not isinstance(services, list):
        return items
    engine = next((s for s in services if isinstance(s, dict) and s.get("service") == "vllm"
                   and s.get("available") is True), {})
    alias = engine.get("client_alias")
    active = engine.get("models")
    if not isinstance(alias, str) or not isinstance(active, list) or alias not in active:
        return items
    aliases = [alias, engine.get("gateway_fast_alias")]
    raw_parameters = engine.get("model_parameters")
    if isinstance(raw_parameters, dict):
        for item in items:
            if parameters := catalogue(raw_parameters.get(item["id"])):
                item["parameters"] = {**item.get("parameters", {}), **parameters}
    limits = engine.get("limits")
    window = limits.get("context_window") if isinstance(limits, dict) else None
    if type(window) is not int or window <= 0:
        # Older /limits returns the loaded IDs; /v1/models gives the version's own window.
        versions = [name for name in active if isinstance(name, str) and name not in aliases]
        if len(versions) != 1:
            return items
        window = next((m.get("context_length") for m in items if m["id"] == versions[0]), None)
    if window:
        for item in items:
            if item["id"] in aliases:
                item["context_length"] = window
    return items


def discovered_models(options, ids):
    """Prefer a configured display ID when the provider exposes its wire ID."""
    names = {option.get("api_id") or model: model for model, option in options.items()}
    return list(dict.fromkeys(names.get(model, model) for model in ids))


def named_capabilities(model_id, rules) -> tuple[str, ...]:
    name = model_id.rsplit("/", 1)[-1].lower()
    for patterns, found in rules:
        if any(fnmatch.fnmatchcase(name, p) for p in patterns):
            return found
    return ()


def metadata_capabilities(raw: dict) -> "tuple[str, ...] | None":
    """`image` на входе — смотрит фото, на выходе — рисует; None — метаданных о модальностях нет."""
    arch = raw.get("architecture")
    if not isinstance(arch, dict):
        return None
    ins, outs = arch.get("input_modalities"), arch.get("output_modalities")
    if not isinstance(ins, list) and not isinstance(outs, list):
        return None
    return tuple(c for c, have in (("vision", isinstance(ins, list) and "image" in ins),
                                   ("generate", isinstance(outs, list) and "image" in outs)) if have)


def _caps(names, source: str) -> list[dict]:
    return [{"name": n, "source": source} for n in names]


def model_entry(raw, limit, names, rules) -> "dict | None":
    """Модель из ответа `/models`: id, context_length (`connections.context_size`), возможности по метаданным или по имени."""
    if not isinstance(raw, dict) or not isinstance(raw.get("id"), str) or not 0 < len(raw["id"]) <= limit:
        return None
    entry = {"id": raw["id"]}
    if (length := context_size(raw, names)) is not None:
        entry["context_length"] = length
    meta = metadata_capabilities(raw)
    entry["caps"] = _caps(meta, "metadata") if meta is not None else _caps(named_capabilities(raw["id"], rules), "name")
    return entry


def passport_entries(data, limit, fields, rules, maximum):
    return [entry for row in (data if isinstance(data, list) else [])
            if (entry := model_entry(row, limit, fields, rules))][:maximum]


def configured_models(config, listed: list[dict], slot_ids: "list[str] | None", limit: int) -> list[dict]:
    """Combine advertised model metadata with explicitly configured connection options."""
    out = {m["id"]: m for m in listed[:limit]}
    represented, keep = set(), set()
    for section, options in config.items():
        for name, option in options.items():
            wire = option.get("api_id") or name
            entry = {**out.get(wire, {"caps": []}), **out.get(name, {}), "id": name}
            if "capabilities" in option:
                configured = _caps(option["capabilities"], "catalog")
                entry["caps"] = list({cap["name"]: cap for cap in [*entry["caps"], *configured]}.values())
            if slot_ids is not None and section in ("photo", "video") and not option.get("format") and wire not in slot_ids:
                entry["absent"] = True
            out[name] = entry
            represented.add(wire)
            keep.add(name)
            if option.get("format") in ("description", "upscale_fast", "upscale_restore"):
                keep.add(wire)
    for model in represented - keep:
        out.pop(model, None)
    if slot_ids is not None:
        for model in slot_ids[:limit]:
            if model not in represented:
                out.setdefault(model, {"id": model, "caps": []})
    return list(out.values())


def _probed(probe: dict) -> str:
    """Источник возможности по пробе: сервер — `probe`, браузер (его слова) — `probe_browser`."""
    return "probe_browser" if probe.get("source") == "browser" else "probe"


def with_probes(entries: list[dict], probes: dict) -> list[dict]:
    """Пробный ответ прошёл — у модели возможность `chat` с источником `probe` (или `probe_browser`)."""
    for entry in entries:
        entry["caps"] = [c for c in entry["caps"] if c["source"] not in ("probe", "probe_browser")]
        if (probes.get(entry["id"]) or {}).get("ok"):
            entry["caps"].append({"name": "chat", "source": _probed(probes[entry["id"]])})
    have = {e["id"] for e in entries}
    return entries + [{"id": m, "caps": [{"name": "chat", "source": _probed(p)}]}
                      for m, p in probes.items() if p.get("ok") and m not in have]
