"""Пауза и продолжение хода чата через сервер (спека 2026-11-21-studio-source-capabilities-design, п. 5 и 17).

1. Пауза (`pause`): вызов инструмента MCP «с подтверждением» (`mcp_sources.confirm_needed`) или встроенный вопрос
   `ask_user` (`chat_tools`). Состояние цикла — шифром `STUDIO_DATA_KEY` в `chat_pending.payload`: сообщения модели,
   вызов, круги, шаги, оставшиеся вызовы круга и вид карточки. Страница получает событие SSE `pending`, ход кончается
   статусом `done` — текст до паузы сохранён; у сообщения в выдаче — `pending` (`open_views`).
2. Ответ (`POST /api/chats/{chat_id}/pending/{pending_id}`): одна смена `resolved` (`WHERE resolved IS NULL`) — второй
   ответ, ответ позже PENDING_TTL_SEC и ответ невыбранному варианту (`messages.unchosen`, пауза ждёт его выбора)
   получают 409 `pending_gone`; подключение диалога заново — сменилось — 409
   `connection_changed`. То же сообщение снова `streaming`, `chat_stream.StreamTask` с `resume` продолжает цикл, ответ — поток
   SSE, как у хода. Доступ, политика и «Интернет» перепроверяют каталог хода и `mcp_client.Tools.call`. Квитанция
   `request_id` — в `chat_turn_requests` той же транзакцией, что смена `resolved`: повтор того же ответа (ответ потерян
   в сети) — ответ повтора хода `{replayed: true, ...}`, страница перечитывает диалог и подхватывает идущее сообщение;
   другой ответ с тем же id — 409 `request_conflict`.
3. Новый ход диалога снимает открытую паузу (`supersede`, исход `superseded`), срок — `_expire`. Шаг вызова паузы
   пишется сразу (`waiting_step`): снятая без ответа пауза оставляет вопрос странице и модели следующих ходов.
4. В журнал — только id и вид паузы: ни вопроса, ни аргументов, ни ответа.
5. Пауза шлёт push вида `ask` без содержимого (`notify`), `remind` повторяет его, пока пауза открыта (спека
   2026-11-25-studio-skills-status-local-models, п. 20): интервал и тихие часы — «О чём уведомлять» устройства."""
import asyncio
import logging
import uuid
from typing import Literal

from cryptography.fernet import InvalidToken
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

import auth
import chat_context
import chat_core
import chat_limits
import chat_records
import chat_stream
import cleaner_route
import clock
import connections
import mcp_client
import mcp_sections
import mcp_sources
import operations
import profiles
import push
import security
import sections
import state
import upstream
import web
from studio_native import core

log = logging.getLogger("studio")
router = APIRouter(prefix="/api")

PENDING_TTL_SEC = 86400
ARGS_MAX = 8                       # строк аргументов в карточке подтверждения
ARG_CHARS = 200                    # знаков ключа и значения
ANSWER_MAX = 4000
NO_ANSWER = "пользователь не ответил"
REFUSED = "Пользователь отказался запускать этот инструмент."
MEMORY_REFUSED = "Пользователь не подтвердил запись в память."
GONE = "инструмент больше недоступен в этом диалоге — не вызван"
# шаг паузы, снятой новым сообщением или сроком (`_unanswer`): вопрос и инструмент остаются модели следующих ходов
UNANSWERED = "пользователь не ответил на карточке — ответ, если есть, в следующем сообщении"
NOT_RUN = "Вызов {0} с аргументами {1} не запущен: " + UNANSWERED + "."
VIEW = ("server", "tool", "arguments", "question", "options", "allow_text")
ACTIONS = {"confirm": ("run", "refuse"), "ask": ("answer", "refuse")}
# решённая пауза (любой исход) payload и вид карточки не хранит: в нём сообщения модели, документы и вопрос
RESOLVE = "resolved = ?, payload = '', view = ''"
REMIND_TIMES = 3                   # повторов push на паузу каждому устройству (как bridge.REMIND_TIMES)
REMIND_TICK_SEC = 60
#: повторы напоминаний: id паузы → сессия → (повторов, когда последний)
SENT: dict[str, dict[str, tuple[int, float]]] = {}
#: начало проходов напоминаний этого процесса (`start_reminders`): счёт SENT в памяти, и пауза, созданная до
#: перезапуска службы, отсчитывает интервал от него, а не от своего создания — без залпа повторов после выкладки
STARTED = 0.0


class PendingIn(BaseModel):
    request_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{16,64}$")     # квитанция ответа, как у хода (`_receipt`)
    action: Literal["run", "refuse", "answer"]
    answer: str | None = Field(None, max_length=ANSWER_MAX)


