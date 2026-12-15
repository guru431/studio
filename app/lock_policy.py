"""Область блокировки и серверная проверка доступа к разделам и общим данным."""
import json
from contextvars import ContextVar

from fastapi import HTTPException

import clock
import state

SECTIONS = ("chat", "photo", "video", "media", "transcribe", "speech", "ocr", "translate", "cleaner", "code", "owui")
#: допуск доставки отметки: больше интервала отметок видимой вкладки (lock.js ALIVE_SEC = 15) и срока её
#: ответа (MARK_SEC = 8) — иначе таймер 0 («при возвращении») запирал бы работающую вкладку от опоздания на мгновение
HEARTBEAT_GRACE = 30
DEFAULT_TIMEOUT = 60
COMPUTER_TIMEOUT = 10800
RESTRICTED = ContextVar("studio_locked_sections", default=frozenset())


def require_media(uid: int, media_id: str) -> None:
    """Проверяется и при передаче файла источником в другой, незапертый раздел."""
    selected = RESTRICTED.get()
    if selected and media_sections(uid, media_id) & selected:
        raise HTTPException(423, {"code": "screen_locked", "message": "студия заперта"})


def session(digest: str):
    return state.DB.execute(
        "SELECT u.screen_lock, u.screen_lock_sections, u.screen_lock_timeout, u.disabled, s.seen, s.expires, s.user_id"
        " FROM sessions s JOIN users u ON u.id = s.user_id WHERE s.digest = ?", (digest,)).fetchone()


def expired(row, now: float | None = None) -> bool:
    now = clock.NOW() if now is None else now
    return bool(row and row["screen_lock"] and
                (row["seen"] is None or now - row["seen"] > row["screen_lock_timeout"] + HEARTBEAT_GRACE))


def protected(row, section: str | None) -> bool:
    selected = json.loads(row["screen_lock_sections"])
    return "*" in selected or section == "security" or section in selected


def locked(digest: str, section: str | None = None) -> bool:
    row = session(digest)
    return expired(row) and protected(row, section)


def hidden(digest: str) -> set[str]:
    row = session(digest)
    if not expired(row):
        return set()
    selected = set(json.loads(row["screen_lock_sections"]))
    return set(SECTIONS) if "*" in selected else selected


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
    parts, args = [], []
    if "chat" in closed:
        parts.append("SELECT id FROM scans WHERE user_id = ? AND origin = 'chat'")
        args.append(uid)
    if "translate" in closed:
        parts.append("SELECT scan_id FROM translations WHERE user_id = ? AND scan_id IS NOT NULL")
        args.append(uid)
    return " UNION ".join(parts), tuple(args)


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
    found = {row[0] for row in state.DB.execute(
        "SELECT j.section FROM mcp_section_files f JOIN mcp_section_jobs j ON j.id = f.job_id"
        " WHERE f.user_id = ? AND f.media_id = ?"
        " UNION SELECT section FROM mcp_gallery_trash WHERE user_id = ? AND ? IN (media_id, source_media_id)",
        (uid, media_id, uid, media_id))}
    found.update(row[0] for row in state.DB.execute(
        "SELECT source_section FROM chat_project_files WHERE user_id = ? AND media_id = ? AND source_section IS NOT NULL"
        " UNION SELECT source_section FROM project_file_trash WHERE user_id = ? AND media_id = ? AND source_section IS NOT NULL",
        (uid, media_id, uid, media_id)))
    for section, tables in MEDIA_SOURCES.items():
        for table, columns in tables:
            where = " OR ".join(f"{column} = ?" for column in columns)
            if state.DB.execute(f"SELECT 1 FROM {table} WHERE user_id = ? AND ({where}) LIMIT 1",
                                (uid, *([media_id] * len(columns)))).fetchone():
                found.add(section)
                break
    for row in state.DB.execute("SELECT id FROM scans WHERE user_id = ? AND source_media_id = ?"
                                " UNION SELECT scan_id FROM scan_pages WHERE user_id = ? AND media_id = ?",
                                (uid, media_id, uid, media_id)).fetchall():
        found |= scan_sections(uid, row[0])
    for row in state.DB.execute("SELECT s.chat_id, s.item_kind, s.item_id FROM chat_share_files f"
                                " JOIN chat_shares s ON s.id = f.share_id WHERE s.user_id = ? AND f.media_id = ?",
                                (uid, media_id)).fetchall():
        if row["item_kind"] == "scans":
            found |= scan_sections(uid, row["item_id"])
        elif row["item_kind"] == "speech_chats":    # чат «Озвучки» (шаг 82): mp3 его записей
            found.add("speech")
        elif row["item_kind"]:      # снимок записи раздела (chat_shares.ITEMS) — раздел её таблицы
            found |= {section for section, tables in MEDIA_SOURCES.items()
                      if any(table == row["item_kind"] for table, _ in tables)}
        else:
            found.add("chat" if row["chat_id"] else "code")
    return found


