"""Знания (спека 2026-11-21-studio-source-capabilities-design, п. 15): поиск по большим вложениям чата и базы знаний.

- Документ — строка `kb_documents`: базы (`kb_id`) или большого вложения диалога (`attachment_id`). Его текст режется на
  куски `chunks` (CHUNK_CHARS знаков с перекрытием OVERLAP) — `kb_chunks` с FTS5 `kb_fts` (триггеры шага 58 сворачивают
  «ё» в «е», `db.YO`; запрос — так же). Оригинал файла базы и скрытые поля хранятся отдельно в шифрованном виде.
- Источник эмбеддингов — только общее подключение через сервер (`settings` SOURCE_KEY = `{connection_id, embed_model,
  rerank_model | null}`, панель администратора). Нет источника — только BM25, всё работает: документ сразу `ready`.
  С источником `index` пишет куски сразу (BM25 находит их тотчас), а векторы считает фоновый обработчик (`kick`):
  `queued` → `ready` или `error` (куски остаются — BM25 работает). Смена модели эмбеддингов — векторы заново.
- Cleaner (cleaner_route.py): внешний источник при принудительном режиме не используется вовсе (`_source_conn`, у всех
  только BM25, панель предупреждает — `source_off`); диалог через Cleaner не отдаёт внешнему источнику ни запроса, ни
  кусков на переранжирование, ни своих больших вложений (`vectors_for`).
- `embed` — `POST <api>/embeddings` пачками по EMBED_BATCH, вектор — float32 `array('f')` единичной длины (близость —
  скалярное произведение); `rerank` — `POST <api>/rerank {model, query, documents}` → `results[{index,
  relevance_score}]`. Отказ источника при поиске — без векторов или без переранжирования, не ошибка.
- `search` — BM25 топ-CANDIDATES ∪ векторы топ-CANDIDATES → RRF (RRF_K) → переранжирование → TOP_K кусков `Hit`.
- Большое вложение: ход решает сам (`chat._excerpt_plan`) — целиком, если запрос помещается в контекст модели;
  иначе (или предел не известен, а текст длиннее INLINE_TOKENS) — документ с `attachment_id` (`adopt`), модель
  получает выдержки по последнему сообщению (`for_turn`, `excerpts`); снова целиком — документ удаляется (`release`).
  Базы, выбранные в диалоге (`chat_kbs`), — блоком `block` в сообщение пользователя хода; встроенный инструмент
  `knowledge_search` (chat_tools.py). Поиск хода — после начала ответа (`chat.StreamTask`), источник ждёт
  TURN_TIMEOUT_SEC.
- Базы: личные (`user_id` — владелец; видит и удаляет только он, администратор — нет) и общие (`user_id NULL`, панель
  администратора): правил `kb_rules` нет — всем, есть — участникам их групп, администратору — всегда. Удаление личной
  базы и документа — в корзину (trash.py, `deleted`); общих — из панели сразу.
- В журнал — только id, коды и числа: ни текстов, ни запросов, ни имён документов и баз, ни имён моделей.
"""
import asyncio
import logging
import uuid
from dataclasses import dataclass
from typing import Any
from urllib.parse import unquote

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

import access
import auth
import cleaner_route
import clock
import connections
import documents
import operations
import protected_policy
from studio_native import core, execute
import state

