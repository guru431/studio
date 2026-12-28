"""Слова сервера по-английски так же, как их переводит страница: `message` — `StudioI18n.message`
(`static/i18n.js`) на сервере по словарю `static/en.js`. Нужен английским выгрузкам (`exports.server_word`): причина
нераспознанной страницы, ошибка ответа и шага чата приходят из базы русскими, страница переводит их на лету.
`en.js` разбирается один раз при первом обращении; сверку с настоящим `i18n.js` в node держит
tests/test_i18n_server.py."""
import functools
from pathlib import Path
from studio_native import core

EN_JS = Path(__file__).resolve().parent / "static" / "en.js"


@functools.cache
def _catalog() -> core.EnglishCatalog:
    """`StudioEnglish` (текст → перевод) и шаблоны `StudioEnglishMessages` регулярными выражениями: голая
    подстановка — тоже слова сервера, подстановка в «» и шаблоны `StudioEnglishVerbatim` — как есть."""
    return core.EnglishCatalog.from_source(EN_JS.read_text(encoding="utf-8"))


def message(source: str, depth: int = 0) -> str:
    """Текст целиком, с малой буквы или шаблоном — по-английски; незнакомый — как есть."""
    return _catalog().message(source, depth)
