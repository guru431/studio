"""«В работе» (спека 2026-10-21-studio-jobs-panel): свои задания всех разделов одним списком.

`GET /api/jobs?since=<время>` → `{now, running, finished, push}` (`push` — подписка этой сессии). Идущие — картинки `working`,
`cancelling` и `queued` (серия), описания и переводы промпта «Фото» (только память `images.JOBS`), ролики `queued`/`in_progress`, расшифровки и озвучки `working`/`queued`,
распознавания (кроме сканов перевода и уже отправленного хода чата — `ocr.SERVED`) и переводы
`queued`/`working`/`cancelling`,
ответы чата через сервер (`streaming`, `via='server'`); готовые — закончившиеся не раньше `since` и
начала окна `window_start`: час по умолчанию, `seen` расширяет окно до последнего просмотра (до суток).
Строк не больше FINISHED_MAX; ответ чата через сервер — из памяти `chat.ANSWERED` (ответ с
рассуждением или в очереди за картой бывает долгим — как задание раздела).
`since` — `now` прошлого ответа: часы устройства не участвуют; граница включена — задание, кончившееся
в тот же миг, не теряется, повтор страница отсекает по id. У идущих — `cancel`: адрес отмены своего раздела
(чат — остановка ответа), им пользуется «Отменить» панели; блокировка раздела закрывает его, как любой запрос.
Идущее, что ждёт карту шлюза, несёт `card` (card.py): вид задания на карте, примерно минут, сколько ждущих раньше —
чужие задания только видом и числами.

Только база (строки своего `user_id`, индексы `*_user_created` и `messages_streaming`) и память
модулей (`detail` идущих — те же слова, что у раздела). Ни одного запроса к шлюзу. Журнал — ничего:
названия записей, имена файлов и тексты не пишутся.
"""
import asyncio
from math import isfinite

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

import auth

import bridge
import card
import chat
import chat_pending
import project_access
import protected_policy
import clock
import lock_policy
import images
import media_spool
import mcp_sections
import ocr
import owui_link
import push
import speeches
import state
import transcripts
import translate
import videos

router = APIRouter(prefix="/api/jobs")

JOBS_RECENT_SEC = 3600
JOBS_VISIT_MAX_SEC = chat.ANSWERED_SEC
FINISHED_MAX = 50
SPEECH_TITLE = 40
#: подписи моделей картинок — копия общей таблицы страницы (static/js/models.js), сверяет tests/test_docs.py
MODEL_NAMES = {"lustify": "Lustify", "flux": "FLUX", "snofs": "SNOFS Krea 2", "big-love": "Big Love Eryn1",
               "fineview": "FineView QW21", "muse": "Muse 3.5 Krea 2", "jib-moss": "Jib Mix Moss V2",
               "fineporn": "FinePorn v5", "moody-krea": "Moody Krea v8"}
#: строки описания и перевода промпта «Фото» (`images.TEXT_KINDS`)
TEXT_TITLES = {"description": "Описание фото", "translation": "Перевод промпта"}
STATES = {"done": "done", "error": "error", "failed": "error", "cancelled": "cancelled"}
TERMINAL = tuple(STATES)
RUNNING = {"images": ("working", "cancelling", "queued"), "videos": ("queued", "in_progress"),
           "transcripts": ("working", "queued", "cancelling"), "scans": ocr.RUNNING,
           "translations": translate.RUNNING, "speeches": ("working", "queued", "cancelling")}


def _workbench_jobs(uid=None):
    root = media_spool.root()
    if root is None or not root.is_dir():
        return
    for folder in media_spool.jobs(root):
        job = media_spool.read(folder / "job.json", {})
        if "owner" not in job or (uid is not None and job["owner"] != uid) or (folder / "purge").exists():
            continue
        status = media_spool.status(folder)
        if status.get("state") in ("queued", "running", "done", "cancelled", "failed"):
            yield folder, job, status


