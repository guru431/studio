"""Запросы к МТС Бизнес API. Сетевой доступ и токен остаются у вызывающей стороны."""
from fastapi import HTTPException

import mts_codes
from studio_native import core

ADMIN = {"location", "structure-sim", "personal-status", "personal", "sim-list"}


def directory(action, query):
    return core.mts_directory(action, query, mts_codes)


def headers(action, q):
    try:
        return core.mts_headers(action, q.number)
    except ValueError as exc:
        raise HTTPException(422, {"code": "reference", "message": str(exc)}) from None
