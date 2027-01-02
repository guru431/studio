"""Баланс DeepSeek для панели лимитов «DeepSeek Harness»: ключ уходит только на `api.deepseek.com`."""

import json
import os
import re
import time
import urllib.parse
import urllib.request
from pathlib import Path

from . import deepseek_settings, limits, subscription
from .native import core

URL = f"https://{limits.HOSTS['deepseek']}/user/balance"
OFFICIAL_PROVIDER = "deepseek-official"
KEY_NAME = "DEEPSEEK_API_KEY"
BASE_NAME = "DEEPSEEK_BASE_URL"
BODY_LIMIT = 64 * 1024
TIMEOUT = 12
ITEMS = 20

REASONS = {
    "provider": "Баланс показывается только для официального провайдера DeepSeek",
    "base_url": "Задан свой адрес DeepSeek — баланс не запрашивается",
    "key": "На компьютере нет ключа DeepSeek",
    "failed": "DeepSeek не ответил на запрос баланса",
}
NO_WINDOWS = "У DeepSeek нет окон лимита — расходуется баланс"

KEY = re.compile(r"[\x21-\x7e]{1,512}")


def _refs_key(text: str, name: str = KEY_NAME) -> str | None:
    """Простое значение refs без списков, блоков и других конструкций YAML."""
    return core.deepseek_reference(text, name)


def _small(path: Path) -> str | None:
    try:
        with Path(path).open("rb") as stream:
            raw = stream.read(BODY_LIMIT + 1)
        return raw.decode("utf-8-sig") if len(raw) <= BODY_LIMIT else None
    except (OSError, ValueError):
        return None


def _dotenv(path: Path, name: str) -> str | None:
    """Значение `name` из `$DSH_HOME/.env` (`ИМЯ=значение`, `export`, кавычки)."""
    return core.deepseek_env_value(_small(path) or "", name)


def _sources(home: Path, env, name: str) -> list[str]:
    """Значения переменной там, где их берёт DSH, по порядку: `refs` `.credentials.yaml`, окружение запуска,
    `$DSH_HOME/.env`."""
    text = _small(Path(home) / deepseek_settings.CREDENTIALS)
    values = [_refs_key(text, name) if text is not None else None, env.get(name), _dotenv(Path(home) / ".env", name)]
    return [value.strip() for value in values if isinstance(value, str) and value.strip()]


def key(home: Path, environ=None) -> str | None:
    """Ключ DeepSeek, как его берёт DSH: `refs.DEEPSEEK_API_KEY` `.credentials.yaml`, затем окружение моста,
    затем `$DSH_HOME/.env`."""
    env = os.environ if environ is None else environ
    return next((value for value in _sources(home, env, KEY_NAME) if KEY.fullmatch(value)), None)


def _official(url: str) -> bool:
    """Адрес официального API: схема https и хост `api.deepseek.com` (путь любой: `/anthropic`, `/v1`)."""
    try:
        parts = urllib.parse.urlsplit(url)
        port = parts.port
    except ValueError:
        return False
    return (parts.scheme == "https" and parts.hostname == limits.HOSTS["deepseek"] and port in (None, 443)
            and parts.username is None and parts.password is None)


def _provider(model) -> str | None:
    """Провайдер из значения модели DSH `["<провайдер>","<модель>"]`."""
    try:
        value = json.loads(model) if isinstance(model, str) else None
    except ValueError:
        return None
    return value[0] if isinstance(value, list) and len(value) == 2 and isinstance(value[0], str) else None


def eligible(model, environ=None, *, home=None, default=None, bases=()) -> str | None:
    """`None` — спрашивать можно; иначе причина (`provider`, `base_url`): ключ не уходит чужому сервису.

    Без модели — умолчание каталога (`default`). Адрес — явные `baseURL` строк `llm-deepseek` профиля (`bases`) и
    `DEEPSEEK_BASE_URL` из всех мест, где его берёт DSH: хоть один не официальный — баланс не запрашивается.
    `bases=None` — профиль не разобран (Python-пакет, тайм-аут Node): провайдер не достоверен — `provider`.
    `<cwd>/.env` не смотрится: `DEEPSEEK_BASE_URL` DSH из `.env` проекта не берёт (README `dsh-llm-deepseek`)."""
    env = os.environ if environ is None else environ
    if _provider(model if model is not None else default) != OFFICIAL_PROVIDER or bases is None:
        return "provider"
    home = deepseek_settings.dsh_home(env) if home is None else home
    values = [*bases, *_sources(home, env, BASE_NAME)]
    return None if all(_official(value) for value in values) else "base_url"


def _opener(*handlers):
    return urllib.request.build_opener(subscription._NoRedirect(), *handlers)


def _request(opener, token):
    request = urllib.request.Request(URL, headers={"Authorization": "Bearer " + token,
        "Accept": "application/json", "User-Agent": "studio-deepseek-usage/1.0"})
    with opener.open(request, timeout=TIMEOUT) as response:
        raw = response.read(BODY_LIMIT + 1)
    if len(raw) > BODY_LIMIT:
        raise ValueError()
    value = json.loads(raw)
    if not isinstance(value, dict) or not isinstance(value.get("balance_infos"), list):
        raise ValueError()
    return value


def read(*, model=None, default=None, bases=(), home=None, environ=None, opener=None, now=time.time) -> dict:
    """Ответ `usage` для `deepseek`: окон нет, баланс — по валютам; сбой — причина в `balance.reason`.
    `default` — модель каталога по умолчанию, `bases` — `DeepSeekRunner.base_urls`."""
    env = os.environ if environ is None else environ
    home = deepseek_settings.dsh_home(env) if home is None else Path(home)
    balance = {"available": False, "items": []}
    reason = eligible(model, env, home=home, default=default, bases=bases)
    token = None
    if reason is None:
        token = key(home, env)
        reason = None if token else "key"
    if reason is None:
        try:
            raw = _request(_opener() if opener is None else opener, token)
            balance = {"available": raw.get("is_available") is True, "items": core.deepseek_balance(raw, ITEMS)}
        except (OSError, ValueError, TypeError, AttributeError):
            reason = "failed"
    if reason is not None:
        balance["reason"] = REASONS[reason]
    data = subscription.empty("deepseek", now(), NO_WINDOWS)
    data.update(source=limits.HOSTS["deepseek"], available="reason" not in balance, balance=balance)
    data["statistics"] = {"available": False, "source": "", "summary": {}, "daily": []}
    data.pop("message")
    return data
