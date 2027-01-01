"""Область блокировки и серверная проверка доступа к разделам и общим данным."""
from contextvars import ContextVar

from fastapi import HTTPException

import clock
import state
from studio_native import core

SECTIONS = ("chat", "photo", "video", "media", "transcribe", "speech", "ocr", "translate", "cleaner", "code", "owui")
#: допуск доставки отметки: больше интервала отметок видимой вкладки (lock.js ALIVE_SEC = 15) и срока её
#: ответа (MARK_SEC = 8) — иначе таймер 0 («при возвращении») запирал бы работающую вкладку от опоздания на мгновение
HEARTBEAT_GRACE = 30
DEFAULT_TIMEOUT = 60
COMPUTER_TIMEOUT = 10800
RESTRICTED = ContextVar("studio_locked_sections", default=frozenset())
RESTRICTED_UID = ContextVar("studio_locked_user", default=None)


#: Проверяется и при передаче файла источником в другой, незапертый раздел.
require_media = core.lock_require_media
session = core.lock_session_row
expired = core.lock_session_expired


def protected(row, section: str | None) -> bool:
    return core.section_protected(row, section)


locked = core.lock_session_closed
hidden = core.lock_hidden_sections

#: Разделы документа «Сканов»: сам «Сканы» и тот, кто его завёл, — вложение чата (`origin = 'chat'`) и
#: перевод (`translations.scan_id`). Защита любого из них закрывает текст, страницы и файлы скана.
scan_sections = core.lock_scan_sections

#: Подзапрос id сканов закрытых разделов `closed` (как `scan_sections`, но для ленты и поиска) и его
#: аргументы; нечего прятать — ('', ()). «Сканы» целиком закрывает сам маршрут/раздел, не этот подзапрос.
hidden_scans = core.lock_hidden_scans

#: Перевод существующего скана сохраняет защиту исходного раздела.
hidden_translations = core.lock_hidden_translations

#: раздел → таблицы и столбцы файлов его истории; сканы и снимки «Поделиться» — отдельными запросами
#: `media_sections`. Вместе — все ссылки `media.REFERENCES` (сверяет tests/test_lock_policy.py).
MEDIA_SOURCES = {
    "chat": (("attachments", ("media_id",)), ("chat_media", ("media_id",)), ("chat_project_files", ("media_id",)), ("project_file_trash", ("media_id",))),
    "photo": (("images", ("media_id", "source_media_id", "mask_media_id")),),
    "video": (("videos", ("media_id", "source_media_id")),),
    "transcribe": (("transcripts", ("source_media_id", "result_media_id", "listen_media_id")),
                   ("transcript_files", ("media_id",))),
    "speech": (("voices", ("media_id",)), ("voice_samples", ("media_id",)), ("speeches", ("media_id", "previous_media_id"))),
    "translate": (("translations", ("source_media_id",)),),
}


#: Один файл может использоваться в нескольких разделах: защищённая связь имеет приоритет.
#: Файл скана (исходный PDF, PNG страниц) — разделов его документа (`scan_sections`); файл снимка
#: «Поделиться» — раздела снимка: «Чат», «Агенты» или раздел записи.
media_sections = core.lock_media_sections

#: Protected references for a batch of (owner, media ID) pairs in a project preview.
restricted_media = core.lock_restricted_media
stream_live = core.lock_stream_live


CROSS_SECTION_ROUTES = {
    ("media-workbench", "send"): "chat", ("media-workbench", "transcribe"): "transcribe",
    ("transcripts", "attachments"): "chat", ("ocr", "attachments"): "chat",
}
OPEN_GET = {"/api/connections", "/api/agent/download", "/api/agent/android-release", "/api/jobs", "/api/me", "/api/me/ntfy",
            "/api/me/push", "/api/me/notify", "/api/me/storage", "/api/skills", "/api/search/models",
            "/api/sections", "/api/trash", "/api/help", "/api/help/studio", "/api/help/topics"}
OPEN_POST = {"/api/dictation", "/api/search", "/api/help/server"}


blocks = core.lock_blocks_request