def _fingerprint(pending_id: str, body: PendingIn) -> str:
    return core.pending_signature(pending_id, body)


def _receipt(chat_id: str, pending_id: str, body: PendingIn) -> "dict | None":
    """Повтор ответа после обрыва связи: квитанция в `chat_turn_requests` (та же, что у хода) — тот же ответ получает
    ответ повтора хода (`{replayed, user_message_id, assistant_message_id}`), другой ответ с тем же id — 409
    `request_conflict`."""
    receipt = core.dialog_receipt(state.DB, chat_id, body.request_id, body, lambda value: _fingerprint(pending_id, value))
    if receipt is None:
        return None
    if receipt == "request_conflict":
        raise HTTPException(409, {"code": "request_conflict", "message": "Эта отправка уже содержит другой ответ"})
    if receipt == "request_gone":
        raise HTTPException(409, {"code": "request_gone", "message": "Ответ этой отправки уже заменён или удалён"})
    return {"replayed": True, **receipt}


def arguments_view(arguments: str) -> list:
    """Аргументы вызова для карточки: [[ключ, значение]] не больше ARGS_MAX, по ARG_CHARS знаков."""
    return core.pending_arguments(web.args_of(arguments) or {}, ARGS_MAX, ARG_CHARS)


def _target(task, name: str) -> "list | None":
    """Инструмент MCP хода по имени вызова: [id сервера, инструмент, имя сервера] — продолжение найдёт его по ним,
    а не по номеру в имени (каталог продолжения может пронумеровать иначе)."""
    return core.pending_tool_key(task.mcp, name)


async def pause(task, kind: str, call, view: dict) -> str:
    """Пауза хода `task` (`chat_stream.StreamTask`) на вызове `call`: строка `chat_pending`, событие `pending {id, kind,
    ...view}`; `task.paused` — её id, ход кончается статусом `done` (`chat_stream.StreamTask._calls`)."""
    pid = uuid.uuid4().hex
    # Картинки в паузе храним ссылками на media. Продолжение прочитает файлы заново.
    payload = core.paused_turn(task, call, view, chat_core.photo_refs(task.messages, task.photos), _target)
    core.pending_save(state.DB, pid, task, kind, payload, view, (security.encrypt, clock.NOW, waiting_step))
    notify(task.user_id, task.chat_id)               # push вида `ask` без содержимого
    log.info("чат %s: ответ %s — пауза %s (%s)", task.chat_id[:8], task.message_id[:8], pid[:8], kind)
    return pid


def waiting_step(kind: str, view: dict) -> dict:
    """Шаг вызова, на котором ход встал на паузу (`waiting`): вопрос или инструмент видны странице сразу. Текст — уже
    для снятой паузы (вопрос с UNANSWERED, вызов с аргументами — NOT_RUN): пока пауза открыта, модели он не уходит
    (продолжение берёт сообщения из payload и пишет вместо шага итог), снятую — отдаёт следующий ход (`_unanswer`)."""
    if kind == "ask":
        return core.question_step(view, None, UNANSWERED, True)
    return core.pending_step(view, True, MEMORY_REFUSED, NOT_RUN)


def _unanswer(message_id: str) -> None:
    """Пауза снята без ответа (новое сообщение, срок): шаг `waiting` ответа больше не ждёт, вызов MCP — `refused`
    (не запускался); следующий ход отдаёт его текст модели (chat_core.compose) — вопрос не теряется."""
    core.pending_unanswer(state.DB, message_id)


def _payload(row, column: str = "payload") -> "dict | None":
    try:
        return core.json_decode(security.decrypt(row[column].encode("ascii")))
    except (InvalidToken, ValueError):
        return None


def _expire(row) -> None:
    """Пауза старше PENDING_TTL_SEC: исход `expired`, payload стёрт, шаг — без ответа (`_unanswer`)."""
    if state.DB.execute(f"UPDATE chat_pending SET {RESOLVE}, outcome = 'expired' WHERE id = ? AND resolved IS NULL",
                        (clock.NOW(), row["id"])).rowcount == 1:
        _unanswer(row["message_id"])


def open_views(chat_id: str) -> dict:
    """Открытые паузы диалога для выдачи сообщений: id сообщения → `{id, kind, server, tool, arguments, question,
    options, allow_text}` — из столбца `view`, payload не расшифровывается. Старше PENDING_TTL_SEC — снимается
    (`_expire`); не расшифровалась — нет."""
    rows = state.DB.execute("SELECT id, message_id, kind, view, created FROM chat_pending"
                            " WHERE chat_id = ? AND resolved IS NULL", (chat_id,)).fetchall()
    return core.pending_cards(rows, clock.NOW, PENDING_TTL_SEC, _expire, _payload, VIEW)