def active_users(now: float) -> set[int]:
    """Only account IDs, with the same state predicates as the job list. No bridge or upstream calls."""
    queries = [f"SELECT 1 FROM {table} WHERE user_id = u.id AND deleted IS NULL"
               f" AND state IN ({', '.join('?' for _ in statuses)})" for table, statuses in RUNNING.items()]
    queries.extend(("SELECT 1 FROM messages m JOIN chats c ON c.id = m.chat_id WHERE c.user_id = u.id"
                    " AND c.deleted IS NULL AND m.status = 'streaming' AND (m.via = 'server' OR m.alive_at > ?)",
                    "SELECT 1 FROM mcp_section_jobs WHERE user_id = u.id AND status IN ("
                    + ', '.join('?' for _ in mcp_sections.GALLERY_ACTIVE) + ')'))
    args = (*(status for statuses in RUNNING.values() for status in statuses), now - chat.ALIVE_SEC,
            *sorted(mcp_sections.GALLERY_ACTIVE))
    users = {row[0] for row in state.DB.execute("SELECT u.id FROM users u WHERE EXISTS ("
                                                + " UNION ALL ".join(queries) + ")", args)}
    users.update(job.user_id for job in images.JOBS.values() if job.kind in images.TEXT_KINDS and job.finished_at is None)
    users.update(link.acc.user_id for link in owui_link.LINKS.values() if link.turns)
    for (aid, _, _chat), turn in bridge.INITIATORS.items():
        if (link := bridge.LINKS.get(aid)) is not None:
            users.add(link.user_id if turn.user_id is None else turn.user_id)
    users.update(job["owner"] for _, job, status in _workbench_jobs() if status["state"] in media_spool.ACTIVE)
    return users


#: «Отменить» идущей и ждущей строки — обычный адрес отмены раздела (защита раздела — та же: 423)
CANCEL = {"photo": "/api/images/{}/cancel", "video": "/api/videos/{}/cancel", "transcribe": "/api/transcripts/{}/cancel",
          "ocr": "/api/ocr/{}/cancel", "translate": "/api/translate/{}/cancel", "speech": "/api/speeches/{}/cancel"}


def _item(section: str, row, title: str, detail: str, href: str) -> dict:
    finished = row["finished"]
    state_ = STATES.get(row["state"], "running") if finished is not None else "running"
    out = {"section": section, "id": row["id"], "state": state_, "title": title, "detail": detail,
           "started": row["created"], "finished": finished, "href": href}
    if finished is None:
        out["cancel"] = CANCEL[section].format(row["id"])
        _card(out, section, row["id"])
    return out


def _card(item: dict, section: str, job_id: str) -> None:
    """Задание ждёт карту — `card` (card.info: вид держащего, примерно минут, сколько ждущих раньше)."""
    if (queue := card.info(section, job_id)) is not None:
        item["card"] = queue


def _rows(table: str, uid: int, running: tuple, after: float, columns: str = "*",
          hidden: tuple[str, tuple] = ("", ())) -> tuple[list, list]:
    """Идущие и готовые после `after` строки таблицы истории пользователя; `hidden` — подзапрос id, которых
    не показывать, и его аргументы (`lock_policy.hidden_scans`). Записи корзины (`deleted`) — мимо."""
    sub, sub_args = hidden
    skip = " AND deleted IS NULL" + (f" AND id NOT IN ({sub})" if sub else "")
    marks = ", ".join("?" * len(running))
    going = state.DB.execute(f"SELECT {columns} FROM {table} WHERE user_id = ? AND state IN ({marks}){skip}"
                             " ORDER BY created DESC", (uid, *running, *sub_args)).fetchall()
    ends = ", ".join("?" * len(TERMINAL))
    done = state.DB.execute(f"SELECT {columns} FROM {table} WHERE user_id = ? AND state IN ({ends}) AND finished >= ?"
                            f"{skip} ORDER BY finished DESC LIMIT ?",
                            (uid, *TERMINAL, after, *sub_args, FINISHED_MAX)).fetchall()
    return going, done