def restricted_media(assets) -> set[tuple[int, str]]:
    """Protected references for a batch of (owner, media ID) pairs in a project preview."""
    closed = RESTRICTED.get()
    if not closed or not assets:
        return set()
    item_kinds = {table for section in closed for table, _ in MEDIA_SOURCES.get(section, ())}
    if "speech" in closed:
        item_kinds.add("speech_chats")
    queries = [
        "SELECT w.* FROM wanted w JOIN chat_project_files f ON f.user_id = w.uid AND f.media_id = w.mid"
        " WHERE f.source_section IN closed",
        "SELECT w.* FROM wanted w JOIN project_file_trash f ON f.user_id = w.uid AND f.media_id = w.mid"
        " WHERE f.source_section IN closed",
        "SELECT w.* FROM wanted w JOIN mcp_section_files f ON f.user_id = w.uid AND f.media_id = w.mid"
        " JOIN mcp_section_jobs j ON j.id = f.job_id WHERE j.section IN closed",
        "SELECT w.* FROM wanted w JOIN mcp_gallery_trash g ON g.user_id = w.uid"
        " AND w.mid IN (g.media_id, g.source_media_id) WHERE g.section IN closed",
        "SELECT w.* FROM wanted w JOIN locked_scans s ON s.user_id = w.uid AND s.source_media_id = w.mid",
        "SELECT w.* FROM wanted w JOIN scan_pages p ON p.media_id = w.mid AND p.user_id = w.uid"
        " JOIN locked_scans s ON s.id = p.scan_id AND s.user_id = w.uid",
        "SELECT w.* FROM wanted w JOIN chat_share_files f ON f.media_id = w.mid"
        " JOIN chat_shares s ON s.id = f.share_id AND s.user_id = w.uid"
        " WHERE (s.item_kind = 'scans' AND s.item_id IN (SELECT id FROM locked_scans WHERE user_id = w.uid))"
        " OR s.item_kind IN (SELECT value FROM json_each(:item_kinds))"
        " OR (COALESCE(s.item_kind, '') = '' AND CASE WHEN COALESCE(s.chat_id, '') != ''"
        " THEN 'chat' ELSE 'code' END IN closed)",
    ]
    for section in closed:
        for table, columns in MEDIA_SOURCES.get(section, ()):
            keys = ", ".join(f"r.{col}" for col in columns)
            queries.append(f"SELECT w.* FROM wanted w JOIN {table} r ON r.user_id = w.uid AND w.mid IN ({keys})")
    return {tuple(row) for row in state.DB.execute(
        "WITH wanted(uid, mid) AS (SELECT value ->> 0, value ->> 1 FROM json_each(:assets)),"
        " closed(section) AS (SELECT value FROM json_each(:closed)), locked_scans AS ("
        " SELECT s.id, s.user_id, s.source_media_id FROM scans s WHERE s.user_id IN (SELECT uid FROM wanted)"
        " AND ('ocr' IN closed OR ('chat' IN closed AND s.origin = 'chat')"
        " OR ('translate' IN closed AND EXISTS (SELECT 1 FROM translations t"
        " WHERE t.user_id = s.user_id AND t.scan_id = s.id)))) "
        + " UNION ".join(queries),
        {"assets": json.dumps(list(assets)), "closed": json.dumps(list(closed)), "item_kinds": json.dumps(list(item_kinds))})}


