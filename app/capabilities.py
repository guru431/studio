"""Возможности моделей подключения (спека 2026-10-21-studio-connection-check-design, раздел 6).

У каждой возможности — источник: `catalog` — встроенный перечень шлюза srvllm или s06 (то, что студия знает о нём;
страница называет его по профилю паспорта),
`metadata` — `architecture` из ответа `/models` (OpenRouter и подобные), `name` — догадка по имени
(«по названию, не проверено»), `probe` — пробный ответ прошёл. Профиль — что за сервис за адресом.
Имена возможностей — слова страницы (settings.js `CAPS`).
"""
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


profile = core.model_provider_profile
by_name = core.model_capabilities_by_name
model_entry = core.model_catalog_entry
models = core.model_capability_list
with_probes = core.with_probes
