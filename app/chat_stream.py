"""Выполнение хода и события SSE."""
import chat_context
import chat_limits
from studio_native import core, execute, stream
from fastapi.responses import StreamingResponse
from image_upload import normalize_image
import clock
import images
import mcp_client
import mcp_sources
import protected_policy
import web


class StreamTask(core.ChatTask):
    """Запрос к модели ответа `message_id`; очередь — события для потока SSE: ("ping", None),
    ("delta", текст), ("think", текст или None), ("tool", {kind, label}), ("source", метаданные источника),
    ("ocr", {page, pages}) — ход скана, которого
    ждёт ответ (`scans`), ("wait", {seconds} или None) — ожидание карты после 503 шлюза студии (None — шлюз
    принял запрос), ("done", статус) или ("error", слова). Поток SSE закрылся
    (клиент ушёл) — `listening` гаснет, и события больше не копятся: ответ только дочитывается и сохраняется.

    `tools` — виды инструментов «Интернета» (web.tools_for; пусто — запрос без tools, как прежде): модель
    зовёт их кругами (не больше tool_rounds, в круге — не больше CALLS_PER_ROUND), шаги — в `steps` и сразу в
    `messages.tools`. Перед каждым вызовом и кругом — срок ответа и `chats.web` заново: выключили — вызова нет,
    и дальше запросы без tools. `known` — адреса, которые read_page может читать, и ролики (по id) для
    youtube_subtitles (`_known_links` и найденное поиском этого ответа).

    Рассуждение модели (`delta.reasoning_content`, иначе `delta.reasoning`) — `_think`: видно (`thinking` не
    False) — текстом в `reasoning` и событием `think`, секунды — `reasoning_sec`; кнопка выключена — только
    «думает». Модели оно назад не уходит: ни в круге инструментов, ни в следующем ходе (compose)."""


# Сессия студии жива, учётка включена и «Чат» не заперт — как их видит `auth.guard` (без продления).
_session_open = core.chat_session_open


def _events(st: StreamTask, user_message_id: str, digest: "str | None" = None):
    """События SSE хода из очереди ответа; глушит очередь, когда поток закрылся, — `_EventStream`. Свою сессию
    (`digest`) поток сверяет на каждом пинге и на событиях не чаще CHECK_SEC: вышли, учётку отключили, сессия
    истекла или «Чат» заперт — `closed`, и поток кончается (ответ дочитывается и сохраняется, как при уходе
    клиента; страница перечитает диалог через обычные проверки входа и блокировки)."""
    return stream(core.chat_events(st, user_message_id, digest))


class _EventStream(StreamingResponse):
    """Поток SSE хода. Закрылся (клиент ушёл, ответ кончился) — очередь ответа больше не пополняется,
    и глушит её сам ответ, а не finally генератора: отмена может застать ответ в `send` (генератор так и
    стоял бы на yield до сборщика мусора) или ещё до первого куска (тела генератора не было вовсе)."""

    def __init__(self, st: StreamTask, user_message_id: str, digest: "str | None" = None):
        super().__init__(_events(st, user_message_id, digest), media_type="text/event-stream",
                         headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})
        self.st = st

    async def __call__(self, scope, receive, send) -> None:
        await execute(core.chat_event_response(self, super().__call__, (scope, receive, send)))


def _ended(user_message_id: str, answer_id: str, status: str):
    """Поток SSE хода, чей ответ кончился до запроса к модели (остановлен, пока ход читал фото)."""
    return stream(core.chat_ended_events(user_message_id, answer_id, status))
