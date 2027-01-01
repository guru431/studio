"""Web Push раздела «Код» и готовых фоновых заданий.

- Ключ VAPID (P-256) заводит служба при первом обращении и хранит в `settings` (`vapid`) шифром
  `STUDIO_DATA_KEY`, как токены подключений. Ключ данных сменили — прежний не расшифровать: новый ключ VAPID,
  подписки стираются (их браузеры подписывались на прежний открытый ключ), push включают заново.
- Подписка — устройства, на сессию студии (`push_subs.digest`, каскад от `sessions`): выход или конец сессии
  уносит её. Адрес присылает браузер, а запрос на него шлёт сервер — поэтому только https-адреса служб push из
  `HOSTS` (исключение из списка разрешённых адресов, docs/architecture/access.md «Исходящие запросы»). Иной адрес — 422.
- Полезная нагрузка — RFC 8291 (aes128gcm, RFC 8188) одной записью, подпись — VAPID (RFC 8292, ES256); всё на
  `cryptography`. Текст — только повод (у «Кода» ещё имя компьютера и проекта), подробности — в студии.
- Язык текста — язык подписки (`push_subs.lang`, язык интерфейса страницы): повод и заголовок — {язык: текст},
  имена компьютера и проекта — как есть.
- Журнал — без адреса подписки и текста: «push: ответ <код>», «push: сбой сети», «пользователь N: …».
"""
import asyncio
import logging
import os
from datetime import datetime
from typing import Literal
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from cryptography.fernet import InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field, model_validator

import clock
import ntfy
import security
import state
from studio_native import core, execute

log = logging.getLogger("studio")
router = APIRouter(prefix="/api")

#: службы push: точное имя или окончание (с точкой)
HOSTS = ("fcm.googleapis.com", ".push.apple.com", "updates.push.services.mozilla.com", ".notify.windows.com")
TTL_SEC = 3600
JWT_SEC = 12 * 3600
ENDPOINT_MAX = 1024
RECORD_SIZE = 4096
TITLE = "Агенты"                      # имя раздела (sections-meta.js); заголовок push и ntfy «Агентов»
#: заголовок «Агентов» на языках подписки (английский — перевод имени раздела в en.js)
TITLES = {"ru": TITLE, "en": "Agents"}
STUDIO = ntfy.STUDIO                   # заголовок заданий разделов и служебных уведомлений
#: раздел, «готово» и «не получилось» на языках подписки (те же слова, что у jobs.js и en.js)
JOB_NOTICES = {
    "images": ("photo", {"ru": "картинка готова", "en": "image ready"},
               {"ru": "картинка не получилась", "en": "image failed"}),
    "videos": ("video", {"ru": "ролик готов", "en": "video ready"}, {"ru": "ролик не получился", "en": "video failed"}),
    "transcripts": ("transcribe", {"ru": "расшифровка готова", "en": "transcript ready"},
                    {"ru": "расшифровка не получилась", "en": "transcription failed"}),
    "scans": ("ocr", {"ru": "распознавание готово", "en": "recognition ready"},
              {"ru": "распознавание не получилось", "en": "recognition failed"}),
    "translations": ("translate", {"ru": "перевод готов", "en": "translation ready"},
                     {"ru": "перевод не получился", "en": "translation failed"}),
    "speeches": ("speech", {"ru": "озвучка готова", "en": "narration ready"},
                 {"ru": "озвучка не получилась", "en": "narration failed"}),
}

#: ответ чата через сервер (chat.StreamTask): «готово» и «не получилось» на языках подписки (те же слова — jobs.js)
CHAT_NOTICES = ({"ru": "ответ готов", "en": "answer ready"}, {"ru": "ответ не получился", "en": "answer failed"})
#: ответ Open WebUI на сообщение из Студии ждёт решения (вопрос модели, подтверждение инструмента) — без вопроса модели
DECISION_NOTICE = {"ru": "нужно ваше решение", "en": "your decision is needed"}
#: заголовок push раздела «Open WebUI» (имя продукта, на всех языках одно)
OWUI_TITLE = "Open WebUI"