def _photo(uid: int, after: float) -> list:
    going, done = _rows("images", uid, RUNNING["images"], after)
    out = []
    for row in going + done:
        job = images.JOBS.get(row["id"])
        detail = job.detail if job is not None and row["finished"] is None else row["detail"]
        kind = "Правка" if row["kind"] == "edit" else "Картинка"
        item = _item("photo", row, f"{kind} · {MODEL_NAMES.get(row['model'], row['model'])}", detail,
                     f"photo?id={row['id']}")
        item["started"] = images.started(row)        # строка серии — с перехода в работу, не с создания
        out.append(item)
    return out


def _photo_text(uid: int, after: float) -> list:
    """Описания и переводы промпта — из памяти `images.JOBS` (в истории их нет, текст сюда не идёт): идущие — с
    «Отменить», кончившиеся после `after` — пока задание помнится. «Открыть» — раздел: он сам покажет окно задания
    (`images.current_text`)."""
    out = []
    for job in list(images.JOBS.values()):
        if job.user_id != uid or job.kind not in images.TEXT_KINDS or (job.finished_at or after) < after:
            continue
        item = {"section": "photo", "id": job.id, "kind": job.kind, "title": TEXT_TITLES[job.kind],
                "state": "running" if job.finished_at is None else STATES[job.state], "detail": job.detail,
                "started": job.started, "finished": job.finished_at, "href": "photo"}
        if job.finished_at is None:
            item["cancel"] = CANCEL["photo"].format(job.id)
            _card(item, "photo", job.id)
        out.append(item)
    return out


def _video(uid: int, after: float) -> list:
    going, done = _rows("videos", uid, RUNNING["videos"], after)
    out = []
    for row in going + done:
        item = _item("video", row, f"Ролик · {row['seconds']} с", row["detail"], f"video?id={row['id']}")
        item["progress"] = row["progress"]
        item.update(videos.transfer_status(row["id"]))
        out.append(item)
    return out


def _mcp_gallery(uid: int, after: float) -> list:
    items = []
    for section, query, title in (("photo", images.MCP_PHOTOS, "Картинка"), ("video", videos.MCP_VIDEOS, "Ролик")):
        for row in state.DB.execute(f"SELECT * FROM ({query}) WHERE user_id = ? AND (finished >= ? OR (finished IS NULL"
                                    " AND status IN ('queued', 'running', 'waiting_gpu', 'saving')))"
                                    " GROUP BY mcp_job_id ORDER BY created DESC", (uid, after)):
            finished = row["finished"]
            status = row["status"]
            item = {"section": section, "id": row["mcp_job_id"], "state": "running" if finished is None else
                    {"completed": "done", "cancelled": "cancelled"}.get(status, "error"),
                    "title": f"{title} · {row['model'] or row['tool']}", "started": row["created"], "finished": finished,
                    "href": f"{section}?id={row['id']}", "detail": row["error"] or
                    {"queued": "В очереди", "waiting_gpu": "Ожидает GPU", "running": "Генерирую",
                     "saving": "Сохраняю", "completed": "Готово", "cancelled": "Отменено"}.get(status, "Ошибка")}
            if status in mcp_sections.ACTIVE:
                item["cancel"] = CANCEL[section].format(row["id"])
            items.append(item)
    return items


def _transcribe(uid: int, after: float) -> list:
    going, done = _rows("transcripts", uid, RUNNING["transcripts"], after)
    out = []
    for row in going + done:
        job = transcripts.JOBS.get(row["id"])
        # этап без своего времени: время одно — общее, его считает страница
        detail = (job.stage if job is not None and row["finished"] is None
                  else transcripts.waiting(row) if row["state"] == "queued" else row["detail"])
        out.append(_item("transcribe", row, f"Расшифровка «{row['name']}»", detail, f"transcribe?id={row['id']}"))
    return out