def supersede(chat_id: str) -> None:
    """Новый ход диалога: открытая пауза больше не ждёт ответа, её шаг — без ответа (синхронно — в транзакции хода)."""
    core.pending_supersede(state.DB, chat_id, RESOLVE, clock.NOW)


def _gone() -> HTTPException:
    return HTTPException(409, {"code": "pending_gone", "message": "на этот вопрос уже ответили или он больше не ждёт"})


def _changed() -> HTTPException:
    return HTTPException(409, {"code": "connection_changed",
                               "message": "подключение или модель диалога изменились — отправьте сообщение заново"})


@router.post("/chats/{chat_id}/pending/{pending_id}")
async def answer_pending(chat_id: str, pending_id: str, body: PendingIn, request: Request):
    uid = request.state.user.id
    row = chat_core._chat_row(uid, chat_id)
    if (receipt := _receipt(chat_id, pending_id, body)) is not None:
        return receipt
    pending = state.DB.execute("SELECT * FROM chat_pending WHERE id = ? AND chat_id = ?", (pending_id, chat_id)).fetchone()
    status = core.pending_status(pending, body.action, ACTIONS, clock.NOW, PENDING_TTL_SEC)
    if status == "invalid":
        raise HTTPException(422, {"code": "invalid", "message": "такой ответ этой карточке не подходит"})
    if status != "open":
        if status == "expired":
            _expire(pending)
        raise _gone()
    payload = _payload(pending)
    if payload is None:
        raise _gone()
    answer = None
    if body.action == "answer":
        answer = core.pending_answer(payload["view"], body.answer)
        if answer is None:
            raise HTTPException(422, {"code": "invalid", "message": "выберите один из вариантов"})
    chat_core._busy(chat_id)
    conn = chat_records._chat_connection(uid, row["connection_id"])
    model = row["model"]
    sid = row["mcp_model_sid"]
    if not core.dialog_pending_model(payload, model, sid, conn):
        raise _changed()
    if sid is not None:
        item, model_tool = await mcp_sections.check_chat_model(uid, sid, model)
        target = chat_records._mcp_chat_endpoint(item)[2:]
        if target != tuple(payload.get("mcp_model_target") or ()) or not mcp_sections.chat_controls(model_tool)["mcp_ok"]:
            raise _changed()
        limit = await mcp_sections.chat_model_window(uid, sid, model)
    else:
        cleaner_route.refuse_forced(conn, "chat", model)
        if conn.shared:
            chat_records._chat_pair(uid, conn.id, model)
        limit = await chat_context.model_window(conn, model, sending=True)
        model_tool = target = None
    auth.recheck(request)
    operations.check(uid)
    if clock.NOW() - pending["created"] > PENDING_TTL_SEC:
        _expire(pending)
        raise _gone()
    if (receipt := _receipt(chat_id, pending_id, body)) is not None:   # тот же ответ, пока ждали список моделей
        return receipt
    # без await до COMMIT: второй ответ и новый ход не вклинятся
    with state.transaction(nested=False):
        fresh = chat_core._chat_row(uid, chat_id)
        if core.dialog_model_changed(fresh, row, False):
            raise _changed()
        if conn is not None:
            if conn.shared:
                chat_records._chat_pair(uid, conn.id, model)
            try:
                connections.token(conn)
            except upstream.ConnectionChanged:
                raise _changed() from None
            except upstream.UpstreamRefused:
                pass                                 # ключ не расшифровался — скажет запрос к модели
        reopened = core.pending_reopen(state.DB, uid, chat_id, pending, body, RESOLVE,
                                       (clock.NOW, chat_core._busy, chat_limits.USER_STREAMS))
        if reopened is None:
            raise _gone()
        if reopened == "streams":
            raise HTTPException(429, {"code": "streams", "message": (
                f"Сразу идёт не больше {chat_limits.USER_STREAMS} ответов в разных диалогах — дождитесь одного из них"
                " или остановите")})
        mid, message, user_mid = reopened
        kinds = (web.tools_for(conn, mcp_model=sid is not None)
                 if fresh["web"] and not fresh["protected_used"] else [])
        mcp_ids = mcp_sources.dialog_servers(uid, fresh, conn)
    log.info("чат %s: ответ %s — продолжение после паузы %s (%s)", chat_id[:8], mid[:8], pending_id[:8], body.action)
    thinking, reasoning = chat_records.reasoning_options(conn, model, fresh, model_tool)
    profile = profiles.request_params(conn, model) if conn is not None else {}
    sampling, params = core.turn_parameters(profile, fresh["sampling"], reasoning, False)
    # Токены и время продолжения прибавляются к исходному ходу без ожидания человека.
    resumed = core.pending_resume_fields(message, payload, pending["kind"], body.action, answer)
    resumed["answer"] = core.TurnText(resumed.pop("content"))
    resumed["reasoning"] = core.TurnText(resumed["reasoning"])
    st = chat_stream.StreamTask(user_id=uid, chat_id=chat_id, message_id=mid, conn=conn, model=model,
                         tools=kinds,
                         mcp_model_sid=sid, mcp_model_target=target, mcp_model_tool=model_tool, limit=limit,
                         ratio=chat_core.ratio(conn, model) if conn is not None else chat_limits.DEFAULT_RATIO,
                         known=chat_context._known_links(chat_id) if kinds else {},
                         mcp_ids=mcp_ids,
                         mcp_explicit=mcp_client.present(uid, fresh["mcp_ids"]), sampling=sampling,
                         params=params, thinking=thinking, user_message_id=user_mid, **resumed)
    chat_limits.STREAMS[mid] = st
    st.task = asyncio.create_task(st.run())
    return chat_stream._EventStream(st, st.user_message_id or "", getattr(request.state, "digest", None))