#: виды уведомлений — галочки «О чём уведомлять» устройства (`notify_prefs.off`): `ask` — карточки «Агентов»
#: (подтверждение, вопрос), очередь ждёт, решение Open WebUI, ждущая карточка хода «Чата» (`chat_pending.notify`) и
#: напоминания о карточке «Агентов» и «Чата»; `done` — конец хода «Агентов»,
#: ответ чата и Open WebUI; `jobs` — задания разделов; `service` — копия базы, отключённая ссылка «Поделиться»,
#: неверный код приложения-аутентификатора после верного пароля (`totp._fail_notice`)
KINDS = ("ask", "done", "jobs", "service")
#: напоминание о ждущей карточке «Агентов» (`bridge.remind`) и «Чата» (`chat_pending.remind`), минуты; 0 — не напоминать
REMINDS = (0, 10, 30, 60)
REMIND_DEFAULT = 30
TIME = r"^([01]\d|2[0-3]):[0-5]\d$"

#: сессии, чья страница студии сейчас на экране: digest → время, когда опрос `/api/jobs?visible=1` это сказал
#: (`screen`). Готовность заданий (`quiet`) им не шлётся ни push, ни ntfy — она видна в самой студии, как у «Агентов»
#: `bridge.watching`. Видимая страница с идущим заданием опрашивает раз в 5 с (jobs.js JOBS_POLL_MS), скрываясь —
#: шлёт `visible=0`; отметка без подтверждения старше SCREEN_SEC не действует (заснувший телефон)
ON_SCREEN: dict[str, float] = {}
SCREEN_SEC = 15

#: ключ VAPID процесса (тесты очищают)
KEY: ec.EllipticCurvePrivateKey | None = None
#: фоновые отправки (`notify_later`): ссылка держит задачу до конца, `stop` их отменяет
TASKS: set[asyncio.Task] = set()


b64u = core.url64
unb64u = core.unurl64

#: Адрес подписки — https служб `HOSTS`, без порта и пользователя, не длиннее `ENDPOINT_MAX`.
allowed = core.webpush_target
_point = core.webpush_point

#: Тело push: RFC 8291 + RFC 8188 (aes128gcm) одной записью.
encrypt = core.webpush_encrypt


# ---- ключ VAPID ----------------------------------------------------------------

_new_key = core.webpush_new_key

#: Ключ VAPID: из `settings` (шифром), нет — новый; не расшифровать — новый и подписки стираются.
vapid_key = core.webpush_vapid_key
public_key = core.webpush_public_key

#: `Authorization` запроса к службе push: JWT ES256 (RFC 8292) и открытый ключ.
vapid_header = core.webpush_header


# ---- отправка ------------------------------------------------------------------

#: Страница сессии на экране (`visible`) или ушла с него; заодно — прочь отметки старше SCREEN_SEC.
screen = core.notification_screen

#: Сессии, чья страница сейчас на экране.
on_screen = core.notification_visible


async def notify(user_id: int, body: str | dict[str, str], href: str, tag: str, *,
                 title: str | dict[str, str] = TITLES, skip: frozenset[str] = frozenset()) -> None:
    """Уведомление живым сессиям активной учётки; 404 и 410 — подписки больше нет. `body` и `title` — строка или
    {язык: текст}: каждой подписке — на её `lang`. `skip` — сессии, которым не слать (на экране)."""
    await execute(core.push_send(user_id, body, href, tag, title, skip))


def _local_minute(now: float, zone: str) -> int:
    moment = datetime.fromtimestamp(now, ZoneInfo(zone))
    return moment.hour * 60 + moment.minute


#: Сессии учётки, которым вид `kind` сейчас не слать: снята его галочка или идут тихие часы устройства.
muted = core.notification_muted

#: Живые сессии учётки → интервал напоминания о ждущей карточке, с (0 — не напоминать; нет строки — умолчание).
reminders = core.notification_reminders


