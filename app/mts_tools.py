"""Запросы к МТС Бизнес API. Сетевой доступ и токен остаются у вызывающей стороны."""
from fastapi import HTTPException

import mts_codes
from studio_native import core

ADMIN = {"location", "structure-sim", "personal-status", "personal", "sim-list"}


directory = core.mts_directory_query
headers = core.mts_query_headers