CHUNK_CHARS = 1500
OVERLAP = 200
INLINE_TOKENS = 30_000
TOP_K = 6
CANDIDATES = 30                  # кусков BM25 и векторов до слияния
RRF_K = 60
EMBED_BATCH = 64
QUERY_WORDS = 32                 # слов запроса в BM25
QUERY_MAX = 500                  # знаков запроса инструмента
NAME_MAX = 100                   # имя базы
NAME_WORDS = "имя базы — от 1 до 100 знаков"
PERSONAL_BASES_MAX = 50
PERSONAL_DOCS_MAX = 1000
PERSONAL_CHARS_MAX = 50_000_000
PERSONAL_ORIGINALS_MAX = 512 << 20
TIMEOUT_SEC = 120                # векторы кусков фоновой индексацией (`_vectors`)
#: вектор запроса и переранжирование в ходе и в `knowledge_search`: ответ ждёт; отказ источника в ходе запоминается
#: (`cache["down"]`) — дальше без векторов и без переранжирования
TURN_TIMEOUT_SEC = 15
SOURCE_KEY = "knowledge_source"
GONE = {"code": "gone", "message": "такой базы знаний нет"}
DOC_GONE = {"code": "gone", "message": "такого документа нет"}
EMPTY = "в документе нет текста"
NOTHING = "В базах знаний ничего не найдено."
QUOTA = {"code": "knowledge_quota", "message": "достигнут предел личных баз знаний — освободите место в корзине"}

log = logging.getLogger("studio")
router = APIRouter(prefix="/api")
ACTIVE_USER = None
INDEX_QUERIES = core.knowledge_index_queries()
WORKER: list = []                # обработчик векторов (одна задача на цикл событий)


class SourceError(Exception):
    """Источник эмбеддингов не ответил как надо (код или форма ответа); `code` — для журнала."""

    def __init__(self, code: "int | str"):
        super().__init__(str(code))
        self.code = code


@dataclass(frozen=True)
class Hit:
    doc_name: str
    n: int                       # номер куска в документе, с 1
    text: str
    score: float
    doc_id: str = ""             # id документа (`kb_documents`) — источник под ответом (`hits_view`, `chunk`)


chunks = core.knowledge_split_text
source = core.knowledge_current_source


class SourceIn(BaseModel):
    connection_id: "int | None" = None           # None — без источника (только BM25)
    embed_model: str = Field("", max_length=200)
    rerank_model: "str | None" = Field(None, max_length=200)


def set_source(body: SourceIn) -> "dict | None":
    """Источник — общее подключение через сервер; смена подключения или модели эмбеддингов — векторы заново."""
    return core.knowledge_set_source(body)


# Для защищённого диалога или диалога через Cleaner ядро проверяет
# доверие к источнику до отправки запроса, вложений и выдержек.
_shared = core.knowledge_shared_source
_source_blocked = core.knowledge_blocked_source
_source_conn = core.knowledge_connection
source_off = core.knowledge_source_off
vectors_for = core.knowledge_vectors_allowed
_private_attachment = core.knowledge_private_attachment
_pack = core.knowledge_pack_vector


async def _post(conn, path: str, body: dict, timeout: float) -> dict:
    return await execute(core.knowledge_post(conn, path, body, timeout))


async def embed(texts: list[str], timeout: float = TIMEOUT_SEC, *, internal=False) -> list[bytes]:
    """Векторы текстов (`POST <api>/embeddings` пачками по EMBED_BATCH); нет источника или отказ — SourceError."""
    return await execute(core.knowledge_embed(_source_conn(internal=internal), texts, EMBED_BATCH,
                                               timeout, SourceError, _post))


async def rerank(query: str, docs: list[str], *, internal=False) -> list[float]:
    """Оценки кусков по порядку `docs` (`POST <api>/rerank`, ждёт TURN_TIMEOUT_SEC); нет модели переранжирования —
    SourceError."""
    return await execute(core.knowledge_rerank_query(_source_conn(internal=internal), query, docs))


# ---- индекс ---------------------------------------------------------------------

index = core.knowledge_index_text


def kick() -> None:
    """Обработчик векторов, если он не идёт: документы `queued` по очереди. Строка документа пишется до `kick`, а
    обработчик кончается без await после пустой выборки — новый документ не потеряется."""
    core.knowledge_start_worker(WORKER, _drain)


async def stop():
    await execute(core.knowledge_stop_worker(WORKER))


async def stop_user(uid):
    await execute(core.knowledge_stop_owner(uid))


async def _drain() -> None:
    await execute(core.knowledge_drain())


complete_text = core.knowledge_complete_text


