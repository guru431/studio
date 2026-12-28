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


def require_media(uid: int, media_id: str) -> None:
    """Проверяется и при передаче файла источником в другой, незапертый раздел."""
    selected = RESTRICTED.get()
    if selected and RESTRICTED_UID.get() in (None, uid) and media_sections(uid, media_id) & selected:
        raise HTTPException(423, {"code": "screen_locked", "message": "студия заперта"})


def session(digest: str):
    return state.DB.execute(
        "SELECT u.screen_lock, u.screen_lock_sections, u.screen_lock_timeout, u.disabled, s.seen, s.expires, s.user_id"
        " FROM sessions s JOIN users u ON u.id = s.user_id WHERE s.digest = ?", (digest,)).fetchone()


def expired(row, now: float | None = None) -> bool:
    now = clock.NOW() if now is None else now
    return core.lock_expired(row, now, HEARTBEAT_GRACE)


def protected(row, section: str | None) -> bool:
    return core.section_protected(row, section)


def locked(digest: str, section: str | None = None) -> bool:
    row = session(digest)
    return expired(row) and protected(row, section)


def hidden(digest: str) -> set[str]:
    row = session(digest)
    if not expired(row):
        return set()
    return core.lock_selection(core.json_decode(row["screen_lock_sections"]), SECTIONS)


def scan_sections(uid: int, sid: str) -> set[str]:
    """Разделы документа «Сканов»: сам «Сканы» и тот, кто его завёл, — вложение чата (`origin = 'chat'`) и
    перевод (`translations.scan_id`). Защита любого из них закрывает текст, страницы и файлы скана."""
    row = state.DB.execute("SELECT origin FROM scans WHERE id = ? AND user_id = ?", (sid, uid)).fetchone()
    if row is None:
        return set()
    found = {"ocr"}
    if row["origin"] == "chat":
        found.add("chat")
    if state.DB.execute("SELECT 1 FROM translations WHERE user_id = ? AND scan_id = ? LIMIT 1", (uid, sid)).fetchone():
        found.add("translate")
    return found


def hidden_scans(uid: int, closed) -> tuple[str, tuple]:
    """Подзапрос id сканов закрытых разделов `closed` (как `scan_sections`, но для ленты и поиска) и его
    аргументы; нечего прятать — ('', ()). «Сканы» целиком закрывает сам маршрут/раздел, не этот подзапрос."""
    return core.hidden_records(uid, closed, False)


def hidden_translations(uid: int, closed) -> tuple[str, tuple]:
    """Перевод существующего скана сохраняет защиту исходного раздела."""
    return core.hidden_records(uid, closed, True)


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


def media_sections(uid: int, media_id: str) -> set[str]:
    """Один файл может использоваться в нескольких разделах: защищённая связь имеет приоритет.
    Файл скана (исходный PDF, PNG страниц) — разделов его документа (`scan_sections`); файл снимка
    «Поделиться» — раздела снимка: «Чат», «Агенты» или раздел записи."""
    found = {row[0] for row in state.DB.execute(*core.media_scope_query(uid, media_id, MEDIA_SOURCES))}
    for row in state.DB.execute("SELECT id FROM scans WHERE user_id = ? AND source_media_id = ?"
                                " UNION SELECT scan_id FROM scan_pages WHERE user_id = ? AND media_id = ?",
                                (uid, media_id, uid, media_id)).fetchall():
        found |= scan_sections(uid, row[0])
    shares = state.DB.execute("SELECT s.chat_id, s.item_kind, s.item_id FROM chat_share_files f"
                              " JOIN chat_shares s ON s.id = f.share_id WHERE s.user_id = ? AND f.media_id = ?",
                              (uid, media_id)).fetchall()
    related, scans = core.shared_media_scope(shares, MEDIA_SOURCES)
    found.update(related)
    for scan in scans:
        found |= scan_sections(uid, scan)
    return found


def restricted_media(assets) -> set[tuple[int, str]]:
    """Protected references for a batch of (owner, media ID) pairs in a project preview."""
    closed = RESTRICTED.get()
    viewer = RESTRICTED_UID.get()
    # auth.guard устанавливает viewer вместе с closed. Без контекста проверяем всех владельцев.
    if closed and viewer is not None:
        assets = [(uid, mid) for uid, mid in assets if uid == viewer]
    if not closed or not assets:
        return set()
    item_kinds = core.locked_item_kinds(closed, MEDIA_SOURCES)
    return {tuple(row) for row in state.DB.execute(
        core.restricted_query(closed, MEDIA_SOURCES),
        {"assets": core.json_encode(list(assets)), "closed": core.json_encode(list(closed)), "item_kinds": core.json_encode(list(item_kinds))})}


def stream_live(digest, uid, sections=None, *, chat_id=None):
    row, now = session(digest), clock.NOW()
    if not core.stream_session(row, uid, now, HEARTBEAT_GRACE, sections):
        return False
    return chat_id is None or state.DB.execute(
        "SELECT 1 FROM chats WHERE id=? AND user_id=? AND protected_used=0 AND deleted IS NULL",
        (chat_id, uid)).fetchone() is not None


CROSS_SECTION_ROUTES = {
    ("media-workbench", "send"): "chat", ("media-workbench", "transcribe"): "transcribe",
    ("transcripts", "attachments"): "chat", ("ocr", "attachments"): "chat",
}
OPEN_GET = {"/api/connections", "/api/agent/download", "/api/agent/android-release", "/api/jobs", "/api/me", "/api/me/ntfy",
            "/api/me/push", "/api/me/notify", "/api/me/storage", "/api/skills", "/api/search/models",
            "/api/sections", "/api/trash", "/api/help", "/api/help/studio", "/api/help/topics"}
OPEN_POST = {"/api/dictation", "/api/search", "/api/help/server"}


def blocks(request, uid: int, digest: str) -> bool:
    row = session(digest)
    if not expired(row):
        return False
    result = core.lock_route(request.url.path, request.method, core.json_decode(row["screen_lock_sections"]),
                             SECTIONS, CROSS_SECTION_ROUTES, OPEN_GET, OPEN_POST)
    if isinstance(result, bool):
        return result
    kind, identifier = result
    sections = scan_sections(uid, identifier) if kind == "scan" else media_sections(uid, identifier)
    return bool(sections & hidden(digest))