def _ocr(uid: int, after: float, hidden: set) -> list:
    # сканы закрытых чата и перевода — одним подзапросом, как у ленты «Сканов» и поиска (опрос частый); сканы перевода
    # и отправленного хода (`ocr.SERVED`) — тоже: строка у них одна — перевода или ответа
    closed, args = lock_policy.hidden_scans(uid, hidden)
    served = f"SELECT id FROM scans WHERE user_id = ? AND {ocr.SERVED}"
    going, done = _rows("scans", uid, RUNNING["scans"], after,
                        hidden=(f"{closed} UNION {served}" if closed else served, (*args, uid)))
    out = []
    unread = push.unread_scans(row["id"] for row in done if row["state"] == "done")
    for row in going + done:
        job = ocr.JOBS.get(row["id"])
        # этап идущего — без своего времени (как у расшифровки); ждущий и отменяемый — слова строки
        detail = job.stage if job is not None and row["state"] == "working" else row["detail"]
        # поиск строк для «PDF со слоем» (`ocr.find_lines`) — тот же документ снова в работе
        title = f"PDF со слоем «{row['name']}»" if row["layer_prior"] else f"Распознавание «{row['name']}»"
        item = _item("ocr", row, title, detail, f"ocr?id={row['id']}")
        if item["state"] == "done" and row["id"] in unread:     # ни одной прочитанной страницы — как push
            item.update(state="error", detail=push.JOB_NOTICES["scans"][2]["ru"])
        out.append(item)
    return out


def _translate(uid: int, after: float) -> list:
    # без исходника и перевода: до 300 000 знаков каждой записи на каждый опрос
    going, done = _rows("translations", uid, RUNNING["translations"], after, "id, name, state, detail, created, finished")
    out = []
    for row in going + done:
        job = translate.JOBS.get(row["id"])
        detail = job.stage if job is not None and row["state"] == "working" else row["detail"]
        out.append(_item("translate", row, f"Перевод «{row['name']}»", detail, f"translate?id={row['id']}"))
    return out


def _speech(uid: int, after: float) -> list:
    """Строка на чат озвучки (части длинного текста — записи одного чата), id — id чата (строки прежнего кода без
    чата — своя): идущий — по идущей или первой ждущей записи, готовый — когда в чате ничего не ждёт и не идёт, по
    последней кончившейся; запись чата, не получившаяся за JOBS_RECENT_SEC, делает готовый чат ошибкой (как push)."""
    going, done = _rows("speeches", uid, RUNNING["speeches"], after)
    chats: dict[str, list] = {}
    for row in going:
        chats.setdefault(row["chat_id"] or row["id"], []).append(row)
    out = []

    def head(row) -> str:
        first = row if row["chat_id"] is None else state.DB.execute(
            "SELECT text FROM speeches WHERE user_id = ? AND chat_id = ? AND deleted IS NULL ORDER BY created, rowid LIMIT 1",
            (uid, row["chat_id"])).fetchone()
        text = (first if first is not None else row)["text"]
        return text if len(text) <= SPEECH_TITLE else text[:SPEECH_TITLE].rstrip() + "…"

    for key, rows in chats.items():
        row = min(rows, key=lambda r: (r["state"] != "working", speeches.queued_at(r), r["id"]))
        job = speeches.JOBS.get(row["id"])
        detail = job.stage if job is not None else speeches.waiting(row) if row["state"] == "queued" else row["detail"]
        item = _item("speech", row, f"Озвучка · {head(row)}", detail, f"speech?id={row['id']}")
        # повторная озвучка — с новой постановки, не с создания
        item.update(id=key, started=min(speeches.queued_at(r) for r in rows))
        if row["chat_id"]:                            # «Отменить» — весь чат: ждущие части и идущую
            item["cancel"] = f"/api/speeches/chats/{row['chat_id']}/cancel"
        out.append(item)
    for row in done:                                  # новые сверху: первая строка чата — его последняя запись
        key = row["chat_id"] or row["id"]
        if key in chats:
            continue
        chats[key] = [row]
        item = _item("speech", row, f"Озвучка · {head(row)}", row["detail"], f"speech?id={row['id']}")
        failed = row["chat_id"] is not None and row["state"] == "done" and state.DB.execute(
            "SELECT detail FROM speeches WHERE user_id = ? AND chat_id = ? AND state = 'error' AND finished >= ?"
            " AND deleted IS NULL ORDER BY finished DESC LIMIT 1",
            (uid, row["chat_id"], clock.NOW() - JOBS_RECENT_SEC)).fetchone()
        if failed:
            item.update(state="error", detail=failed["detail"])
        item.update(id=key, started=speeches.queued_at(row))
        out.append(item)
    return out


