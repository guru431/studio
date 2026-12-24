"""Распознавание сканов (спека 2026-10-27-studio-ocr-design, 6.2, 6.3, 6.5, 6.8).

1. Документ — строка `scans`, страницы — `scan_pages` (n с 1): `waiting` ждёт распознавания, `layer` —
   текст из слоя PDF (скан в чате), итог — `done` с текстом, `failed` со словами, `blank` — пустая.
   `pages` — все страницы документа, `done_pages` — сколько из них уже с итогом (`layer` — сразу).
2. Задания пользователя идут по очереди (`RUNNERS` — один раннер на пользователя, `kick`): старейший
   `queued` → `working`; ждущих — не больше QUEUE_MAX. Разные пользователи — параллельно.
3. Страница: PDF — рендер страницы исходника (`ocr_render`, в потоке) и PNG на шару (`scan_pages.media_id`),
   фото — PNG из своего файла (не сохраняется); пустая — без шлюза. Перед первой непустой — release
   моделей картинок и gemma-abl (`speech.free_card`): слот ocr рядом с ними не помещается. Запрос — как
   у cleaner (`_ocr_chat`): PROMPT дословно, картинка первой. Обрезанный, пустой ответ и карта блоков без
   текста — отказ одной страницы (PageFailed), как и страница, которую не нарисовать (ScanError рендера,
   обрезанное фото — UNREADABLE); прочие отказы шлюза — отказ документа (OcrError). 503 —
   ждать и повторять раз в RETRY_SEC до WAIT_MAX_SEC («жду карту · м:сс»).
4. Отмена (`request_cancel`): ждущий — сразу `cancelled`; идущий — `cancelling`: запрос страницы шлюз не
   обрывает (LiteLLM обрыв дальше не передаёт), поэтому раннер дожидается ответа, выбрасывает его и
   освобождает карту. Слот ocr освобождает студия, а не документ (`LEASED`, `_settle`): после каждого
   документа (звал он шлюз или нет) и после отмены ждущего — release шлюзов, чей слот взят, если в студии
   не идёт и не ждёт другое распознавание (иначе следующее заплатит холодный старт). Из обработчиков
   HTTP — фоном (`settle_later`, SETTLING): ответ шлюза не ждёт. Распознавание вне раздела (снимок перевода)
   идёт под `borrowed`: тот же порядок карты, а учёт — в EXTERNAL, чтобы release одного не бил по идущему другому.
5. Стирание истории, удаление и отключение учётки (`stop_user`) — ждущие отменены, идущий оборван
   сразу, затем release фоном (оборванную страницу шлюз ещё считает — 409 и повтор); остановка службы
   (`stop`) — идущий — ошибка «прервано», ждущие — их сделает ошибкой `recover` при старте, release фоном
   гаснут, а взятые слоты (`LEASED`) остаются в settings LEASE_KEY: новый процесс освобождает их после старта
   (`recover`, `resume_queued`); после аварии — слоты документов, оставшихся `working`. «Освободить карту»
   администратора освобождает и слот ocr (`release_now`).
6. У документа из чата (`attachment_id`) итог — текст вложения: страницы с пометкой «Страница N»
   (`attachment_text`) или пометка отказа (`attachment_marker`).
7. Журнал — только id, коды и числа: имя файла, текст страниц и картинки туда не пишутся. База — только
   с цикла событий; рендер, чтение и запись файлов — в потоке.
8. API раздела — `router` (`/api/ocr`, вторая половина файла): загрузка, лента, документ со страницами,
   отмена, удаление, выгрузка txt/md/docx (`exports.pages_*`), «В чат» — вложение «<имя>.md», «Повторить
   страницу» и «Распознать заново» кончившегося документа (`retry`; другим движком раздела — новый документ из
   тех же файлов, `again`). PDF длиннее PAGES_MAX — диапазоном страниц (`_inspect`), номера страниц документа —
   номера исходника. «Править» страницу (`edit_page`, `restore_page`): правленый текст — в `text`, распознанный —
   рядом (`recognized`).
9. «PDF со слоем» (`find_lines`, выгрузка pdf — `ocr_pdf`): рамки строк ищет второй запрос страницы с указанием
   `translate_spot.PROMPT` — по требованию, документ снова в очереди пользователя (`layer_prior` — его прежний итог,
   `_finish` его возвращает), с теми же картой, отменой, release и перезапуском; рамки — в `scan_pages.boxes`,
   повторная выгрузка шлюз не зовёт. s06 координат не даёт: слой его страниц — текст без координат.
"""
import asyncio
import base64
import json
import logging
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass

import httpx
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

import chat
import card
import cleaner_route
import clock
import connections
import db
import documents
import exports
import lock_policy
import mcp_sections
import media
import model_options
import operations
import prompt_catalog
import ocr_pdf
import ocr_quality
import ocr_render
import push
import sections
import speech
import state
import translate_spot
import upstream

# Указание — дословно cleaner `_OCR_PROMPT` (из translate prompts/ocr_extract_hunyuan_v1.txt, проверено на корпусе)
PROMPT = (
    "Extract all information from the document image and represent it as Markdown.\n"
    "Tables must be expressed in HTML with <table>/<tr>/<td>; use colspan/rowspan for merged cells.\n"
    "Formulas must use LaTeX inline (e.g. $E=mc^2$).\n"
    "Preserve the original languages — do NOT translate.\n"
    "Follow the natural reading order (top-to-bottom, left-to-right; for multi-column layouts complete one column "
    "before moving to the next).\n"
    "For text visible under stamps or seals, transcribe it normally.\n"
    "Output only the Markdown body — no preamble, no commentary."
)
RETRY_PROMPT = ("Transcribe only the visible text in the document image, in reading order and in its original "
                "languages. Preserve numbers, names and table structure. Return Markdown with HTML tables. "
                "Do not return bounding boxes or a layout map.")
MAX_TOKENS = 16384               # у HunyuanOCR на srvllm контекст 32768, страница-картинка — несколько тысяч
PAGE_TIMEOUT_SEC = 700           # дольше timeout_s маршрута /pages/ocr (660 с)
S06_PAGE_TIMEOUT_SEC = 1260      # сквозной маршрут s06, задача OCR — до 1200 с
RELEASE_TIMEOUT_SEC = 30
RELEASE_RETRIES = 3
RETRY_SEC = 15
WAIT_MAX_SEC = 1800
QUEUE_MAX = 5
RUNNING = ("queued", "working", "cancelling")
TERMINAL = ("done", "error", "cancelled")
QUEUED = "в очереди"
CANCELLING = "отменяю"
CANCELLED = "отменено"
DONE = "готово"
INTERRUPTED = "прервано перезапуском студии"
SAVE_FAILED = "не удалось сохранить результат распознавания"
NO_CONNECTION = "подключения документа больше нет — загрузите документ заново"
UNREADABLE = "страница не читается — файл повреждён"
LEASE_KEY = "ocr_leased"         # settings: [[user_id, connection_id], …] слотов, взятых к остановке службы (`stop`)
EMPTY = "на странице не найден текст"
LINES = "ищу строки для PDF"
#: страницы, которым «PDF со слоем» ищет рамки строк (`find_lines`): распознанные, не правленые (слой правленой —
#: её текст без координат), ещё без рамок
LINES_WANTED = "state = 'done' AND recognized IS NULL AND boxes IS NULL"

log = logging.getLogger("studio")


class OcrError(Exception):
    """Отказ документа словами для человека."""


class Busy(OcrError):
    """Карта занята (503 шлюза): ждать и повторить."""


class PageFailed(OcrError):
    """Страница не прочитана — словами; остальные страницы документа это не останавливает."""

    def __init__(self, message: str, *, partial: str = ""):
        super().__init__(message)
        self.partial = partial


class _Missing(OcrError):
    """Файла документа нет (строки media или самого файла); шара не отвечает — обычный OcrError."""


class _Cancelled(Exception):
    """Отмена человеком, замеченная между шагами."""


@dataclass
class Job:
    id: str
    user_id: int
    conn: object
    mcp_source: "dict | None" = None
    stage: str = QUEUED
    stage_at: float = 0.0
    cancel: bool = False          # «Отменить»: доделать идущую страницу, выбросить, освободить карту
    stopped: bool = False         # stop_user: раннер оборван, итог — «отменено»
    called: bool = False          # звал шлюз: после документа — release слота ocr
    epoch: "tuple | None" = None  # эпоха постановки (`operations.capture`): раннер исполняет документ под ней


#: документы в очереди и в работе (снимок подключения — для раннера); кончившееся уходит
JOBS: dict[str, Job] = {}
#: раннер пользователя: одно распознавание за раз
RUNNERS: dict[int, asyncio.Task] = {}
#: условие SQL на строку `scans`: скан служит другому заданию, и итог человек узнает оттуда — перевод PDF-скана
#: (`translations.scan_id`) или вложение уже отправленного хода чата. Своего уведомления «распознавание готово»
#: и строки «В работе» (`jobs._ocr`) у него нет
SERVED = ("(EXISTS (SELECT 1 FROM translations t WHERE t.scan_id = scans.id)"
          " OR EXISTS (SELECT 1 FROM attachments a WHERE a.id = scans.attachment_id AND a.message_id IS NOT NULL))")
#: шлюзы, чей слот ocr взят и ещё не освобождён (адрес → снимок подключения последнего звавшего): освобождает
#: `_settle`, когда в студии нечего распознавать, — кто бы ни кончил последним, даже не звав шлюз; запись
#: снимает только удачный release
LEASED: dict[str, object] = {}
#: release фоном (`settle_later`): ответ отмены и стирания истории шлюза не ждёт; ход чата ждёт и их (`idle`),
#: остановка службы гасит (`stop`)
SETTLING: set[asyncio.Task] = set()
#: распознавание вне раздела (`borrowed`): ключ задания → пользователь. Пока оно идёт, слот ocr не освобождают
#: (`_scanning`), а ход чата этого пользователя ждёт (`idle`)
EXTERNAL: dict[str, int] = {}
#: распознавание вне раздела кончилось и освобождает карту (`_settle` в `borrowed`): ключ → пользователь. Пока
#: отметка стоит, `idle` его пользователя ложна — модель, позванная раньше, ждала бы карту под арендой слота ocr
RELEASING: dict[str, int] = {}
#: поиск строк для PDF кончился отказом (`_finish`): id документа → слова; читает `GET …/layer`, снимает новый поиск
LINES_FAILED: dict[str, str] = {}


# ---- шлюз --------------------------------------------------------------------

def _layout_only(text: str) -> bool:
    """Ответ HunyuanOCR — карта блоков с координатами без содержимого, а не текст страницы (cleaner
    `_layout_only`): массив объектов без поля с текстом."""
    text = ocr_quality.unwrap(text, layout=True)
    if not text.startswith("[") or "layout_type" not in text:
        return False
    try:
        blocks = json.loads(text)
    except ValueError:
        return not any(f'"{key}"' in text for key in ("text", "content", "markdown"))  # оборванная карта
    return isinstance(blocks, list) and bool(blocks) and all(
        isinstance(block, dict) and not any(str(block.get(key) or "").strip() for key in ("text", "content", "markdown"))
        for block in blocks)