async def _vectors(doc_id: str) -> None:
    """Векторы кусков документа пачками; документ удалили — пачки пишутся мимо, обработчик идёт дальше."""
    await execute(core.knowledge_index_batches(doc_id, CHUNK_CHARS, OVERLAP))


def resume() -> None:
    """При старте службы: документы, чьи векторы прервал перезапуск, — дальше."""
    core.knowledge_resume_worker()


queue_missing_vectors = core.knowledge_queue_vectors


async def settle() -> None:
    """Дождаться обработчика векторов (тесты)."""
    while WORKER and not WORKER[0].done():
        await asyncio.gather(WORKER[0], return_exceptions=True)
        await asyncio.sleep(0)


# ---- доступ ---------------------------------------------------------------------

visible_ids = core.knowledge_visible_bases
_documents = core.knowledge_documents_for
bases = core.knowledge_list_bases
shared_bases = core.knowledge_list_shared
chat_kbs = core.knowledge_chat_sources
big_attachments = core.knowledge_big_attachments
offered = core.knowledge_can_search


# ---- поиск ----------------------------------------------------------------------

_scope = core.knowledge_document_scope
_match = core.knowledge_match


async def _nearest(vector: bytes, queries: tuple) -> list[int]:
    """Поиск по близости векторов с отдельным соединением в потоке чтения."""
    import db
    return await asyncio.to_thread(core.knowledge_nearest, db.reader(state.DB), vector, queries)


async def _search(uid: int, query: str, docs: dict, k: int, cache: dict, vectors: bool = True, *, internal=False) -> list[Hit]:
    """`vectors` False — только BM25: ни вектора запроса, ни переранжирования (`vectors_for`)."""
    return await execute(core.knowledge_search(query, docs, k, cache, vectors, internal))


async def search(uid: int, query: str, *, kb_ids=(), attachment_ids=(), k: int = TOP_K,
                 cache: "dict | None" = None, vectors: bool = True, internal=False) -> list[Hit]:
    """Куски документов видимых баз `kb_ids` и больших вложений учётки `attachment_ids` по запросу: BM25 топ-30 ∪
    векторы топ-30 → RRF → переранжирование; не больше `k`. `cache` — общий на ход (отказ источника, векторы);
    `vectors` False — только BM25 (`vectors_for`)."""
    return await _search(uid, query, _scope(uid, kb_ids, attachment_ids), k, {} if cache is None else cache, vectors,
                         internal=internal)


# Источники под ответом остаются доступны по id и номеру куска,
# пока видна база или сохранилось исходное вложение этого диалога.
hits_view = core.knowledge_hits_view
_chunk_hash = core.knowledge_chunk_hash
chunk = core.knowledge_chunk


def render(hits: list[Hit]) -> str:
    """Найденное для модели: кусок — `<excerpt source n>`."""
    return core.knowledge_snippets(hits, False, False)


def block(hits: list[Hit]) -> str:
    """Найденное в базах диалога — в начало сообщения пользователя хода."""
    return core.knowledge_snippets(hits, False, True)


def excerpts(hits: list[Hit]) -> str:
    """Выдержки большого вложения (по номеру куска) вместо всего текста."""
    return core.knowledge_snippets(hits, True, False)


_head = core.knowledge_doc_head
heads = core.knowledge_heads


async def for_turn(uid: int, chat_id: str, query: str, attachment_ids=(),
                   cache: "dict | None" = None, vectors: bool = True, own=(),
                   found: "list | None" = None, *, internal=False) -> tuple[dict[str, str], str]:
    """Знания хода по его сообщению `query`: выдержки вложений `attachment_ids`, которые модель получает выдержками
    (`adopt`; id вложения → текст выдержек), и блок найденного (пусто — ничего не нашлось). Вложения сообщения хода
    (`own`) — выдержками по вопросу (ничего — начало документа); прочие — началом (`heads`), а найденное по вопросу в
    них — в блок вместе с найденным в базах диалога: старое сообщение от нового вопроса не меняется (спека п. 34).
    `cache` — общий на ход (вектор запроса, отказ источника); `vectors` False — только BM25 (`vectors_for`). `found`
    (список) получает куски, найденные по вопросу, — выдержки вложений хода и блок; начало документа, взятое за
    неимением совпадений, — нет (источники шага «Знания», спека 2026-11-25 п. 28)."""
    inputs = uid, chat_id, iter(attachment_ids), own
    return await execute(core.knowledge_turn(inputs, query, cache, found, vectors, internal, TOP_K))