def _chat_done(uid: int, after: float) -> list:
    """Кончившиеся после `after` ответы через сервер (`chat.ANSWERED`), чьи диалог и сообщение ещё есть."""
    mine = {mid: item for mid, item in chat.ANSWERED.items() if item[0] == uid and item[2] >= after}
    if not mine:
        return []
    marks = ", ".join("?" * len(mine))
    rows = state.DB.execute(f"SELECT m.id, m.created, c.title FROM messages m JOIN chats c ON c.id = m.chat_id"
                            f" WHERE c.user_id = ? AND c.deleted IS NULL AND m.id IN ({marks})", (uid, *mine)).fetchall()
    return [{"section": "chat", "id": row["id"], "state": mine[row["id"]][3],
             "title": f"Ответ · {row['title'] or 'новый диалог'}", "detail": "",
             "started": row["created"], "finished": mine[row["id"]][2], "href": f"chat/{mine[row['id']][1]}"}
            for row in rows]


def _chat(uid: int) -> list:
    """Идущие ответы через сервер своих диалогов (частичный индекс `messages_streaming`)."""
    rows = state.DB.execute("SELECT m.id, m.chat_id, m.created, c.title FROM messages m JOIN chats c ON c.id = m.chat_id"
                            " WHERE c.user_id = ? AND c.deleted IS NULL AND m.status = 'streaming' AND m.via = 'server'"
                            " ORDER BY m.created DESC", (uid,)).fetchall()
    out = []
    for row in rows:
        live = chat.STREAMS.get(row["id"])
        detail = "пишет ответ" if live is not None and live.content else "жду ответ модели"
        item = {"section": "chat", "id": row["id"], "state": "running",
                "title": f"Ответ · {row['title'] or 'новый диалог'}", "detail": detail,
                "started": row["created"], "finished": None, "href": f"chat/{row['chat_id']}",
                "cancel": f"/api/chats/{row['chat_id']}/stop"}
        _card(item, "chat", row["id"])
        out.append(item)
    return out


def _workbench_items(uid, after):
    for folder, job, info in _workbench_jobs(uid):
        finished_at = info.get("finished")
        if info.get("state") in TERMINAL:
            if finished_at is None:
                try:
                    finished_at = (folder / "status.json").stat().st_mtime
                except FileNotFoundError:
                    continue
            if finished_at < after:
                continue
        kind = job["kind"].removeprefix("doctor-")
        item = {"section": "media", "id": folder.name, "state": STATES.get(info["state"], "running"),
                "title": "Медиа", "detail": "Загрузка" if kind == "download" else "Обработка",
                "started": job["created"], "finished": finished_at, "href": f"media/{kind}?id={folder.name}",
                "progress": info.get("progress")}
        if finished_at:
            item["expires"] = finished_at + media_spool.TTL
        else:
            item["cancel"] = f"/api/media-workbench/jobs/{folder.name}"
        yield item


class HistoryQuery(BaseModel):
    id: str = Field("", max_length=128)
    page: int = Field(1, ge=1, le=10000)