async def recognize(conn, png: bytes, prompt: str = PROMPT, *, model: str | None = None) -> str:
    """Ответ модели на страницу: с PROMPT — Markdown, со своим указанием (`translate_spot`) — его формат."""
    if conn.s06 and prompt not in (PROMPT, RETRY_PROMPT):
        raise OcrError("этот шлюз распознаёт сканы без координат; для перевода снимка выберите другую модель")
    if model is None:
        link = next((item for item in sections.links(conn.user_id, "ocr") if item.connection.id == conn.id), None)
        if link is None or not link.models:
            raise OcrError("выберите модель сканов")
        model = link.models[0]
    model = model_options.api_id(conn, "ocr", model)
    image = base64.b64encode(png).decode("ascii")
    if conn.s06:
        body = {"model": model, "image": image}
    else:
        body = {"model": model, "temperature": 0, "max_tokens": MAX_TOKENS, "messages": [
            {"role": "system", "content": ""},
            {"role": "user", "content": [
                {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{image}"}},
                {"type": "text", "text": (prompt_catalog.render("ocr") or prompt) if prompt == PROMPT else prompt}]}]}
    try:
        r = await upstream.request(conn, "POST", f"{conn.base_url}/pages/ocr",
                                   timeout=S06_PAGE_TIMEOUT_SEC if conn.s06 else PAGE_TIMEOUT_SEC, json=body)
    except httpx.TimeoutException:
        raise OcrError("распознавание не ответило вовремя") from None
    except httpx.HTTPError as e:
        raise OcrError(f"распознавание недоступно: {type(e).__name__}") from None
    except upstream.UpstreamRefused as e:
        raise OcrError(upstream.refused_words(e, conn)) from None
    if r.status_code == 503:
        raise Busy(upstream.message(r) or "карта занята")
    if r.status_code != 200:
        raise OcrError(upstream.gateway_error(r, conn))
    data = upstream.json_body(r)
    if conn.s06:
        content, finish = data.get("markdown"), data.get("finish_reason")
    else:
        try:
            choice = data["choices"][0]
            content, finish = choice["message"].get("content"), choice.get("finish_reason")
        except (KeyError, IndexError, TypeError, AttributeError):
            raise PageFailed("ответ шлюза не разбирается") from None
    markdown = prompt in (PROMPT, RETRY_PROMPT)
    if isinstance(content, str) and _layout_only(content):
        raise PageFailed("модель вернула разметку без текста")
    content = ocr_quality.unwrap(content) if isinstance(content, str) else ""
    if markdown and ocr_quality.repeated(content):
        raise PageFailed(ocr_quality.REPEAT)
    if finish == "length":
        partial = documents.nfc(content) if markdown and ocr_quality.visible_chars(content) >= 120 else ""
        raise PageFailed("ответ модели обрезан — страница слишком плотная", partial=partial)
    if not content:
        raise PageFailed(EMPTY)
    return documents.nfc(content)                 # итог идёт в поиск (search_scans_*), как текст документов


async def release(conn, busy=None) -> bool:
    """Освобождение слота ocr: `POST /pages/ocr-release {}`. 409 — slot-gate ещё считает страницу
    (свою или чужую): повтор через RETRY_SEC до RELEASE_RETRIES раз. Ошибки — в журнал, не наружу.
    `busy()` истинна после паузы — слот взял новый документ: повтора нет (освободил бы его посреди страниц).
    Итог — снимать ли запись LEASED: True — слот освобождён или этим снимком его не освободить никогда
    (адрес убран из списка, подключение сменилось или удалено — аренда кончится сама); False — повторить потом."""
    if conn.kind != "srvllm":
        return True
    for attempt in range(RELEASE_RETRIES + 1):
        if attempt and busy is not None and busy():
            return False
        try:
            r = await upstream.request(conn, "POST", f"{conn.base_url}/pages/ocr-release",
                                       timeout=RELEASE_TIMEOUT_SEC, json={})
        except upstream.UpstreamRefused as e:
            log.warning("распознавание: release не прошёл (%s)", type(e).__name__)
            return True
        except httpx.HTTPError as e:
            log.warning("распознавание: release не прошёл (%s)", type(e).__name__)
            return False
        if r.status_code == 200:
            log.info("распознавание: карта освобождена")
            return True
        if r.status_code != 409 or attempt == RELEASE_RETRIES:
            log.warning("распознавание: release ответил %s", r.status_code)
            return False
        await clock.SLEEP(RETRY_SEC)


# ---- документы ---------------------------------------------------------------

def attachment_marker(detail: str) -> str:
    return f"[скан не распознан: {detail}]"


def attachment_text(scan_id: str, marks: bool = True) -> str:
    """Текст вложения чата: страницы с итогом — «Страница N» и текст, нераспознанные — пометкой (`marks`; исходнику
    перевода — нет: переводить в ней нечего, число таких страниц — итог записи), пустые пропущены. Не длиннее
    documents.TEXT_MAX_CHARS (спека 6.5): дальше — обрезка с пометкой, а не отказ — распознанное уже стоило минут
    карты."""
    parts = []
    for p in state.DB.execute("SELECT n, state, text, detail FROM scan_pages WHERE scan_id = ? ORDER BY n", (scan_id,)):
        if p["state"] in ("done", "layer"):
            warning = f"\n\n[проверка OCR: {p['detail']}]" if marks and p["detail"] else ""
            parts.append(f"Страница {p['n']}\n\n{p['text'] or ''}{warning}")
        elif p["state"] == "failed" and marks:
            parts.append(f"[страница {p['n']} не распознана: {p['detail']}]")
    text, limit = "\n\n".join(parts), documents.TEXT_MAX_CHARS
    if len(text) > limit:
        mark = f"\n\n[текст скана обрезан: длиннее {limit:,} знаков]".replace(",", " ")
        text = text[:limit - len(mark)] + mark
    return text


def _attachment(attachment_id: "str | None", text: str) -> None:
    if attachment_id is not None:
        state.DB.execute("UPDATE attachments SET text = ?, chars = ? WHERE id = ? AND (message_id IS NULL OR text IS NULL)",
                         (text, len(text), attachment_id))


# ---- скан в чате (chat.py) и в переводе (translate.py) ---------------------------

def plan_pages(scanned: list[tuple[str, bool]]) -> "tuple[str | None, list[dict] | None]":
    """PDF при подключении «Распознавания» (`ocr_render.pdf_scan_pages`: текст слоя и нужно ли распознавание):
    распознавать нечего — (текст как у documents.extract, None); есть что — (None, страницы документа: прочие —
    `layer` с текстом слоя, требующие распознавания — `waiting`). Пустые страницы определяет задание (рендер), а
    не загрузка. Страниц на распознавание больше PAGES_MAX — отказ словами."""
    texts = [t for t, _ in scanned]
    pages = [{"n": n, "state": "waiting", "media_id": None, "text": None} if wanted
             else {"n": n, "state": "layer", "media_id": None, "text": t} for n, (t, wanted) in enumerate(scanned, 1)]
    waiting = sum(p["state"] == "waiting" for p in pages)
    if waiting > ocr_render.PAGES_MAX:
        raise documents.DocumentError(f"больше {ocr_render.PAGES_MAX} страниц-сканов — распознайте его частями"
                                      " в разделе «Сканы»")
    if waiting:
        return None, pages
    text = "\n\n".join(t for t in texts if t)
    if not text:                                     # PDF без страниц
        raise documents.DocumentError(documents.BROKEN)
    if len(text) > documents.TEXT_MAX_CHARS:
        raise documents.DocumentError(documents.TOO_LONG)
    return text, None


def pending(user_id: int, attachment_ids: list[str]) -> list[str]:
    """Идущие и ждущие документы (RUNNING) этих вложений чата."""
    if not attachment_ids:
        return []
    marks = ", ".join("?" * len(attachment_ids))
    return [r["id"] for r in state.DB.execute(
        f"SELECT id FROM scans WHERE user_id = ? AND state IN {RUNNING} AND attachment_id IN ({marks})"
        " ORDER BY created, rowid", (user_id, *attachment_ids))]


def progress(scan_ids: list[str]) -> tuple[int, int]:
    """Ход документов для плашки чата: (страниц с итогом, всего) — без страниц текстового слоя."""
    marks = ", ".join("?" * len(scan_ids))
    row = state.DB.execute(f"SELECT count(*), coalesce(sum(state != 'waiting'), 0) FROM scan_pages"
                           f" WHERE scan_id IN ({marks}) AND state != 'layer'", tuple(scan_ids)).fetchone()
    return row[1], row[0]


def idle(user_id: int) -> bool:
    """Раннер пользователя не дописывает свой последний документ и нет release фоном (SETTLING): после итога
    карту ещё освобождают, и ход чата, позвавший модель раньше, ждал бы её под арендой слота ocr. Идут другие
    его документы — карту никто не освободит (`run`), ждать нечего. Его распознавание вне раздела (EXTERNAL) и
    release после него (RELEASING) — ждать: слот освободит его конец."""
    if user_id in EXTERNAL.values() or user_id in RELEASING.values():
        return False
    if state.DB.execute(f"SELECT 1 FROM scans WHERE user_id = ? AND state IN {RUNNING} LIMIT 1",
                        (user_id,)).fetchone() is not None:
        return True
    task = RUNNERS.get(user_id)
    return (task is None or task.done()) and all(t.done() for t in SETTLING)


def holding(user_id: int, key: "str | None" = None) -> bool:
    """Карту держит своё распознавание пользователя: идёт или ждёт его документ, идёт или освобождает карту его
    распознавание вне раздела (кроме `key` — того, кто спрашивает). Пока так, ожидание карты его перевода срока
    не считает: карту освободит конец своего распознавания, а не чужое."""
    if any(uid == user_id for k, uid in (*EXTERNAL.items(), *RELEASING.items()) if k != key):
        return True
    return state.DB.execute(f"SELECT 1 FROM scans WHERE user_id = ? AND state IN {RUNNING} LIMIT 1",
                            (user_id,)).fetchone() is not None


def create(user_id: int, conn, model: str, name: str, *, origin: str, source_media_id: "str | None",
           pages: list[dict], attachment_id: "str | None" = None, mcp_source=None) -> str:
    """Документ в очередь пользователя (раннер — `kick`). `pages`: `{"n", "state": "waiting"|"layer",
    "media_id", "text"}`. Ждущих уже QUEUE_MAX — 409 busy."""
    operations.check(user_id)
    if mcp_source is None:
        cleaner_route.refuse_ocr(conn, attachment_id is not None and cleaner_route.attachment_routed(attachment_id))
    waiting = state.DB.execute("SELECT count(*) FROM scans WHERE user_id = ? AND state = 'queued'",
                               (user_id,)).fetchone()[0]
    if waiting >= QUEUE_MAX:
        raise HTTPException(409, {"code": "busy", "message": (
            f"в очереди уже {QUEUE_MAX} документов — дождитесь их или отмените")})
    sid, now = uuid.uuid4().hex, clock.NOW()
    ready = sum(p["state"] != "waiting" for p in pages)
    state.DB.execute("BEGIN")
    try:
        state.DB.execute("INSERT INTO scans(id, user_id, connection_id, model, name, source_media_id, origin,"
                         " attachment_id, pages, done_pages, state, detail, created, mcp_source)"
                         " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'queued', ?, ?, ?)",
                         (sid, user_id, conn.id if conn else None, model, name, source_media_id, origin, attachment_id,
                          len(pages), ready, QUEUED, now, json.dumps(mcp_source) if mcp_source else None))
        state.DB.executemany("INSERT INTO scan_pages(scan_id, user_id, n, media_id, state, text) VALUES (?, ?, ?, ?, ?, ?)",
                             [(sid, user_id, p["n"], p.get("media_id"), p["state"], p.get("text")) for p in pages])
        state.DB.execute("COMMIT")
    except BaseException:
        state.DB.execute("ROLLBACK")
        raise
    JOBS[sid] = Job(id=sid, user_id=user_id, conn=conn, mcp_source=mcp_source, stage_at=now,
                    epoch=operations.capture(user_id))
    log.info("распознавание %s: в очереди, %d стр.", sid[:8], len(pages))
    return sid


def _private_scan(scan_id: str) -> bool:
    row = state.DB.execute("SELECT attachment_id FROM scans WHERE id = ?", (scan_id,)).fetchone()
    if row is not None and row["attachment_id"] is not None and cleaner_route.attachment_routed(row["attachment_id"]):
        return True
    translations = state.DB.execute("SELECT cleaner_used, user_id, connection_id FROM translations"
                                    " WHERE scan_id = ?", (scan_id,)).fetchall()
    return any(r["cleaner_used"] or cleaner_route.dialog_routed(r["user_id"], r["connection_id"]) for r in translations)


def retry(user_id: int, scan_id: str, page: "int | None" = None) -> None:
    """«Повторить страницу» (`page` — её номер, только `failed`) и «Распознать заново» (`page` None — все
    нераспознанные: `failed` и `waiting`) кончившегося документа: страницы снова `waiting`, документ — в очередь
    (раннер — `kick` зовущего) с подключением документа. Распознанные страницы остаются, PNG страницы PDF —
    прежний. У документа из чата текст вложения до итога пуст — ход ждёт документ, как при первой загрузке;
    итог пересобирает его (`attachment_text`). Идёт — 409 `running`, нечего — 409 `nothing`, подключения нет —
    409 `no_connection`, очередь полна — 409 `busy`."""
    row = state.DB.execute("SELECT state, connection_id, attachment_id, mcp_source FROM scans WHERE id = ? AND user_id = ?"
                           " AND deleted IS NULL", (scan_id, user_id)).fetchone()
    if row is None:
        raise HTTPException(404, {"code": "gone", "message": "такого документа нет"})
    if row["state"] not in TERMINAL:
        raise HTTPException(409, {"code": "running", "message": "документ ещё распознаётся"})
    where, args = ("state IN ('failed', 'waiting')", ()) if page is None else ("n = ? AND state = 'failed'", (page,))
    pages = state.DB.execute(f"SELECT n, state FROM scan_pages WHERE scan_id = ? AND {where}", (scan_id, *args)).fetchall()
    if not pages:
        raise HTTPException(409, {"code": "nothing", "message": "распознавать заново нечего"})
    conn, source = _saved_source(user_id, row)
    if conn is not None:
        cleaner_route.refuse_ocr(conn, _private_scan(scan_id))
    operations.check(user_id)
    if state.DB.execute("SELECT count(*) FROM scans WHERE user_id = ? AND state = 'queued'",
                        (user_id,)).fetchone()[0] >= QUEUE_MAX:
        raise HTTPException(409, {"code": "busy", "message": (
            f"в очереди уже {QUEUE_MAX} документов — дождитесь их или отмените")})
    numbers, counted = [p["n"] for p in pages], sum(p["state"] == "failed" for p in pages)
    marks = ", ".join("?" * len(numbers))
    state.DB.execute("BEGIN")
    try:
        state.DB.execute(f"UPDATE scan_pages SET state = 'waiting', text = NULL, detail = NULL"
                         f" WHERE scan_id = ? AND n IN ({marks})", (scan_id, *numbers))
        state.DB.execute("UPDATE scans SET state = 'queued', detail = ?, finished = NULL, done_pages = done_pages - ?,"
                         " layer_prior = NULL WHERE id = ?", (QUEUED, counted, scan_id))
        if row["attachment_id"] is not None:
            state.DB.execute("UPDATE attachments SET text = NULL, chars = 0 WHERE id = ?"
                             " AND (message_id IS NULL OR ? != 'done')", (row["attachment_id"], row["state"]))
        state.DB.execute("COMMIT")
    except BaseException:
        state.DB.execute("ROLLBACK")
        raise
    JOBS[scan_id] = Job(id=scan_id, user_id=user_id, conn=conn, mcp_source=source, stage_at=clock.NOW(),
                        epoch=operations.capture(user_id))
    log.info("распознавание %s: заново, %d стр.", scan_id[:8], len(numbers))


def again(user_id: int, scan_id: str, conn, model: str, *, mcp_source=None) -> str:
    """«Распознать заново» другим движком (подключение и модель раздела): новый документ раздела из тех же файлов —
    исходного PDF (и уже нарисованных PNG страниц) или фото страниц; ждут все страницы, кроме страниц текстового
    слоя (их текст — без правок, `edit_page`). Номера страниц — прежние. Прежний документ остаётся — их можно сравнить. Идёт — 409 `running`, файла нет — 404 `gone`, очередь
    полна — 409 `busy`."""
    row = state.DB.execute("SELECT name, state, source_media_id FROM scans WHERE id = ? AND user_id = ?"
                           " AND deleted IS NULL", (scan_id, user_id)).fetchone()
    if row is None:
        raise HTTPException(404, {"code": "gone", "message": "такого документа нет"})
    if row["state"] not in TERMINAL:
        raise HTTPException(409, {"code": "running", "message": "документ ещё распознаётся"})
    pages = [{"n": p["n"], "state": "layer", "media_id": None, "text": p["text"]} if p["state"] == "layer"
             else {"n": p["n"], "state": "waiting", "media_id": p["media_id"], "text": None}
             for p in state.DB.execute("SELECT n, state, media_id, coalesce(recognized, text) AS text FROM scan_pages"
                                       " WHERE scan_id = ? ORDER BY n", (scan_id,))]
    source = row["source_media_id"]
    files = [source] if source else [p["media_id"] for p in pages if p["state"] == "waiting"]
    mcp_sections.require_repeat_target(user_id, "scans", scan_id, mcp_source, source, *(p["media_id"] for p in pages))
    if not all(f is not None and media.alive(user_id, f) for f in files):
        raise HTTPException(404, media.GONE)
    if mcp_source is None:
        cleaner_route.refuse_ocr(conn, _private_scan(scan_id))
    elif _private_scan(scan_id):
        item = mcp_sections.media_source_item(user_id, "ocr", mcp_source)
        if cleaner_route.is_external_url(item["url"]):
            raise HTTPException(409, {"code": "cleaner_ocr", "message": cleaner_route.OCR_PRIVATE})
    return create(user_id, conn, model, row["name"], origin="section", source_media_id=source, pages=pages,
                  mcp_source=mcp_source)


def _saved_source(user_id, row, *, gate=True):
    if row["mcp_source"]:
        source = json.loads(row["mcp_source"])
        mcp_sections.media_source_item(user_id, "ocr", source)
        return None, source
    try:
        return connections.get(user_id, row["connection_id"], gate=gate), None
    except HTTPException:
        raise HTTPException(409, {"code": "no_connection", "message": NO_CONNECTION}) from None


def _lines_conn(user_id: int, row):
    """Подключение, у которого «PDF со слоем» спросит рамки строк документа: есть страницы без рамок
    (LINES_WANTED), подключение документа есть и даёт координаты. Иначе None — слой таких страниц строится без
    координат (`ocr_pdf.flow`): s06 их не даёт, удалённое или закрытое подключение больше не спросить."""
    if state.DB.execute(f"SELECT 1 FROM scan_pages WHERE scan_id = ? AND {LINES_WANTED} LIMIT 1",
                        (row["id"],)).fetchone() is None:
        return None
    try:
        conn = connections.get(user_id, row["connection_id"])
    except HTTPException:
        return None
    return None if conn.s06 else conn


def find_lines(user_id: int, scan_id: str) -> bool:
    """«PDF со слоем»: рамки строк страниц без них — документ снова в очередь пользователя, тем же раннером и по
    тем же правилам карты, что распознавание (`_find_lines`); прежний итог — в `layer_prior`, его вернёт `_finish`.
    Итог — поставлен ли в очередь: False — спрашивать нечего, выгрузка готова сразу. Документ идёт или без текста —
    409 (`_readable`), очередь полна — 409 `busy`."""
    row = _readable(user_id, scan_id)
    conn = _lines_conn(user_id, row)
    if conn is None:
        return False
    cleaner_route.refuse_ocr(conn, _private_scan(scan_id))
    operations.check(user_id)
    if state.DB.execute("SELECT count(*) FROM scans WHERE user_id = ? AND state = 'queued'",
                        (user_id,)).fetchone()[0] >= QUEUE_MAX:
        raise HTTPException(409, {"code": "busy", "message": (
            f"в очереди уже {QUEUE_MAX} документов — дождитесь их или отмените")})
    prior = json.dumps({"state": row["state"], "detail": row["detail"], "finished": row["finished"]},
                       ensure_ascii=False)
    state.DB.execute("UPDATE scans SET state = 'queued', detail = ?, finished = NULL, layer_prior = ? WHERE id = ?",
                     (QUEUED, prior, scan_id))
    LINES_FAILED.pop(scan_id, None)
    JOBS[scan_id] = Job(id=scan_id, user_id=user_id, conn=conn, stage_at=clock.NOW(), epoch=operations.capture(user_id))
    log.info("распознавание %s: ищу строки для PDF", scan_id[:8])
    return True


def kick(user_id: int) -> None:
    """Раннер пользователя, если его нет (с цикла событий)."""
    task = RUNNERS.get(user_id)
    if task is None or task.done():
        RUNNERS[user_id] = asyncio.create_task(_runner(user_id))


def _clock(sec: float) -> str:
    s = max(0, int(sec))
    return f"{s // 60}:{s % 60:02d}"


def detail(job: Job) -> str:
    """Состояние идущего документа словами: ожидание карты — со временем."""
    if job.stage == "жду карту":
        return f"{job.stage} · {_clock(clock.NOW() - job.stage_at)}"
    return job.stage


def _store(job: Job) -> None:
    state.DB.execute("UPDATE scans SET detail = ? WHERE id = ? AND state = 'working'", (job.stage, job.id))


def _text(scan_id: str) -> str:
    """Текст документа для поиска (`scans.text`): страницы с текстом (`done`, `layer`) подряд."""
    texts = [p["text"] for p in state.DB.execute(
        "SELECT text FROM scan_pages WHERE scan_id = ? AND state IN ('done', 'layer') ORDER BY n", (scan_id,))]
    return "\n\n".join(t for t in texts if t)


def _finish(scan_id: str, state_: str, detail_: str, text: "str | None" = None) -> None:
    """Итог документа и, у документа из чата, текст вложения. Без `text` (ошибка, отмена) в поиск идёт то, что
    успело распознаться: выгрузка и «В чат» его отдают (`_readable`). Поиск строк для PDF (`find_lines`) кончается
    прежним итогом документа (`layer_prior`) — без уведомления, вложение и текст не меняются; его отказ — в
    LINES_FAILED."""
    prior = state.DB.execute("SELECT layer_prior FROM scans WHERE id = ? AND finished IS NULL", (scan_id,)).fetchone()
    if prior is not None and prior["layer_prior"] is not None:
        was = json.loads(prior["layer_prior"])
        state.DB.execute("UPDATE scans SET state = ?, detail = ?, finished = ?, layer_prior = NULL WHERE id = ?",
                         (was["state"], was["detail"], was["finished"], scan_id))
        if state_ == "error":
            LINES_FAILED[scan_id] = detail_
        return
    if text is None:
        text = _text(scan_id) or None
    changed = state.DB.execute("UPDATE scans SET state = ?, detail = ?, finished = ?, text = ?"
                               " WHERE id = ? AND finished IS NULL",
                               (state_, detail_, clock.NOW(), text, scan_id)).rowcount
    if not changed:
        return
    if state.DB.execute(f"SELECT 1 FROM scans WHERE id = ? AND {SERVED}", (scan_id,)).fetchone() is None:
        push.job_finished("scans", scan_id)
    row = state.DB.execute("SELECT attachment_id FROM scans WHERE id = ?", (scan_id,)).fetchone()
    if row is not None:
        _attachment(row["attachment_id"], attachment_text(scan_id) if state_ == "done" else attachment_marker(detail_))


def _check(job: Job) -> None:
    if job.cancel:
        raise _Cancelled


async def _page_text(job: Job, png: bytes, prompt: str = PROMPT, *, wait: bool = True) -> str:
    """Страница через шлюз; 503 — ждать и повторять (отмена между попытками — сразу)."""
    waited_from = None
    row = _row(job.user_id, job.id)
    while True:
        try:
            if cleaner_route.is_external(job.conn) and _private_scan(job.id):
                raise OcrError(cleaner_route.OCR_PRIVATE)
            return await recognize(job.conn, png, prompt, model=row["model"])
        except Busy:
            if not wait:
                raise
            now = clock.NOW()
            waited_from = now if waited_from is None else waited_from
            if now - waited_from >= WAIT_MAX_SEC:
                raise OcrError(f"карта занята дольше {WAIT_MAX_SEC // 60} минут — попробуйте позже") from None
            stage = job.stage
            job.stage, job.stage_at = "жду карту", waited_from
            _store(job)
            await clock.SLEEP(RETRY_SEC)
            _check(job)
            job.stage = stage
            _store(job)


async def _read(user_id: int, media_id: str) -> bytes:
    """Файл документа: путь — с цикла событий (база), чтение — в потоке; строки media или файла нет — _Missing,
    шара не отвечает — OcrError, прочий отказ (423 заперто) — OcrError его словами, а не «удалён»."""
    try:
        file = media.path(user_id, media_id)
    except HTTPException as e:
        if e.status_code == 404:
            raise _Missing("файл документа удалён") from None
        raise OcrError(e.detail["message"]) from None
    try:
        return await asyncio.to_thread(file.read_bytes)
    except FileNotFoundError:
        raise _Missing("файл документа удалён") from None
    except OSError:
        raise OcrError("хранилище недоступно") from None


async def _page_png(job: Job, source: "bytes | None", stem: str, page) -> "bytes | None":
    """PNG страницы (`n`, `media_id`) для шлюза: PDF — уже нарисованный или рендер исходника (и PNG на шару), фото —
    из своего файла; не нарисовать (битая страница, обрезанное фото) — None."""
    n = page["n"]
    drawn = None                                      # PNG страницы PDF, уже нарисованный (повтор — `retry`)
    if source is not None and page["media_id"]:
        try:
            drawn = await _read(job.user_id, page["media_id"])
        except _Missing:                              # файла нет — нарисовать заново; шара не отвечает —
            pass                                      # отказ документа, прежний PNG остаётся
    try:
        if drawn is not None:
            png = drawn
        elif source is not None:
            png = await asyncio.to_thread(ocr_render.render_page, source, n - 1)
        else:
            png = await asyncio.to_thread(ocr_render.photo_png, await _read(job.user_id, page["media_id"]))
    except ocr_render.ScanError:                      # битая страница, обрезанное фото — отказ страницы
        return None
    if source is not None and drawn is None:
        media_id = await media.save_async(job.user_id, png, "image/png", f"{stem}-{n}.png")
        state.DB.execute("UPDATE scan_pages SET media_id = ? WHERE scan_id = ? AND n = ?", (media_id, job.id, n))
        if page["media_id"] and not media.referenced(job.user_id, page["media_id"]):   # прежний не прочитался
            await media.delete_async(job.user_id, page["media_id"])
    return png


async def _card(job: Job) -> None:
    """Перед первым запросом документа к шлюзу — освободить карту (`speech.free_card`); слот ocr — в LEASED."""
    if not job.called:
        job.called = True
        await speech.free_card(job.conn)
        _check(job)                                   # отменили, пока освобождалась карта
    LEASED[job.conn.base_url] = job.conn


async def _mcp_page(job: Job, png: bytes) -> str:
    try:
        async with mcp_sections.media_tool(job.user_id, "ocr", job.mcp_source) as (session, tool, listed):
            if cleaner_route.is_external_url(session.url) and _private_scan(job.id):
                raise OcrError(cleaner_route.OCR_PRIVATE)
            result = await mcp_sections.run_media(job.user_id, "ocr", job.mcp_source, session, tool, listed,
                                                  png, "image/png", "page.png")
    except HTTPException as exc:
        raise PageFailed(exc.detail.get("message", "сбой MCP") if isinstance(exc.detail, dict) else "сбой MCP") from None
    data = result.get("structuredContent")
    text = mcp_sections.result_text(data, limit=PAGE_TEXT_MAX + 1).strip() if isinstance(data, dict) else ""
    if not text:
        text = "\n".join(b["text"] for b in mcp_sections.blocks(result)
                         if b.get("type") == "text" and isinstance(b.get("text"), str)).strip()
    if not text:
        raise PageFailed(EMPTY)
    if len(text) > PAGE_TEXT_MAX:
        raise PageFailed("ответ модели обрезан — страница слишком плотная")
    return documents.nfc(mcp_sections.clean_text(text, PAGE_TEXT_MAX))


async def _checked_page(job: Job, png: bytes, retries: int) -> tuple[str | None, str | None, int]:
    """Перечитать подозрительную страницу другим вариантом запроса к выбранному движку."""
    original, failure = "", None
    try:
        original = await _page_text(job, png)
    except PageFailed as exc:
        original, failure = exc.partial, exc
    _check(job)
    glyphs = await asyncio.to_thread(ocr_render.estimate_glyphs, png)
    short = ocr_quality.short_read(original, glyphs)
    if retries and (failure or short):
        variant = await asyncio.to_thread(ocr_render.contrast_variant, png)
        if variant is not None or (not job.conn.s06 and glyphs >= ocr_quality.MIN_GLYPHS):
            _check(job)
            retries -= 1
            try:
                candidate = await _page_text(job, variant or png, PROMPT if job.conn.s06 else RETRY_PROMPT,
                                             wait=False)
            except OcrError:
                pass                                  # дополнительный проход не срывает документ
            else:
                if not original or ocr_quality.extends(original, candidate):
                    original, failure = candidate, None
                    short = ocr_quality.short_read(candidate, glyphs)
    if failure:
        return (original, ocr_quality.TRUNCATED, retries) if original else (None, str(failure), retries)
    warning = ocr_quality.SHORT if short else await asyncio.to_thread(ocr_quality.text_warning, original)
    return original, warning, retries


async def _check_heading(job: Job, png: bytes, text: str, start) -> str:
    """Отдельное чтение шапки тем же движком и с теми же правилами доступа к скану."""
    crop = await asyncio.to_thread(ocr_render.heading_png, png)
    _check(job)
    if crop is None:
        return text
    try:
        if job.mcp_source is None:
            result = await _page_text(job, crop, PROMPT if job.conn.s06 else RETRY_PROMPT, wait=False)
        else:
            result = await _mcp_page(job, crop)
    except OcrError:
        return text
    _check(job)
    return ocr_quality.correct_heading(text, start, result)


async def _reconcile(job: Job, fresh: set[int]) -> None:
    """Подтверждённые похожие буквы поправить только на страницах этого запуска, сохранив исходный OCR."""
    if not fresh:
        return
    pages = state.DB.execute("SELECT n, text, detail, recognized FROM scan_pages WHERE scan_id = ?"
                             " AND state IN ('done', 'layer') AND text IS NOT NULL",
                             (job.id,)).fetchall()
    texts = {p["n"]: p["text"] for p in pages if p["recognized"] is None or p["n"] in fresh}
    corrected = await asyncio.to_thread(ocr_quality.reconcile, texts, fresh & texts.keys())
    _check(job)
    for p in pages:
        if p["n"] in corrected:
            text = corrected[p["n"]]
            warning = p["detail"] if p["detail"] in ocr_quality.INCOMPLETE else ocr_quality.text_warning(text)
            state.DB.execute("UPDATE scan_pages SET text = ?, recognized = coalesce(recognized, text), detail = ?"
                             " WHERE scan_id = ? AND n = ?", (text, warning, job.id, p["n"]))


async def _recognize_pages(job: Job, row) -> str:
    """Страницы `waiting` по порядку; итог — текст документа."""
    stem = row["name"].rsplit(".", 1)[0] if "." in row["name"] else row["name"]
    source = await _read(job.user_id, row["source_media_id"]) if row["source_media_id"] else None
    waiting = state.DB.execute("SELECT n, media_id FROM scan_pages WHERE scan_id = ? AND state = 'waiting' ORDER BY n",
                               (job.id,)).fetchall()
    # n — номер страницы исходника (PDF диапазоном — не с 1): в состоянии — место страницы в документе
    first = state.DB.execute("SELECT min(n) FROM scan_pages WHERE scan_id = ?", (job.id,)).fetchone()[0]
    retries = max(3, len(waiting) // 4)
    check_heading = True                                     # один второй взгляд на шапку на документ
    fresh = set()
    for page in waiting:
        _check(job)
        n = page["n"]
        png = await _page_png(job, source, stem, page)
        _check(job)
        original = None
        if png is None:
            page_state, text, why = "failed", None, UNREADABLE
        elif await asyncio.to_thread(ocr_render.is_blank, png):
            page_state, text, why = "blank", None, None
        else:
            # Превью и координаты экспорта относятся к исходному растру страницы.
            png = await asyncio.to_thread(ocr_render.deskew, png)
            _check(job)
            if job.mcp_source is None:
                await _card(job)
            job.stage = f"распознаю · стр. {n - first + 1} из {row['pages']}"
            _store(job)
            try:
                if job.mcp_source is None:
                    text, why, retries = await _checked_page(job, png, retries)
                else:
                    text = await _mcp_page(job, png)
                    why = await asyncio.to_thread(ocr_quality.text_warning, text)
                if check_heading and text and (start := ocr_quality.heading(text)):
                    check_heading = False
                    corrected = await _check_heading(job, png, text, start)
                    if corrected != text:
                        original, text = text, corrected
                if text and why:
                    fresh.add(n)
                page_state = "failed" if text is None else "done"
            except PageFailed as e:
                page_state, text, why = "failed", None, str(e)
        _check(job)                                       # ответ отменённого — выбросить
        state.DB.execute("UPDATE scan_pages SET state = ?, text = ?, detail = ?, recognized = ?"
                         " WHERE scan_id = ? AND n = ?", (page_state, text, why, original, job.id, n))
        state.DB.execute("UPDATE scans SET done_pages = done_pages + 1 WHERE id = ?", (job.id,))
    await _reconcile(job, fresh)
    return _text(job.id)


async def _find_lines(job: Job, row) -> None:
    """Рамки строк (`translate_spot.PROMPT`) страниц без них (LINES_WANTED) по порядку — в `boxes` после каждой
    страницы: отмена и отказ документа найденное сохраняют. Ответ без строк, отказ страницы и страница, которую не
    нарисовать, — `[]`: её слой будет без координат (`ocr_pdf.flow`), повторная выгрузка карту не зовёт."""
    stem = _stem(row["name"])
    source = await _read(job.user_id, row["source_media_id"]) if row["source_media_id"] else None
    pages = state.DB.execute(f"SELECT n, media_id FROM scan_pages WHERE scan_id = ? AND {LINES_WANTED} ORDER BY n",
                             (job.id,)).fetchall()
    for k, page in enumerate(pages, 1):
        _check(job)
        png = await _page_png(job, source, stem, page)
        _check(job)
        lines = []
        if png is not None:
            await _card(job)
            job.stage = f"{LINES} · стр. {k} из {len(pages)}"
            _store(job)
            try:
                lines = translate_spot.parse(await _page_text(job, png, translate_spot.PROMPT))
            except PageFailed:
                pass
            _check(job)                                   # ответ отменённого — выбросить
        state.DB.execute("UPDATE scan_pages SET boxes = ? WHERE scan_id = ? AND n = ?",
                         (json.dumps([[line.text, *line.box] for line in lines], ensure_ascii=False), job.id, page["n"]))


async def _settle() -> None:
    """Release слота ocr каждого шлюза из LEASED, если в студии нечего распознавать (ни идущего, ни ждущего
    документа): следующий за ним заплатил бы холодный старт. Решает студия, а не документ: последний
    кончившийся мог шлюз и не звать (пустые страницы, отмена до первой страницы, отказ до шлюза).
    Запись снимается только после удачного release, если она та же и документ в студии за это время не начался
    (иначе новый потерял бы свою); неудачный оставляет её концу следующего документа. Два `_settle` сразу
    безвредны: release дважды ничего не ломает, а запись снимает только удачный."""
    for url, conn in list(LEASED.items()):
        if _scanning():                              # начался документ — слот его
            return
        if await release(conn, _scanning) and LEASED.get(url) is conn and not _scanning():
            del LEASED[url]


def _scanning() -> bool:
    return bool(EXTERNAL) or state.DB.execute(
        f"SELECT 1 FROM scans WHERE state IN {RUNNING} LIMIT 1").fetchone() is not None


@asynccontextmanager
async def borrowed(key: str, user_id: int, conn):
    """Распознавание вне раздела (снимок перевода) — с картой, как документ: до — `speech.free_card`, слот —
    в LEASED, после — `_settle` (и после обычного исключения: ответ шлюза уже пришёл). Пока идёт — в EXTERNAL:
    `_scanning` истинна, release другого его не оборвёт; пока идёт его `_settle` — в RELEASING: `idle` ложна, ход
    чата не позовёт модель под арендой слота ocr. Оборванное (CancelledError) карту не освобождает, как `run`: его
    отпускает фоном stop_user."""
    EXTERNAL[key] = user_id
    cancelled = False
    try:
        await speech.free_card(conn)
        LEASED[conn.base_url] = conn
        yield
    except asyncio.CancelledError:
        cancelled = True
        raise
    finally:
        EXTERNAL.pop(key, None)
        if not cancelled:
            RELEASING[key] = user_id
            try:
                await _settle()
            finally:
                RELEASING.pop(key, None)


async def release_now(conn) -> dict:
    """«Освободить карту» администратора (`images.release_card`): release слота ocr шлюза одним запросом, итог —
    `{state, message}` как у моделей картинок. Идёт распознавание в студии — не трогать: слот его."""
    if _scanning():
        return {"state": "busy", "message": "идёт распознавание"}
    try:
        r = await upstream.request(conn, "POST", f"{conn.base_url}/pages/ocr-release", timeout=RELEASE_TIMEOUT_SEC,
                                   json={})
    except (httpx.HTTPError, upstream.UpstreamRefused) as e:
        return {"state": "error", "message": f"шлюз недоступен: {type(e).__name__}"}
    if r.status_code == 200:
        LEASED.pop(conn.base_url, None)
        return {"state": "released", "message": "освобождена"}
    if r.status_code == 409:
        return {"state": "busy", "message": upstream.message(r) or "занята распознаванием"}
    return {"state": "error", "message": upstream.gateway_error(r, conn)}


def settle_later() -> None:
    """`_settle` фоном — для обработчиков HTTP: ответ не ждёт шлюза (409 — до RELEASE_RETRIES повторов)."""
    task = asyncio.create_task(_settle())
    SETTLING.add(task)
    task.add_done_callback(SETTLING.discard)


async def settle_user(uid: int) -> bool:
    """Дать release личного подключения завершить запрос и повторы 409 до удаления ключа."""
    def held():
        return any(conn.owner_id == uid for conn in LEASED.values())
    if not held():
        return True
    tasks = {task for task in SETTLING if not task.done()}
    if not tasks:
        settle_later()
        tasks = set(SETTLING)
    budget = (RELEASE_RETRIES + 1) * RELEASE_TIMEOUT_SEC + RELEASE_RETRIES * RETRY_SEC
    try:
        async with asyncio.timeout(budget):
            while tasks and held():
                _, tasks = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    except TimeoutError:
        pass
    return not held()


async def run(job: Job) -> None:
    """Один документ. Итог — в строку последним; затем — `_settle` (release, если в студии больше нечего
    распознавать), звал этот документ шлюз или нет. Оборванный сам карту не освобождает: после stop_user —
    release фоном, после остановки службы — новый процесс после старта (`stop`, `recover`)."""
    row = state.DB.execute("SELECT * FROM scans WHERE id = ?", (job.id,)).fetchone()
    outcome = ("error", INTERRUPTED, None)
    try:
        try:
            job.stage, job.stage_at = "готовлю страницы", clock.NOW()
            state.DB.execute("UPDATE scans SET state = 'working', detail = ? WHERE id = ?", (job.stage, job.id))
            if row["layer_prior"] is not None:
                await _find_lines(job, row)
                outcome = ("done", DONE, None)
                log.info("распознавание %s: строки для PDF найдены", job.id[:8])
            else:
                text = await _recognize_pages(job, row)
                outcome = ("done", DONE, text)
                log.info("распознавание %s: готово, %d стр.", job.id[:8], row["pages"])
        except _Cancelled:
            outcome = ("cancelled", CANCELLED, None)
            log.info("распознавание %s: отменено", job.id[:8])
        except (OcrError, ocr_render.ScanError, media.StorageError) as e:
            outcome = ("error", str(e), None)
            log.info("распознавание %s: ошибка %s", job.id[:8], type(e).__name__)
        except Exception as e:                       # noqa: BLE001 — документ не должен висеть
            outcome = ("error", f"сбой службы: {type(e).__name__}", None)
            log.warning("распознавание %s: сбой %s", job.id[:8], type(e).__name__)
    except asyncio.CancelledError:
        if job.stopped:
            outcome = ("cancelled", CANCELLED, None)
            log.info("распознавание %s: остановлено", job.id[:8])
        raise
    finally:
        try:
            _finish(job.id, *outcome)
        except Exception as error:
            log.error("распознавание %s: итог не записан (%s)", job.id[:8], type(error).__name__)
            failed = state.DB.execute("UPDATE scans SET state='error', detail=?, finished=?"
                                      " WHERE id=? AND finished IS NULL RETURNING attachment_id",
                                      (SAVE_FAILED, clock.NOW(), job.id)).fetchone()
            if failed:
                _attachment(failed["attachment_id"], attachment_marker(SAVE_FAILED))
        finally:
            JOBS.pop(job.id, None)
    await _settle()


async def _runner(user_id: int) -> None:
    # задача создана запросом и унаследовала его закрытые разделы (`auth.guard`): раннеру они чужие — свой файл
    # документа он читает при любой защите (контекст задачи — копия, запрос это не трогает)
    lock_policy.RESTRICTED.set(frozenset())
    try:
        while True:
            row = state.DB.execute("SELECT id FROM scans WHERE user_id = ? AND state = 'queued'"
                                   " ORDER BY created, rowid LIMIT 1", (user_id,)).fetchone()
            if row is None:
                return
            job = JOBS.get(row["id"])
            if job is None:                          # снимка подключения нет — такого быть не должно
                _finish(row["id"], "error", INTERRUPTED)
                continue
            # под эпохой документа, а не запроса, запустившего раннер: живой раннер берёт и поставленные после
            # очистки истории
            with operations.restore(job.epoch or operations.snapshot(user_id)):
                await run(job)
    finally:
        if RUNNERS.get(user_id) is asyncio.current_task():
            del RUNNERS[user_id]


async def request_cancel(user_id: int, scan_id: str) -> str:
    """«Отменить»: ждущий — сразу `cancelled`; идущий — `cancelling` (раннер дождётся страницы). Итог — state."""
    row = state.DB.execute("SELECT state FROM scans WHERE id = ? AND user_id = ? AND deleted IS NULL",
                           (scan_id, user_id)).fetchone()
    if row is None:
        raise HTTPException(404, {"code": "gone", "message": "такого документа нет"})
    if row["state"] == "queued":
        _finish(scan_id, "cancelled", CANCELLED)
        JOBS.pop(scan_id, None)
        log.info("распознавание %s: отменено в очереди", scan_id[:8])
        settle_later()
        return "cancelled"
    job = JOBS.get(scan_id)
    if row["state"] == "working" and job is not None:
        job.cancel = True
        state.DB.execute("UPDATE scans SET state = 'cancelling', detail = ? WHERE id = ?", (CANCELLING, scan_id))
        return "cancelling"
    return row["state"]


def recover() -> None:
    """После перезапуска раннеров нет: идущие — ошибка «прервано перезапуском», у документов из чата — пометка во
    вложении. Ждущие остаются в очереди — их продолжит `resume_queued`; кроме сканов вложений уже отправленного
    хода чата: его ответ `chat.recover` пометил прерванным, а ждущие сканы прерванного хода отменяются, как при
    «Остановить». Слот шлюза прерванного посреди страницы взят, а `LEASED` прежнего процесса — только в памяти:
    его сохранила остановка (`stop`, settings LEASE_KEY), а после аварии — подключения идущих; всё это снова в
    LEASED (`lease_lost`), release — после старта (`resume_queued`)."""
    kept = state.DB.execute("SELECT value FROM settings WHERE key = ?", (LEASE_KEY,)).fetchone()
    state.DB.execute("DELETE FROM settings WHERE key = ?", (LEASE_KEY,))
    for uid, cid in json.loads(kept[0]) if kept is not None else []:
        lease_lost(uid, cid)
    rows = state.DB.execute(
        "SELECT id, user_id, connection_id, state FROM scans s WHERE state IN ('working', 'cancelling')"
        " OR (state = 'queued' AND origin = 'chat'"
        " AND EXISTS (SELECT 1 FROM attachments a WHERE a.id = s.attachment_id AND a.message_id IS NOT NULL))").fetchall()
    for row in rows:
        _finish(row["id"], "error", INTERRUPTED)
        if row["state"] != "queued":
            lease_lost(row["user_id"], row["connection_id"])
    if rows:
        log.warning("распознавания: %d прервано перезапуском", len(rows))


def lease_lost(user_id: int, connection_id: int) -> None:
    """Распознавание прервано перезапуском (и снимок перевода, `translate.recover`): слот его шлюза, возможно,
    взят — в LEASED, release — `_settle` после старта. Подключения нет — аренда кончится сама."""
    try:
        conn = connections.get(user_id, connection_id, gate=False)     # release карты — и без доступа к общему
    except HTTPException:
        return
    LEASED[conn.base_url] = conn


def resume_queued() -> None:
    """Старт службы (после recover и state.HTTP): ждущие документы — снова в очередь своего пользователя с
    подключением документа (его нет — ошибка словами), раннер — с поколением истории старта
    (`operations.snapshot`): очистка истории после него их сохранение запрещает."""
    rows = state.DB.execute("SELECT s.id, s.user_id, s.connection_id, s.mcp_source, s.deleted, u.disabled"
                            " FROM scans s JOIN users u ON u.id=s.user_id WHERE s.state='queued'"
                            " ORDER BY s.created, s.rowid").fetchall()
    for row in rows:
        if row["disabled"] or row["deleted"] is not None:
            # У такой строки не будет раннера. Не оставляем её держать слот в _scanning().
            _finish(row["id"], "cancelled", CANCELLED)
            continue
        try:
            # документ принят до смены правил доступа — доделывается и без доступа к общему подключению
            conn, source = _saved_source(row["user_id"], row, gate=False)
        except HTTPException:
            _finish(row["id"], "error", NO_CONNECTION)
            continue
        JOBS[row["id"]] = Job(id=row["id"], user_id=row["user_id"], conn=conn, mcp_source=source, stage_at=clock.NOW(),
                              epoch=operations.snapshot(row["user_id"]))
    users = {JOBS[row["id"]].user_id for row in rows if row["id"] in JOBS}
    for uid in users:
        kick(uid)
    if users:
        log.info("распознавания: продолжены ждущие у %d пользователей", len(users))
    if LEASED:                                   # слот прерванных перезапуском (`recover`): ждущих нет — release,
        settle_later()                           # есть — `_settle` уступит им, слот освободит конец последнего


async def stop_user(user_id: int) -> None:
    """Стирание истории, удаление и отключение учётки: ждущие отменены, идущий оборван сразу. Затем release
    фоном (стирание его не ждёт): слот держали для отменённых, а оборванную страницу шлюз ещё считает —
    на 409 release повторяет (`release`)."""
    for row in state.DB.execute("SELECT id FROM scans WHERE user_id = ? AND state = 'queued'", (user_id,)).fetchall():
        _finish(row["id"], "cancelled", CANCELLED)
        JOBS.pop(row["id"], None)
    task = RUNNERS.get(user_id)
    if task is not None and not task.done():
        for job in JOBS.values():
            if job.user_id == user_id:
                job.stopped = True
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    settle_later()


async def stop() -> None:
    """Остановка службы: идущие пишут «прервано» и кончаются до закрытия базы; release фоном гаснут. Взятые
    слоты (`LEASED`: оборванная страница, снимок перевода, неудачный release) — в settings LEASE_KEY: их освободит
    новый процесс после старта (`recover`, `resume_queued`), а не аренда шлюза через 900 с."""
    tasks = [t for t in (*RUNNERS.values(), *SETTLING) if not t.done()]
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    if LEASED:
        state.DB.execute("INSERT INTO settings(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                         (LEASE_KEY, json.dumps(sorted({(c.user_id, c.id) for c in LEASED.values()}))))


# ---- API раздела (спека 6.4, 6.6) --------------------------------------------------
# Загрузка — multipart, части `file`: один PDF (все страницы ждут распознавания, слой не читается) или
# 1…PAGES_MAX фото (каждое — как есть, `media_id` своей страницы). Отказы — до записи на шару. Ответы —
# «item» (`_out`), у GET одного документа `pages` — список страниц, а не их число.

router = APIRouter(prefix="/api/ocr")
#: столбцы ленты и ответов — без `text` (весь текст документа нужен только поиску); `failed_pages` — страниц,
#: которые модель не прочла: «готово» их не скрывает
COLUMNS = ("id, user_id, connection_id, model, name, source_media_id, origin, attachment_id, pages, done_pages,"
           " state, detail, created, finished, mcp_source,"
           " (SELECT count(*) FROM scan_pages p WHERE p.scan_id = scans.id AND p.state = 'failed') AS failed_pages")
FORMAT = "нужен один PDF или фото PNG, JPEG, WebP"
TOO_MANY_PAGES = f"больше {ocr_render.PAGES_MAX} страниц — разделите документ"
BAD_RANGE = f"страницы — от 1 до {{}}, не больше {ocr_render.PAGES_MAX} за раз"
PHOTO_MIME = {"PNG": "image/png", "JPEG": "image/jpeg", "WEBP": "image/webp"}
PAGE_TEXT_MAX = 100_000          # правленый текст страницы (`edit_page`); ответ модели — до MAX_TOKENS токенов
LAYER_BROKEN = "PDF со слоем из этого файла не собрать"


def _row(user_id: int, sid: str):
    """Свой документ не из корзины (`deleted`, trash.py), иначе 404."""
    if lock_policy.RESTRICTED.get() and lock_policy.scan_sections(user_id, sid) & lock_policy.RESTRICTED.get():
        raise HTTPException(423, {"code": "locked", "message": "Раздел заблокирован"})
    row = state.DB.execute(f"SELECT {COLUMNS} FROM scans WHERE id = ? AND user_id = ? AND deleted IS NULL",
                           (sid, user_id)).fetchone()
    if row is None:
        raise HTTPException(404, {"code": "gone", "message": "такого документа нет"})
    return row


def _out(row) -> dict:
    job = JOBS.get(row["id"])
    out = {"id": row["id"], "name": row["name"], "state": row["state"],
            "detail": detail(job) if job is not None and row["state"] == "working" else row["detail"],
            "connection_id": row["connection_id"], "model": row["model"], "pages": row["pages"],
            "done_pages": row["done_pages"],
            "failed_pages": row["failed_pages"], "origin": row["origin"], "created": row["created"],
            "finished": row["finished"]}
    if row["mcp_source"]:
        out["mcp"] = mcp_sections.public_media_source(row["mcp_source"])
    return card.mark(out, "ocr", row)


def _page_list(sid: str) -> list[dict]:
    """Страницы документа; `edited` — текст правлен (`edit_page`), распознанный хранится рядом."""
    return [dict(r) | {"edited": bool(r["edited"])} for r in state.DB.execute(
        "SELECT n, state, text, detail, media_id, recognized IS NOT NULL AS edited FROM scan_pages"
        " WHERE scan_id = ? ORDER BY n", (sid,))]


def _stem(name: str) -> str:
    return name.rsplit(".", 1)[0] if "." in name else name


class _Range(ocr_render.ScanError):
    """PDF длиннее PAGES_MAX без диапазона или диапазон мимо документа: 422 `pages` с числом страниц PDF —
    страница предлагает выбрать диапазон и шлёт файл заново."""

    def __init__(self, message: str, total: int):
        super().__init__(message)
        self.total = total


def _inspect(files: list[tuple[str, bytes]], first: "int | None" = None,
             last: "int | None" = None, selected="") -> tuple[range | list[int], list[str]]:
    """Состав загрузки (в потоке): один PDF — (номера его страниц, []), только фото — (номера фото, их форматы
    Pillow). PDF — все страницы или диапазон `first`…`last` (номера исходника с 1, не больше PAGES_MAX страниц;
    одна граница — другая по краю документа); у фото диапазон не действует. Иначе — ScanError словами."""
    def selection(count):
        import pdf_tools
        try:
            if len(selected) > 400 or first is not None or last is not None:
                raise ValueError()
            pages = sorted(i+1 for i in pdf_tools._page_indices(selected, count))
            if len(pages) > ocr_render.PAGES_MAX:
                raise ValueError()
            return pages
        except ValueError:
            raise _Range(BAD_RANGE.format(count), count) from None

    if len(files) == 1 and files[0][1].startswith((b"II*\x00", b"MM\x00*")):
        import io
        from PIL import Image, ImageOps
        try:
            with Image.open(io.BytesIO(files[0][1]), formats=("TIFF",)) as image:
                pages = selection(image.n_frames) if selected else list(range(1, image.n_frames+1))
                if len(pages) > ocr_render.PAGES_MAX:
                    raise _Range(TOO_MANY_PAGES, image.n_frames)
                converted = []
                size = 0
                for n in pages:
                    image.seek(n-1)
                    if image.width * image.height > ocr_render.image_upload.VIDEO_PIXELS:
                        raise ocr_render.ScanError(ocr_render.PHOTO_TOO_BIG, 413)
                    frame = ImageOps.exif_transpose(image).convert("RGB")
                    frame.thumbnail((ocr_render.MAX_SIDE, ocr_render.MAX_SIDE))
                    raw = ocr_render._png(frame)
                    size += len(raw)
                    if size > documents.DOC_MAX:
                        raise ocr_render.ScanError(TOO_MANY_PAGES, 413)
                    converted.append((f"{files[0][0]}.{n}.png", raw))
                files[:] = converted
                return pages, ["PNG"] * len(pages)
        except (OSError, EOFError, Image.DecompressionBombError):
            raise ocr_render.ScanError(ocr_render.BROKEN) from None
    if any(data[:5] == b"%PDF-" or name.lower().endswith(".pdf") for name, data in files):
        if len(files) != 1:
            raise ocr_render.ScanError(FORMAT, 415)
        total = ocr_render.pdf_page_count(files[0][1])
        if total == 0:
            raise ocr_render.ScanError(ocr_render.BROKEN)
        if selected:
            return selection(total), []
        if first is None and last is None:
            if total > ocr_render.PAGES_MAX:
                raise _Range(TOO_MANY_PAGES, total)
            return range(1, total + 1), []
        first, last = 1 if first is None else first, total if last is None else last
        if not 1 <= first <= last <= total or last - first + 1 > ocr_render.PAGES_MAX:
            raise _Range(BAD_RANGE.format(total), total)
        return range(first, last + 1), []
    formats = []
    for _, data in files:
        try:
            formats.append(ocr_render.check_photo(data))
        except ocr_render.ScanError as e:
            if e.status == 415:
                raise ocr_render.ScanError(FORMAT, 415) from None
            raise
    return range(1, len(files) + 1), formats


async def _drop(user_id: int, media_ids: list[str]) -> None:
    for media_id in media_ids:
        await media.delete_async(user_id, media_id)


def _int_header(request: Request, key: str) -> "int | None":
    if key not in request.headers:
        return None
    value = request.headers[key].strip()
    page = key.endswith("-page")
    if value.isascii() and value.isdigit() and len(value) <= (9 if page else 18):
        return int(value)
    if page:
        raise HTTPException(422, {"code": "pages", "message": "Проверьте номера и диапазоны страниц PDF"})
    raise HTTPException(422, {"code": "connection", "message": "подключение недоступно"})


def model_header(request):
    from urllib.parse import unquote
    if "x-studio-model-encoded" in request.headers:
        return unquote(request.headers["x-studio-model-encoded"])
    return request.headers.get("x-studio-model")


@router.post("", status_code=202)
async def upload(request: Request):
    uid = request.state.user.id
    conn, model, mcp_source = _source(uid, mcp_sections.media_source_header(request),
                                      _int_header(request, "x-studio-connection"), model_header(request))
    try:
        files = await documents.read_uploads(request, ocr_render.PAGES_MAX)
        numbers, formats = await asyncio.to_thread(_inspect, files, _int_header(request, "x-studio-first-page"),
                                                   _int_header(request, "x-studio-last-page"),
                                                   request.headers.get("x-studio-pages", ""))
    except documents.DocumentError as e:
        raise HTTPException(e.status, {"code": "upload", "message": str(e)}) from None
    except _Range as e:
        raise HTTPException(422, {"code": "pages", "message": str(e), "pages": e.total,
                                  "max": ocr_render.PAGES_MAX}) from None
    except ocr_render.ScanError as e:
        raise HTTPException(e.status, {"code": "format" if e.status == 415 else "scan", "message": str(e)}) from None
    saved: list[str] = []
    try:
        if formats:
            for (name, data), fmt in zip(files, formats):
                saved.append(await media.save_async(uid, data, PHOTO_MIME[fmt], name))
        else:
            saved.append(await media.save_async(uid, files[0][1], "application/pdf", files[0][0]))
    except media.StorageError as e:
        await _drop(uid, saved)
        raise HTTPException(503, {"code": "storage", "message": str(e)}) from None
    except HTTPException:
        await _drop(uid, saved)
        raise
    if not all(media.alive(uid, m) for m in saved):          # история стёрта, пока шла запись
        await _drop(uid, saved)
        raise HTTPException(409, {"code": "gone", "message": "файл удалён во время загрузки"})
    if formats:
        pages = [{"n": n, "state": "waiting", "media_id": m, "text": None} for n, m in zip(numbers, saved)]
    else:
        pages = [{"n": n, "state": "waiting", "media_id": None, "text": None} for n in numbers]
    try:
        sid = create(uid, conn, model, files[0][0], origin="section",
                     source_media_id=None if formats else saved[0], pages=pages, mcp_source=mcp_source)
    except HTTPException:                                    # очередь полна
        await _drop(uid, saved)
        raise
    kick(uid)
    log.info("ocr %s: принят, %d стр.", sid[:8], len(pages))
    return _out(_row(uid, sid))


@router.get("")
async def list_scans(request: Request, before: "float | None" = None,
                     before_id: "str | None" = Query(None, max_length=64), limit: int = Query(60, ge=1, le=100)):
    """Новые сверху; следующая страница — before=<created>&before_id=<id> последней. Сканы закрытого чата или
    перевода (lock_policy.hidden_scans) в ленту не идут: защищён раздел, что их завёл."""
    uid = request.state.user.id
    closed, args = lock_policy.hidden_scans(uid, lock_policy.RESTRICTED.get())
    rows = db.page(state.DB, "scans", uid, before, before_id, limit, COLUMNS,
                   " AND deleted IS NULL" + (f" AND id NOT IN ({closed})" if closed else ""), args)
    return {"items": [_out(r) for r in rows]}


@router.get("/{sid}")
async def get_scan(sid: str, request: Request, brief: bool = False):
    """Документ и его страницы: `pages` — список `{n, state, text, detail, media_id}`, `tables` — сколько в них
    таблиц (выгрузки xlsx и csv). `brief=1` — только состояние, `pages` — число, как в ленте: опрос чата раз в
    секунды не тянет тексты всех страниц."""
    row = _row(request.state.user.id, sid)
    if brief:
        return _out(row)
    return _full(row)


def _full(row) -> dict:
    """Документ со страницами и числом таблиц — ответ GET и правки страницы."""
    pages = _page_list(row["id"])
    return _out(row) | {"pages": pages, "tables": len(exports.tables(pages))}


class RenameIn(BaseModel):
    name: str = Field(max_length=documents.NAME_MAX * 4)       # предел имени — documents.rename


@router.patch("/{sid}")
async def rename(sid: str, body: RenameIn, request: Request):
    """Имя документа — в любом состоянии (раннер его не читает); поиск подхватывает триггер search_scans_au.
    Расширение прежнего имени остаётся: по нему выгрузка и вложение чата берут основу имени."""
    uid = request.state.user.id
    try:
        name = documents.rename(body.name, _row(uid, sid)["name"], documents.NAME_MAX)
    except ValueError as e:
        raise HTTPException(422, {"code": "input", "message": str(e)}) from None
    state.DB.execute("UPDATE scans SET name = ? WHERE id = ?", (name, sid))
    log.info("ocr %s: переименован", sid[:8])
    return _out(_row(uid, sid))


class PageIn(BaseModel):
    text: str = Field(max_length=PAGE_TEXT_MAX * 4)              # предел текста — edit_page


def _editable(user_id: int, sid: str, n: int):
    """Документ, чью страницу `n` правят: кончился, страница с текстом (`done`, `layer`); иначе отказ словами."""
    row = _row(user_id, sid)
    if row["state"] not in TERMINAL:
        raise HTTPException(409, {"code": "running", "message": "документ ещё распознаётся"})
    page = state.DB.execute("SELECT state FROM scan_pages WHERE scan_id = ? AND n = ?", (sid, n)).fetchone()
    if page is None:
        raise HTTPException(404, {"code": "gone", "message": "такой страницы нет"})
    if page["state"] not in ("done", "layer"):
        raise HTTPException(409, {"code": "page", "message": "править можно только страницу с текстом"})
    return row


def _edited(row) -> None:
    """После правки страницы (в её транзакции): текст документа — в поиск (search_scans_au), у готового
    документа из чата — в ещё не отправленное вложение. Отправленное вложение — история хода, оно не меняется."""
    sid = row["id"]
    state.DB.execute("UPDATE scans SET text = ? WHERE id = ?", (_text(sid) or None, sid))
    if row["attachment_id"] is not None and row["state"] == "done":
        text = attachment_text(sid)
        state.DB.execute("UPDATE attachments SET text = ?, chars = ? WHERE id = ? AND message_id IS NULL",
                         (text, len(text), row["attachment_id"]))


@router.patch("/{sid}/pages/{n}")
async def edit_page(sid: str, n: int, body: PageIn, request: Request):
    """«Править» страницу кончившегося документа (`_editable`): `text` — правленый, его берут выгрузки, «В чат»,
    перевод, ссылка «Поделиться» и поиск; распознанный до первой правки — в `recognized` (`edited` страницы).
    Текст, равный распознанному, отметку снимает. Пустой или длиннее PAGE_TEXT_MAX — 422 `input`. Ответ — документ
    со страницами, как GET."""
    uid = request.state.user.id
    row = _editable(uid, sid, n)
    text = documents.nfc(body.text).strip()
    if not text:
        raise HTTPException(422, {"code": "input", "message": "текст страницы пуст"})
    if len(text) > PAGE_TEXT_MAX:
        raise HTTPException(422, {"code": "input", "message": (
            f"текст страницы длиннее {PAGE_TEXT_MAX:,} знаков".replace(",", " "))})
    state.DB.execute("BEGIN")
    try:
        # SET видит прежнюю строку: recognized — распознанный до первой правки
        warning = ocr_quality.text_warning(text)
        state.DB.execute("UPDATE scan_pages SET text = ?, recognized = CASE WHEN coalesce(recognized, text) = ?"
                         " THEN NULL ELSE coalesce(recognized, text) END, detail = CASE WHEN detail IN (?, ?) THEN detail"
                         " ELSE ? END WHERE scan_id = ? AND n = ?",
                         (text, text, *ocr_quality.INCOMPLETE, warning, sid, n))
        _edited(row)
        state.DB.execute("COMMIT")
    except BaseException:
        state.DB.execute("ROLLBACK")
        raise
    log.info("ocr %s: страница %d правлена", sid[:8], n)
    return _full(_row(uid, sid))


@router.delete("/{sid}/pages/{n}/edit")
async def restore_page(sid: str, n: int, request: Request):
    """«Вернуть распознанное»: текст страницы — распознанный до первой правки, отметка снята; не правили — как
    есть. Ответ — документ со страницами."""
    uid = request.state.user.id
    row = _editable(uid, sid, n)
    state.DB.execute("BEGIN")
    try:
        original = state.DB.execute("SELECT recognized FROM scan_pages WHERE scan_id = ? AND n = ?",
                                    (sid, n)).fetchone()[0]
        if original is not None:
            state.DB.execute("UPDATE scan_pages SET text = recognized, recognized = NULL,"
                             " detail = CASE WHEN detail IN (?, ?) THEN detail ELSE ? END WHERE scan_id = ? AND n = ?",
                             (*ocr_quality.INCOMPLETE, ocr_quality.text_warning(original), sid, n))
        _edited(row)
        state.DB.execute("COMMIT")
    except BaseException:
        state.DB.execute("ROLLBACK")
        raise
    log.info("ocr %s: страница %d — распознанный текст", sid[:8], n)
    return _full(_row(uid, sid))


@router.post("/{sid}/cancel")
async def cancel(sid: str, request: Request):
    return {"state": await request_cancel(request.state.user.id, sid)}


class RetryIn(BaseModel):
    page: int | None = Field(default=None, ge=1)
    connection_id: int | None = None
    model: str | None = Field(default=None, max_length=200)
    mcp: mcp_sections.MediaSource | None = None


def _source(uid, selection, connection_id=None, model=None):
    if selection is None:
        conn, model = sections.resolve(uid, "ocr", connection_id, model)
        return conn, model, None
    source = mcp_sections.pin_media_source(uid, "ocr", selection)
    model = mcp_sections.clean_text(source["arguments"].get("model"), 200) or source["tool"]
    return None, model, source


@router.post("/{sid}/retry", status_code=202)
async def retry_scan(sid: str, body: RetryIn, request: Request):
    """«Повторить страницу» (`page`) или «Распознать заново» (без `page`) кончившегося документа — `retry`. С
    `connection_id`/`model` (`sections.resolve`) другого движка, чем у документа, — новый документ (`again`): ответ —
    он; тот же движок — как без них. Страницу повторяют только движком документа."""
    uid = request.state.user.id
    row = _row(uid, sid)
    if body.connection_id is not None or body.model or body.mcp:
        if body.page is not None:
            raise HTTPException(422, {"code": "input", "message": "страницу повторяют тем же движком"})
        conn, model, source = _source(uid, body.mcp, body.connection_id, body.model)
        if source or (conn.id, model) != (row["connection_id"], row["model"]):
            sid = again(uid, sid, conn, model, mcp_source=source)
            kick(uid)
            log.info("ocr %s: заново другим движком", sid[:8])
            return _out(_row(uid, sid))
    retry(uid, sid, body.page)
    kick(uid)
    return _out(_row(uid, sid))


@router.delete("/{sid}", status_code=204)
async def delete(sid: str, request: Request):
    """Кончившийся документ — в корзину (`deleted`, trash.py); строка, страницы и файлы — до `purge`."""
    uid = request.state.user.id
    row = _row(uid, sid)
    if row["state"] not in TERMINAL:
        raise HTTPException(409, {"code": "running", "message": "сначала отмените"})
    state.DB.execute("UPDATE scans SET deleted = ?, trashed_with_translation = 0 WHERE id = ?", (clock.NOW(), sid))
    log.info("ocr %s: в корзине", sid[:8])
    return Response(status_code=204)


async def purge(user_id: int, item_id: str) -> None:
    """Окончательно (`remove`); строки уже нет — ничего."""
    row = state.DB.execute("SELECT id, source_media_id FROM scans WHERE id = ? AND user_id = ?",
                           (item_id, user_id)).fetchone()
    if row is not None:
        await remove(user_id, row)


async def remove(user_id: int, row) -> None:
    """Кончившийся документ (строка `scans` с `id` и `source_media_id`): строка (страницы — каскадом), затем
    файлы, на которые больше ничто не ссылается. И окончательное удаление записи перевода с её сканом
    (`translate.purge`)."""
    sid = row["id"]
    files = {row["source_media_id"], *(p["media_id"] for p in _page_list(sid))} - {None}
    state.DB.execute("DELETE FROM scans WHERE id = ?", (sid,))
    for media_id in files:
        if not media.referenced(user_id, media_id):
            await media.delete_async(user_id, media_id)
    log.info("ocr %s: удалён", sid[:8])


def _readable(user_id: int, sid: str):
    """Кончившийся документ (и с ошибкой, и отменённый), где есть страница с текстом: выгрузка и «В чат» отдают
    распознанное, остальные страницы — пометкой. Идёт — 409 `running`, текста нет — 409 `empty`."""
    row = _row(user_id, sid)
    if row["state"] not in TERMINAL:
        raise HTTPException(409, {"code": "running", "message": "документ ещё не распознан"})
    if state.DB.execute("SELECT 1 FROM scan_pages WHERE scan_id = ? AND state IN ('done', 'layer') LIMIT 1",
                        (sid,)).fetchone() is None:
        raise HTTPException(409, {"code": "empty", "message": "в документе нет распознанного текста"})
    return row


def _layer_lines(page) -> list:
    """Строки слоя страницы для `ocr_pdf`: распознанная — по рамкам (`find_lines`), без них (правленая, s06, ответ
    без координат, рамок не искали) — её текст без координат; страница слоя PDF несёт свой текст, прочие — без."""
    if page["state"] != "done":
        return []
    boxes = json.loads(page["boxes"]) if page["recognized"] is None and page["boxes"] else []
    if boxes:
        return [(text, tuple(box)) for text, *box in boxes]
    return ocr_pdf.flow(exports.md_plain(page["text"] or ""))


async def _file(user_id: int, media_id: str) -> bytes:
    try:
        return await _read(user_id, media_id)
    except _Missing:
        raise HTTPException(404, media.GONE) from None
    except OcrError as e:
        raise HTTPException(503, {"code": "storage", "message": str(e)}) from None


async def _layer_pdf(user_id: int, row) -> bytes:
    """«PDF со слоем» (`ocr_pdf.build`): страницы PDF-исходника — сами страницы исходника, фото — картинками; слой —
    `_layer_lines`. Рамки, которых ещё нет, выгрузка не ищет: их ищет `find_lines` до неё."""
    source = await _file(user_id, row["source_media_id"]) if row["source_media_id"] else None
    plan = []
    for p in state.DB.execute("SELECT n, state, text, recognized, boxes, media_id FROM scan_pages WHERE scan_id = ?"
                              " ORDER BY n", (row["id"],)).fetchall():
        lines = await asyncio.to_thread(_layer_lines, p)
        if source is not None:
            plan.append(ocr_pdf.Page(index=p["n"] - 1, lines=lines))
        elif p["media_id"] is None and p["state"] in ("failed", "blank"):
            plan.append(ocr_pdf.Page())
        else:
            plan.append(ocr_pdf.Page(image=await _file(user_id, p["media_id"]), lines=lines))
    try:
        return await asyncio.to_thread(ocr_pdf.build, source, plan)
    except Exception:                                 # noqa: BLE001 — pypdf и Pillow падают на чужом файле по-разному
        log.info("ocr %s: PDF со слоем не собран", row["id"][:8])
        raise HTTPException(422, {"code": "pdf", "message": LAYER_BROKEN}) from None


@router.get("/{sid}/export")
async def export(sid: str, request: Request,
                 format: str = Query(..., pattern="^(txt|md|docx|xlsx|csv|pdf)$"),  # noqa: A002
                 lang: exports.Lang = "ru"):
    """Документ с распознанным (`_readable`) файлом: имя — по документу («Договор.pdf» → «Договор.docx»);
    заголовки страниц и пометки — на языке `lang` (exports.Lang). xlsx и csv — только таблицы документа
    (`exports.tables`); таблиц нет — 409 `no_tables`. pdf — «PDF со слоем» (`_layer_pdf`)."""
    row = _readable(request.state.user.id, sid)
    pages, stem = _page_list(sid), _stem(row["name"])
    name = f"{stem}.{format}"
    if format == "pdf":
        return Response(await _layer_pdf(request.state.user.id, row), media_type="application/pdf",
                        headers={"Content-Disposition": media.disposition(name), "Cache-Control": "no-store"})
    if format in ("xlsx", "csv"):
        catalog = await asyncio.to_thread(exports.table_catalog, pages)
        if not catalog:
            raise HTTPException(409, {"code": "no_tables", "message": "в документе нет таблиц"})
        grids = [grid for grid, _, _ in catalog]
        index = [(page, caption) for _, page, caption in catalog]
        if format == "xlsx":
            body = await asyncio.to_thread(exports.xlsx, grids, lang, index=index)
        else:
            body, name = await asyncio.to_thread(exports.tables_csv, grids, stem, index=index, lang=lang)
    elif format == "docx":
        body = await asyncio.to_thread(exports.pages_docx, pages, stem, lang)
    else:
        document = exports.pages_txt if format == "txt" else exports.pages_md
        body = (await asyncio.to_thread(document, pages, lang)).encode("utf-8")
    return Response(body, media_type=exports.TYPES[name.rsplit(".", 1)[1]],
                    headers={"Content-Disposition": media.disposition(name), "Cache-Control": "no-store"})


@router.post("/{sid}/layer")
async def layer(sid: str, request: Request):
    """«Скачать ▾ → PDF со слоем»: рамки строк — `find_lines`. `ready` — выгрузка pdf готова сразу; иначе документ
    ищет строки как идущий (опрос, «Отменить», «В работе»), затем `GET …/layer`."""
    uid = request.state.user.id
    queued = find_lines(uid, sid)
    if queued:
        kick(uid)
    return {"ready": not queued}


@router.get("/{sid}/layer")
async def layer_state(sid: str, request: Request):
    """Выгрузка pdf готова без карты (`ready`); `error` — отказ последнего поиска строк словами."""
    uid = request.state.user.id
    row = _row(uid, sid)
    return {"ready": row["state"] in TERMINAL and _lines_conn(uid, row) is None, "error": LINES_FAILED.get(sid)}


@router.post("/{sid}/attachments", status_code=201)
async def to_chat(sid: str, request: Request):
    """Распознанный текст — неотправленным документом чата «<имя>.md» (свой файл): дальше это обычное
    вложение. Подтверждения для внешней модели нет (спека 6.4): документ — свой."""
    uid = request.state.user.id
    row = _readable(uid, sid)
    mcp_sections.require_media_share(row)
    text = exports.pages_md(_page_list(sid))
    if len(text) > documents.TEXT_MAX_CHARS:
        raise HTTPException(413, {"code": "too_big", "message": (
            f"текст длиннее {documents.TEXT_MAX_CHARS:,} знаков — в чат его не передать".replace(",", " "))})
    name = f"{_stem(row['name'])}.md"
    try:
        media_id = await media.save_async(uid, text.encode("utf-8"), "text/markdown", name)
    except media.StorageError as e:
        raise HTTPException(503, {"code": "storage", "message": str(e)}) from None
    att_id = uuid.uuid4().hex
    state.DB.execute("INSERT INTO attachments(id, user_id, message_id, kind, name, media_id, text, chars, created)"
                     " VALUES (?, ?, NULL, 'document', ?, ?, ?, ?, ?)",
                     (att_id, uid, name, media_id, text, len(text), clock.NOW()))
    log.info("вложение %s: из распознавания %s, %d знаков", att_id[:8], sid[:8], len(text))
    return {"id": att_id, "kind": "document", "name": name, "chars": len(text), "media_id": media_id, "text": text,
            "tokens": chat.estimate_tokens([{"role": "user", "content": text}])}