adopt = core.knowledge_adopt_attachment
release = core.knowledge_release_attachments


# ---- базы -----------------------------------------------------------------------

class BaseIn(BaseModel):
    name: str = Field(max_length=NAME_MAX)


class ChatKbsIn(BaseModel):
    kb_ids: list[str] = Field(max_length=32)


_name = core.knowledge_base_name


def create_base(owner: "int | None", name: str) -> dict:
    return core.knowledge_new_base(owner, name, lambda: uuid.uuid4().hex)


def _base(owner: "int | None", kb_id: str):
    """Живая база владельца (`None` — общая); иначе 404."""
    return core.knowledge_require_base(owner, kb_id, None)


async def add_document(owner: "int | None", kb_id: str, request: Request) -> dict:
    """Принять файл и повторно проверить доступ и квоту в транзакции добавления."""
    return await execute(core.knowledge_receive(owner, kb_id, request, unquote, auth.recheck))


def _doc(owner: "int | None", kb_id: str, doc_id: str):
    return core.knowledge_require_base(owner, kb_id, doc_id)


retry_document = core.knowledge_retry_document


@router.post("/knowledge/{kb_id}/documents/{doc_id}/retry")
async def retry_personal(kb_id: str, doc_id: str, request: Request):
    operations.check(request.state.user.id)
    return retry_document(request.state.user.id, kb_id, doc_id)


def delete_shared(kb_id: str) -> None:
    """Общая база — из панели сразу и окончательно (куски — каскадом)."""
    core.knowledge_delete_shared(kb_id, None)


def delete_shared_document(kb_id: str, doc_id: str) -> None:
    core.knowledge_delete_shared(kb_id, doc_id)


def set_access(kb_id: str, groups: "list[int] | None") -> list[int]:
    """None — всем; список групп (не пустой) — их участникам; администратору — всегда."""
    return core.knowledge_set_groups(kb_id, groups)


async def purge_base(user_id: "int | None", kb_id: str) -> None:
    """Окончательно (корзина): база с документами и кусками — каскадом."""
    core.knowledge_purge(user_id, kb_id, False)


async def purge_document(user_id: "int | None", doc_id: str) -> None:
    core.knowledge_purge(user_id, doc_id, True)


@router.get("/knowledge", response_model=dict[str, Any])
async def list_bases(request: Request):
    return {"items": bases(request.state.user.id)}


@router.post("/knowledge", status_code=201)
async def post_base(body: BaseIn, request: Request):
    operations.check(request.state.user.id)
    return create_base(request.state.user.id, body.name)


@router.delete("/knowledge/{kb_id}", status_code=204)
async def delete_base(kb_id: str, request: Request):
    """Своя база — в корзину (с документами: они часть её строки)."""
    core.knowledge_trash(request.state.user.id, kb_id, None)
    return Response(status_code=204)


@router.post("/knowledge/{kb_id}/documents", status_code=201)
async def post_document(kb_id: str, request: Request):
    return await add_document(request.state.user.id, kb_id, request)


@router.delete("/knowledge/{kb_id}/documents/{doc_id}", status_code=204)
async def delete_document(kb_id: str, doc_id: str, request: Request):
    core.knowledge_trash(request.state.user.id, kb_id, doc_id)
    return Response(status_code=204)


@router.put("/chats/{chat_id}/knowledge")
async def put_chat_kbs(chat_id: str, body: ChatKbsIn, request: Request):
    """Базы диалога — полной заменой; база, которой учётка не видит, — 404."""
    return core.knowledge_assign_bases(request.state.user.id, chat_id, body.kb_ids)