async def history(uid, hidden, limit, offset=0, ident="", queues=None):
    """Read only task metadata. Finished rows are not restricted to the notification window."""
    items = []
    sections = {"images": "photo", "videos": "video", "transcripts": "transcribe",
                "translations": "translate", "scans": "ocr", "speeches": "speech"}
    for table, section in sections.items():
        if section in hidden:
            continue
        where, values = "user_id=? AND deleted IS NULL", [uid]
        if ident:
            where += " AND id=?"
            values.append(ident)
        if table == "scans":
            omit, args = lock_policy.hidden_scans(uid, hidden)
            if omit:
                where += f" AND id NOT IN ({omit})"
                values.extend(args)
        if queues is not None:
            totals = state.DB.execute(f"SELECT count(*), coalesce(sum(state='queued'),0) FROM {table} WHERE {where}"
                                      " AND finished IS NULL", values).fetchone()
            queues[section] = {"queued": totals[1], "running": totals[0]-totals[1]}
        rows = state.DB.execute(f"SELECT id, created, finished, state FROM {table} WHERE {where}"
                                " ORDER BY finished IS NULL DESC, created DESC, id LIMIT ?", (*values, offset+limit))
        for row in rows:
            items.append({"id": row["id"], "section": section, "state": row["state"],
                          "started": row["created"], "finished": row["finished"], "href": f"{section}?id={row['id']}"})
    if "media" not in hidden:
        def workbench():
            tasks = [i for i in _workbench_items(uid, 0) if not ident or i["id"] == ident]
            if queues is not None:
                active = [info["state"] for _, _, info in _workbench_jobs(uid)]
                queues["media"] = {key: active.count(key) for key in ("queued", "running")}
            return tasks
        items.extend(await asyncio.to_thread(workbench))
    items.sort(key=lambda i: (i["finished"] is not None, -i["started"], i["id"]))
    return items[offset:offset+limit]


def _history_result(uid, item):
    """Provide the version shown now. Downloads are by immutable media ID or the full text in this response."""
    section, ident = item["section"], item["id"]
    table = {"photo": "images", "video": "videos", "speech": "speeches", "ocr": "scans",
             "translate": "translations", "transcribe": "transcripts"}.get(section)
    if not table or item["state"] != "done":
        return
    row = state.DB.execute(f"SELECT * FROM {table} WHERE id=? AND user_id=? AND state='done' AND deleted IS NULL",
                           (ident, uid)).fetchone()
    if not row or section not in ("photo", "video") and protected_policy.record(table, uid, ident):
        return
    mids, text = [], ""
    if section in ("photo", "video", "speech"):
        mids = [row["media_id"]]
    elif section == "transcribe":
        text = row["text"] or ""
        mids = [r[0] for r in state.DB.execute("SELECT media_id FROM transcript_files WHERE transcript_id=? AND user_id=?",
                                              (ident, uid))]
    elif section == "ocr" and not ocr._private_scan(ident):
        text = ocr._text(ident)
    elif section == "translate":
        text = translate.joined(ident)
    if text:
        item["result_text"] = text
    for mid in filter(None, mids):
        info = state.DB.execute("SELECT download_name FROM media WHERE user_id=? AND id=?", (uid, mid)).fetchone()
        if info and not protected_policy.media_is_protected(uid, mid):
            lock_policy.require_media(uid, mid)
            item.setdefault("results", []).append({"name": info[0] or section, "id": mid})


@router.post("/history")
async def job_history(query: HistoryQuery, request: Request):
    uid, digest = request.state.user.id, request.state.digest
    hidden = lock_policy.hidden(digest)
    queues = {}
    rows = await history(uid, hidden, 13, (query.page-1)*12, query.id, None if query.id else queues)
    if query.id and any(row["section"] == "media" for row in rows):
        import media_workbench
        folder, job = media_workbench.owned(request, query.id)
        info = await asyncio.to_thread(media_workbench.describe, folder, job, details=True)
        for row in rows:
            if row["section"] == "media":
                row.update(files=info["files"], log=info["log"].splitlines()[-20:],
                           results=[{"name": name, "id": key} for name, key in
                                    zip(info["files"], info.get("assets", ())) if key])
    auth.recheck(request)
    hidden = lock_policy.hidden(digest)
    visible = [row for row in rows[:12] if row["section"] not in hidden]
    if query.id:
        for row in visible:
            _history_result(uid, row)
    return {"items": visible, "more": len(rows) > 12,
            "queues": {k: v for k, v in queues.items() if k not in hidden}}


