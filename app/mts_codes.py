"""Локальные справочники МТС Бизнес API. Коды стран, ответов и блокировок.

https://support.mts.ru/mts_biznes_api/personalnie-dannie-polzovatelya-nomera/spravochnik-stran-dlya-country_code
https://support.mts.ru/mts_biznes_api/opisanie-kodov-rezultatov-otvetov/kodi-oshibok-mts-biznes-api
https://support.mts.ru/mts_biznes_api/opisanie-kodov-rezultatov-otvetov/opisanie-kodov-rezultatov-otvetov-mts-biznes-api
"""
from studio_native import core

COUNTRY_CODES, BLOCK_CODES, HTTP_STATUS, ERROR_CODES = core.mts_codes()