def notify_later(user_id: int, body: str | dict[str, str], href: str, tag: str, *,
                 title: str | dict[str, str] = TITLES, quiet: bool = False, kind: str = "service",
                 skip: frozenset[str] = frozenset()) -> None:
    """`notify` фоном: завершение задания и событие моста не ждут службу push. `quiet` — готовность задания: сессиям,
    чья страница на экране (`on_screen`), не слать. `kind` — вид из `KINDS`: устройствам, где он снят или идут тихие
    часы (`muted`), не слать. `skip` — ещё сессии, которым не слать (напоминание — только тем, кому оно пора)."""
    core.notify_schedule(user_id, body, href, tag, title, (quiet, kind, skip))


#: Из документов «Сканов» — те, где не прочитана ни одна страница (есть `failed`, нет `done`/`layer`, как пусто у
#: `ocr._readable`): push, ntfy и «Готово за час» (`jobs._ocr`) называют такой «готовый» документ неудачей, а не
#: готовностью. Один запрос на любое число документов — «В работе» опрашивается часто.
unread_scans = core.notification_unread


def job_finished(table: str, item_id: str, *, tag: str | None = None, failed: bool = False) -> None:
    """После первого сохранения итога: только готовое/ошибка, только подписки владельца, без содержимого. `tag` —
    метка уведомления (нет — id записи), `failed` — «не получилось» и при готовой записи (чат озвучки, где не
    получилась другая часть)."""
    core.notify_job_finished(table, item_id, tag, failed)


def chat_answered(user_id: int, chat_id: str, message_id: str, ok: bool) -> None:
    """Ответ чата через сервер кончился (готов или ошибка): как задание раздела — без содержимого, в диалог.
    Диалог в корзине — молча."""
    core.notify_chat_finished(user_id, chat_id, message_id, ok)


async def stop() -> None:
    await execute(core.service_cancel(TASKS))


# ---- подписка устройства --------------------------------------------------------

class Keys(BaseModel):
    p256dh: str = Field(max_length=200)
    auth: str = Field(max_length=100)


class Subscription(BaseModel):
    endpoint: str                        # длину и вид сверяет `allowed` — ответ 422 `endpoint`
    keys: Keys
    lang: ntfy.Lang | None = None        # язык интерфейса; служебный работник его не знает — `ntfy.session_lang`


_keys = core.webpush_keys

#: Признак адреса подписки для сверки страницей (push-sync.js): не сам адрес — он и есть доступ к устройству.
endpoint_mark = core.notification_handle


@router.get("/me/push")
async def get_push(request: Request):
    """`endpoint` — признак адреса подписки этой сессии (или null): страница сверяет его с подпиской браузера и после
    отпирания отправляет новую, если служебный работник не смог (pushsubscriptionchange под блокировкой)."""
    return core.webpush_device(request)


@router.post("/me/push", status_code=204)
async def subscribe(body: Subscription, request: Request):
    core.push_change_subscription(request, body)
    return Response(status_code=204)


@router.delete("/me/push", status_code=204)
async def unsubscribe(request: Request):
    core.push_change_subscription(request, None)
    return Response(status_code=204)


# ---- о чём уведомлять устройство -------------------------------------------------

class Prefs(BaseModel):
    """«О чём уведомлять» этой сессии — для push и ntfy сразу: снятые виды, тихие часы «ЧЧ:ММ» (оба или ни одного,
    не равные) по поясу учётки, напоминание о ждущей карточке, мин."""
    off: list[Literal[KINDS]] = Field(max_length=len(KINDS))
    quiet_from: str | None = Field(None, pattern=TIME)
    quiet_to: str | None = Field(None, pattern=TIME)
    remind: Literal[REMINDS]

    @model_validator(mode="after")
    def _window(self):
        core.quiet_hours(self.quiet_from, self.quiet_to)
        return self


prefs = core.notification_settings


@router.get("/me/notify")
async def get_prefs(request: Request):
    return prefs(request.state.user.id, request.state.digest)


@router.put("/me/notify")
async def put_prefs(body: Prefs, request: Request):
    return core.notify_update_preferences(request, body)
