"""Чтение диалога, проверка получателей и сохранение ответов."""
import capabilities
import card
import cleaner_route
import clock
import connections
import mcp_client
import mcp_sections
import mcp_sources
import model_options
import profiles
import sections
import state
from studio_native import core, execute
import web
from chat_core import _alive, _chat_row, _role
from chat_limits import INTERRUPTED, SCAN_FAILED, STREAMS, log
from fastapi import HTTPException


# protected — сработал защищённый источник MCP: «Интернет» не включить, «Поделиться» и экспорт — 409
_chat_out = core.chat_dialog_card


# Нужно ли согласие и чей отпечаток сохранить, если отправка последней расшифровки подтверждена.
_transcript_consent = core.chat_transcript_consent
_mcp_chat_endpoint = core.chat_model_endpoint


# compose() forwards user uploads. Assistant documents are download links to generated results.
_check_mcp_history = core.chat_check_history


# В истории диалога есть вложение из расшифровки новее подтверждения «расшифровка и Exa»
# (`chats.web_consent`; NULL — не было): запросы модели к Exa составлены из всей истории. Согласие модели
# хранится отдельно (`_transcript_consent`). Новая расшифровка требует нового подтверждения для Exa.
_needs_web_consent = core.chat_needs_web_consent
_web_consent = core.chat_web_consent


# Подключение диалога, видимое учётке; None — не выбрано, удалено или общее закрыто группами доступа
# (access.py). Закрытое выглядит как удалённое, но строка диалога его хранит: доступ вернули — диалог снова на нём.
_chat_connection = core.chat_visible_connection


async def _chat_view(user_id: int, row) -> dict:
    """Диалог для страницы (GET, POST, PATCH одного): ещё `local` — модель диалога локальная
    (sections.is_local), `transcript_consent_free` — получатель с освобождением от подтверждения для нового
    вложения, `external` — в истории есть расшифровка и нужно согласие для следующего хода; `web` — кнопка
    «Интернет» и `web_tools` — виды инструментов, которые она даст на этом подключении (web.tools_for; пусто
    у прямого подключения — там `web` хранится, но не действует, — и без ключа Exa); `proxied` — подключение
    диалога через сервер (страница: нет — кнопки нет, есть без ключа — кнопка выключена с подсказкой);
    `external_web` — следующий ход даст модели Exa при расшифровке в истории без подтверждения (сервер ответил
    бы 409 `external_web`); `thinking` — кнопка «Рассуждение» и `thinking_ok` — действует ли она у модели диалога
    (та же `local`: параметр уходит только ролям `local-*` srvllm через сервер); `dropped` — адрес подключения
    убран из списка (`connections.dropped`: ход ответит 409 `server`); `role` — роль диалога `{id, name}` или None;
    `closed_connection_id` — id подключения, закрытого группами доступа (`connection_id` тогда null, как у удалённого;
    список `GET /api/chats` отдаёт тот же id): «перевести остальные» берёт диалоги этого подключения, а не удалённых."""
    return await execute(core.chat_model_view(user_id, row))


_thinking_mode = core.chat_thinking_mode
reasoning_options = core.chat_reasoning_options


# Подключение и модель диалога из раздела «Чат» (sections.resolve): чужое — 404 gone, не
# отмеченная модель — 422, нет умолчания — 409 no_model.
_chat_pair = core.chat_model_pair


# Допуски подключения до вызова модели — общие для хода и «Сжать сейчас» (история уходит модели в обоих):
# адрес убран из списка — 409 `server`; облачная роль srvllm при принудительном Cleaner — 409 `cleaner_forced`
# (`cleaner_route.refuse_forced`); общее подключение — модель отмечена для учётки (`_chat_pair`, иначе 422).
_admit = core.chat_admit


# Расшифровку можно передать внутреннему API модели или через Cleaner без отдельного подтверждения.
_consent_free = core.chat_consent_free


# История диалога уходит через шлюз Cleaner (`conn.routed`: ход и «Сжать сейчас»): вложения его сообщений
# отмечаются `attachments.cleaner_used` — прежний код при откате не отдаст их внешнему источнику (шаг 79).
_mark_routed = core.chat_mark_routed


# 409 `external`: история с расшифровкой уйдёт внешней модели без подтверждения.
_external = core.chat_external_error


# Сообщение для страницы; `tools` — шаги «Интернета» без текста для модели (web.public), `reasoning` и
# `reasoning_sec` — рассуждение ответа (у идущего — прочитанное; не было или скрыто — null), `ocr` — ход
# распознавания, которого ждёт идущий ответ (`{page, pages}`; не ждёт — null), `wait` — секунды ожидания карты
# идущим ответом (не ждёт — null), `error` — слова ответа-ошибки (`messages.error`; у строк до шага 35 — только
# «скан не распознан: …» из content). Слова, записанные и в content (скан, хранилище: прежний код читает их
# оттуда), — не текст ответа: тогда content — пустой, модели ответ не уходил. `todo` — план ответа `[{text,
# status}]` (`messages.todo`; не было — null). `pending` — открытые паузы диалога
# (`chat_pending.open_views`): у сообщения с паузой — ключ `pending`, карточка подтверждения или вопроса.
_message_out = core.chat_message_card


# Вложение сообщения; из расшифровки — ещё `source` (есть ли ещё своя расшифровка: ссылка «к записи»);
# документ, чей скан ещё распознаётся, — `ocr {id}` (знаков у него пока нет; страница опрашивает документ).
# Текст есть — скан кончился: запроса нет. `rescan: true` — скан вложения кончился с нераспознанными
# страницами («Распознать заново», `POST /api/attachments/{id}/ocr`); `excerpts: true` — последний ход отдал
# документ модели выдержками (`knowledge.big_attachments`, «модель видит выдержки»); оба считаются только в GET
# диалога.
_attachment_out = core.chat_attachment_card
_sane = core.sane_text
_sane_strings = core.sane_strings


# Итог идущего ответа (`error` — причина отказа словами; `usage`, `gen_ms`, `total_ms` — токены и время ответа,
# `StreamTask.metrics`); False — он уже сохранён (или удалён).
_finish = core.chat_finalize_answer


async def _finish_answer(uid, message_id, chat_id, content, status, *thought, guard=None, **fields):
    return await execute(core.chat_complete_answer((uid, chat_id, message_id), (status, content), thought, guard, fields))


# После перезапуска потоков сервера нет: их ответы — ошибка с пометкой (ответы браузера идут дальше).
recover = core.chat_recover_answers
_turn_receipt = core.chat_receipt
