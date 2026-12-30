"""Голосовой ввод (спека 2026-10-20-studio-sections-voice-design, 6.5): POST /api/dictation —
запись из браузера (iPhone — m4a, Chrome — webm) → текст модели раздела «Голосовой ввод» (по
умолчанию GigaAM шлюза). Текст вставляет в поле сама страница (mic.js), без отправки.

Звук — только в памяти запроса: ни на диск, ни в историю, ни в журнал; в журнал — событие с id
пользователя и код итога. WhisperX шлюза делит карту с картинками и gemma-abl (аренда 600 с):
перед ним и перед каждым повтором — их release (speech.free_card), на 503 — повтор раз в RETRY_SEC,
пока не кончился бюджет, затем 504 «карта занята». GigaAM и внешний сервис занятую модель не ждут — 503 сразу: ввод
— секунды, человек нажмёт ещё раз. Ответ синхронный, поэтому распознавание целиком ограничено
BUDGET_SEC (а не таймаутами вызовов шлюза: у WhisperX там 2460 с) — дольше: 504 словами
«повторите»; таймаут маршрута Apache больше бюджета (сверяет tests/test_deploy.py), иначе он
оборвал бы запрос раньше и текст пропал. Язык — поле формы `language` (`speech.LANGUAGES`, пусто — «Авто»):
выбор устройства в настройках «Ввод и интернет»."""
import asyncio
import logging

from fastapi import APIRouter, HTTPException, Request

import cleaner_route
import sections
from studio_native import core, execute

MAX_AUDIO = 8 * 1024 * 1024                      # две минуты записи браузера — с большим запасом
FORM_SLACK = 64 * 1024
BUDGET_SEC = 120                                 # запись до 2 минут (mic.js MAX_SEC): холодная модель и распознавание
RETRY_SEC = 5                                    # WhisperX: карта занята — повтор

log = logging.getLogger("studio")
router = APIRouter(prefix="/api/dictation")


class CardBusy(Exception):
    """WhisperX не получил карту за бюджет."""


async def _recognize(conn, model: str, data: bytes, mime: str, name: str, language: "str | None") -> str:
    return await execute(core.dictation_recognize(conn, model, (data, mime, name), language))


@router.post("")
async def dictate(request: Request):
    form = await execute(core.speech_receive_form(request, MAX_AUDIO, FORM_SLACK))
    return await execute(core.dictation_submit(request.state.user.id, form))


async def recognize(uid: int, data: bytes, mime: str, name: str, language: "str | None" = None, *,
                    dialog: "int | None" = None, chat_id: "str | None" = None) -> str:
    """Распознать запись моделью голосового ввода, с теми же сроком и отказами для образца голоса. `dialog` —
    подключение диалога, в чьё поле идёт текст: через Cleaner — внешняя модель отказывает до отправки звука."""
    return await execute(core.dictation_run(uid, (data, mime, name), language, dialog, chat_id))
