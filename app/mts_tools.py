"""Запросы к МТС Бизнес API. Сетевой доступ и токен остаются у вызывающей стороны."""
from fastapi import HTTPException

import mts_codes
from studio_native import core

ADMIN = {"location", "structure-sim", "personal-status", "personal", "sim-list"}


def directory(action, query):
    if action == "country":
        return core.mts_lookup(mts_codes.COUNTRY_CODES, query, True)
    if action == "block-codes":
        return mts_codes.BLOCK_CODES
    if action == "http":
        return core.mts_lookup(mts_codes.HTTP_STATUS, query, False)
    if action == "codes":
        return mts_codes.ERROR_CODES


def phones(n, limit):
    try:
        return core.mts_numbers(n.strip(), False, limit)
    except ValueError as exc:
        raise HTTPException(422, {"code": "reference", "message": str(exc)}) from None


def headers(action, q):
    if action != "personal-status":
        return {}
    result = {"x-soap-action": "http://schemas.sitels.ru/FORIS/IL/JsonApi/IGetOperationsResultService%GetOperationResult"}
    if q.number.strip():
        result["X-MTS-MSISDN"] = phones(q.number, 1)[0]
    return result


def method(action, q, period):
    try:
        return core.mts_method(action, q, period)
    except ValueError as exc:
        raise HTTPException(422, {"code": "reference", "message": str(exc)}) from None