def blocks(request, uid: int, digest: str) -> bool:
    row = session(digest)
    if not expired(row):
        return False
    if protected(row, None):
        return True
    path = request.url.path.rstrip("/")
    pieces = path.split("/")
    head = pieces[2] if len(pieces) > 2 else ""
    section = {"chats": "chat", "chat-projects": "chat", "mcp": "chat", "attachments": "chat", "roles": "chat", "memory": "chat", "knowledge": "chat",
               "images": "photo", "presets": "photo", "videos": "video", "transcripts": "transcribe", "transcribe": "transcribe",
               "voices": "speech", "speeches": "speech", "speech": "speech", "ocr": "ocr",
               "translate": "translate", "cleaner": "cleaner", "code": "code", "agents": "code", "owui": "owui",
               "media-workbench": "media"}.get(head)
    if path == "/api/cleaner/manual/access" and request.method != "GET":
        return True
    if section == "ocr" and not protected(row, section) and len(pieces) > 3:
        return bool(scan_sections(uid, pieces[3]) & hidden(digest))     # документ закрытого чата или перевода
    if head == "media-workbench" and path.endswith("/send"):
        return protected(row, "media") or protected(row, "chat")
    if section is not None:
        return protected(row, section)
    if path.startswith("/api/mcp-tools/servers/"):
        return True  # настройка моделей подключения затрагивает разные разделы
    if head in ("sections", "mcp-tools") and len(pieces) > 3:
        return protected(row, pieces[3])
    if head == "media" and len(pieces) > 3 and pieces[3] != "archives":
        return bool(media_sections(uid, pieces[3]) & hidden(digest))
    # Общие выгрузки, управление защитой, сессиями и ключами не должны обходить закрытый раздел; изменение
    # уведомлений (ntfy, push) увело бы на чужое устройство события закрытых разделов, изменение подключений
    # (адрес, ключ, разделы) — переписку закрытого раздела на чужой сервер. Каждый маршрут /api/*
    # отнесён к разделу, закрываемым или открытым явно — реестр в tests/test_lock_policy.py.
    # Корзина: список (`GET /api/trash`) прячет закрытые разделы сам, а «Вернуть» и «Удалить навсегда» любой
    # записи закрыты, пока заперт хоть один раздел — записи разных разделов на одном адресе; так же «Очистить
    # корзину» и перенос неудачных из «Хранилища». «Мои файлы» на MCP (my_files.py) — результаты инструментов любых
    # разделов в одной папке: закрыты, пока заперт хоть один раздел.
    return (path.startswith(("/api/me/export", "/api/media/archives", "/api/passkeys", "/api/admin", "/api/trash/",
                             "/api/my-files",
                             "/api/me/sessions", "/api/me/security-events", "/api/me/access", "/api/me/email",
                             "/api/me/totp", "/api/me/login-notice", "/api/me/yandex-disk"))
            or path in ("/api/history", "/api/me/account", "/api/me/screen-lock", "/api/me/pin", "/api/me/password", "/api/me/emergency",
                        "/api/me/password-reset", "/api/me/storage/failed")
            or (path in ("/api/me", "/api/me/ntfy", "/api/me/ntfy/test", "/api/me/push", "/api/me/notify", "/api/me/exa-key")
                and request.method != "GET")
            or (head == "connections" and request.method != "GET")
            # навыки: чтение открыто (кнопки пустого чата, как `GET /api/me`), правка — как `PATCH /api/me`
            or (head == "skills" and request.method != "GET")
            or (head == "connections" and path.endswith("/token") and protected(row, "chat")))