@router.get("")
async def list_jobs(request: Request, since: "float | None" = None, visible: "bool | None" = None,
                    seen: "float | None" = None):
    """`visible` — страница сессии на экране (1) или ушла с него (0): готовность заданий push и ntfy ей не шлют
    (`push.screen`); прежняя страница его не шлёт — уведомления как раньше."""
    uid, now = request.state.user.id, clock.NOW()
    if visible is not None:
        push.screen(request.state.digest, visible)
    window_start = now - JOBS_RECENT_SEC
    if seen is not None and seen > 0 and isfinite(seen):
        window_start = max(now - JOBS_VISIT_MAX_SEC, min(window_start, seen))
    after = window_start if since is None else max(since, window_start)
    hidden = lock_policy.hidden(request.state.digest)
    items = (_photo(uid, after) + _photo_text(uid, after) + _video(uid, after) + _mcp_gallery(uid, after)
             + _transcribe(uid, after) + _ocr(uid, after, hidden)
             + _translate(uid, after) + _speech(uid, after) + ([] if "chat" in hidden else _chat_done(uid, after)))
    if "media" not in hidden:
        items.extend(await asyncio.to_thread(lambda: list(_workbench_items(uid, after))))
        hidden = lock_policy.hidden(request.state.digest)
    items = [i for i in items if i["section"] not in hidden]
    running = sorted([i for i in items if i["finished"] is None] + ([] if "chat" in hidden else _chat(uid)), key=lambda i: i["started"], reverse=True)
    finished = sorted((i for i in items if i["finished"] is not None), key=lambda i: i["finished"], reverse=True)
    subscribed = state.DB.execute("SELECT 1 FROM push_subs WHERE digest = ? UNION ALL"
                                  " SELECT 1 FROM ntfy_devices WHERE user_id = ? AND digest = ? AND enabled = 1",
                                  (request.state.digest, uid, request.state.digest)).fetchone()
    return {"now": now, "window_start": window_start, "running": running, "waiting": _waiting(uid, hidden, now),
            "finished": finished[:FINISHED_MAX], "push": subscribed is not None}


def _waiting(uid, hidden, now):
    found = []

    def add(section, href, title, started):
        found.append({"id": href, "section": section, "href": href, "title": title, "started": started})

    if "chat" not in hidden:
        for cid, title, started in state.DB.execute(
                "SELECT c.id,c.title,min(p.created) FROM chat_pending p JOIN chats c ON c.id=p.chat_id"
                " JOIN messages m ON m.id=p.message_id WHERE c.user_id=? AND c.deleted IS NULL"
                " AND p.resolved IS NULL AND p.created>=? AND NOT m.unchosen GROUP BY c.id",
                (uid, now - chat_pending.PENDING_TTL_SEC)):
            add("chat", f"chat/{cid}", title or "", started)
    if "code" not in hidden:
        for (aid, pid, cid), card in bridge.CARDS.items():
            link = bridge.LINKS.get(aid)
            if link and (link.user_id == uid or project_access.role(uid, aid, pid) == "editor"):
                add("code", f"code/{aid}/{pid}/{cid}", link.name, card["at"])
    for key, (owner, started) in list(owui_link.WAITING.items()):
        aid, cid = key
        if now - started > chat_pending.PENDING_TTL_SEC:
            del owui_link.WAITING[key]
        elif owner == uid and "owui" not in hidden:
            add("owui", f"owui/{aid}/{cid}", "Open WebUI", started)
    return sorted(found, key=lambda item: item["started"])
