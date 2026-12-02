"""Возможности моделей подключения (спека 2026-10-21-studio-connection-check-design, раздел 6).

У каждой возможности — источник: `catalog` — встроенный перечень шлюза srvllm или s06 (то, что студия знает о нём;
страница называет его по профилю паспорта),
`metadata` — `architecture` из ответа `/models` (OpenRouter и подобные), `name` — догадка по имени
(«по названию, не проверено»), `probe` — пробный ответ прошёл. Профиль — что за сервис за адресом.
Имена возможностей — слова страницы (settings.js `CAPS`).
"""
import fnmatch

import httpx

import connections
import model_options

PROFILES = {"api.openai.com": "openai", "openrouter.ai": "openrouter"}
ID_MAX = 200

#: догадки по имени (после последнего `/`, без регистра): первое совпавшее правило
NAME_RULES = (
    (("gpt-image-*", "dall-e-*"), ("generate", "edit")),
    (("whisper-*", "*-transcribe*"), ("transcribe", "dictation")),
    (("tts-*", "*-tts*"), ("tts",)),
    (("gpt-4o*", "gpt-4.1*", "gpt-5*", "o3*", "o4*", "claude-*", "gemini-*"), ("vision",)),
)


def profile(conn) -> str:
    if conn.s06:
        return "s06"
    if conn.kind == "srvllm":
        return "srvllm"
    return PROFILES.get(httpx.URL(conn.base_url).host, "compatible")


def by_name(model_id: str) -> tuple[str, ...]:
    name = model_id.rsplit("/", 1)[-1].lower()
    for patterns, found in NAME_RULES:
        if any(fnmatch.fnmatchcase(name, p) for p in patterns):
            return found
    return ()


def from_metadata(raw: dict) -> "tuple[str, ...] | None":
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


def model_entry(raw) -> "dict | None":
    """Модель из ответа `/models`: id, context_length (`connections.context_size`), возможности по метаданным или по имени."""
    if not isinstance(raw, dict) or not isinstance(raw.get("id"), str) or not 0 < len(raw["id"]) <= ID_MAX:
        return None
    entry = {"id": raw["id"]}
    if (length := connections.context_size(raw)) is not None:
        entry["context_length"] = length
    meta = from_metadata(raw)
    entry["caps"] = _caps(meta, "metadata") if meta is not None else _caps(by_name(raw["id"]), "name")
    return entry


def models(conn, listed: list[dict], slot_ids: "list[str] | None", limit: int) -> list[dict]:
    """Combine advertised model metadata with explicitly configured connection options."""
    out = {m["id"]: m for m in listed[:limit]}
    represented = set()
    for section, options in conn.model_options.items():
        for name, option in options.items():
            wire = model_options.api_id(conn, section, name)
            entry = {**out.get(wire, {"caps": []}), **out.get(name, {}), "id": name}
            if "capabilities" in option:
                configured = _caps(option["capabilities"], "catalog")
                entry["caps"] = list({cap["name"]: cap for cap in [*entry["caps"], *configured]}.values())
            if slot_ids is not None and section in ("photo", "video") and not option.get("format") and wire not in slot_ids:
                entry["absent"] = True
            out[name] = entry
            represented.add(wire)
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