def resume_step(kind: str, action: str, answer: "str | None", view: dict) -> dict:
    """Шаг вызова, на котором стояла пауза, когда его не запускают: отказ подтверждению или ответ на вопрос."""
    if kind == "ask":
        return answer_step(view, action, answer)
    return core.pending_step(view, False, MEMORY_REFUSED, REFUSED)


# ---- push и напоминание о ждущей карточке (спека 2026-11-25, п. 20) ----------------------------------------

def notify(user_id: int, chat_id: str) -> None:
    """Ход встал на паузу: push вида `ask` без содержимого (ни вопроса, ни инструмента) в диалог — сессиям, чья
    страница не на экране, и устройствам, где вид не снят и не идут тихие часы. Диалог в корзине — молча."""
    if state.DB.execute("SELECT 1 FROM chats WHERE id = ? AND deleted IS NULL", (chat_id,)).fetchone() is None:
        return
    push.notify_later(user_id, push.DECISION_NOTICE, f"chat/{chat_id}", f"chat-ask-{chat_id}", title=push.STUDIO,
                      quiet=True, kind="ask")


def remind() -> None:
    """Проход напоминаний: пауза открыта и моложе PENDING_TTL_SEC, диалог не в корзине, учётка включена — каждому её
    устройству, где напоминание включено (`push.reminders`), вид `ask` не заглушён (`push.muted`) и страница не на
    экране (`push.on_screen`), повтор push с той же меткой через интервал устройства от паузы, прошлого повтора или
    последнего взгляда на диалог (`chats.seen`); не больше REMIND_TIMES на устройство. Тихие часы откладывают
    повтор, а не съедают его. Устройство, чья страница на экране, — как взгляд: его отсчёт начинается заново.
    Пауза невыбранного варианта ответа (`messages.unchosen`: карточки не видно) не напоминает. Счёт — в памяти
    (SENT): перезапуск службы начинает его заново, отсчёт — не раньше STARTED."""
    now = clock.NOW()
    expired, active = core.pending_queries(now, PENDING_TTL_SEC)
    with sections.transaction():
        for stale in state.DB.execute(*expired).fetchall():
            _expire(stale)
    rows = state.DB.execute(*active).fetchall()
    core.pending_reminders(SENT, rows, (now, STARTED, REMIND_TIMES), push)


async def _reminders() -> None:
    while True:
        await clock.SLEEP(REMIND_TICK_SEC)
        try:
            remind()
        except Exception as e:           # noqa: BLE001 — напоминания не должны вставать
            log.warning("напоминания чата: сбой (%s)", type(e).__name__)


def start_reminders() -> asyncio.Task:
    global STARTED
    STARTED = clock.NOW()
    return asyncio.create_task(_reminders())


def answer_step(view: dict, action: str, answer: "str | None") -> dict:
    """Шаг ответа на вопрос: модели — JSON `{"question", "answer": текст}`, отказ — `{"question", "answer": null,
    "note": NO_ANSWER}`: вопрос — в результате, следующие ходы видят его в истории (chat_core.compose)."""
    if action == "answer":
        return core.question_step(view, answer, None, False)
    return core.question_step(view, None, NO_ANSWER, False)
