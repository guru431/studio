"""Возможности моделей подключения (спека 2026-10-21-studio-connection-check-design, раздел 6).

У каждой возможности — источник: `catalog` — встроенный перечень шлюза srvllm или s06 (то, что студия знает о нём;
страница называет его по профилю паспорта),
`metadata` — `architecture` из ответа `/models` (OpenRouter и подобные), `name` — догадка по имени
(«по названию, не проверено»), `probe` — пробный ответ прошёл. Профиль — что за сервис за адресом.
Имена возможностей — слова страницы (settings.js `CAPS`).
"""
import httpx

import connections
from studio_native import core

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
    return core.named_capabilities(model_id, NAME_RULES)


def from_metadata(raw: dict) -> "tuple[str, ...] | None":
    """`image` на входе — смотрит фото, на выходе — рисует; None — метаданных о модальностях нет."""
    return core.metadata_capabilities(raw)


def model_entry(raw) -> "dict | None":
    """Модель из ответа `/models`: id, context_length (`connections.context_size`), возможности по метаданным или по имени."""
    return core.model_entry(raw, ID_MAX, connections.CONTEXT_FIELDS, NAME_RULES)


def models(conn, listed: list[dict], slot_ids: "list[str] | None", limit: int) -> list[dict]:
    """Combine advertised model metadata with explicitly configured connection options."""
    return core.configured_models(conn.model_options, listed, slot_ids, limit)


def with_probes(entries: list[dict], probes: dict) -> list[dict]:
    """Пробный ответ прошёл — у модели возможность `chat` с источником `probe` (или `probe_browser`)."""
    return core.with_probes(entries, probes)
