"""Обратная совместимость имён SQL в db и db_migrations. История версий хранится в ядре."""
from legacy_model_options import BACKFILL as MODEL_OPTIONS_BACKFILL
from studio_native import core

YANDEX_DISK_GROUP = "Яндекс диск"
STUDIO_CLI_GROUP_KEY = "studio_cli"
DEFAULT_THEME = "dark"

#: «ё» = «е» в индексе: unicode61 их не сворачивает; содержимое search_docs — исходное (snippet() выделяет
#: по номерам токенов, а их замена не меняет). Поэтому FTS5 расходится с search_docs намеренно, и ремонт —
#: только search.reindex ('delete-all' и вставка с этой заменой): штатный 'rebuild' берёт тело как есть и
#: молча теряет «ё» = «е», а ('integrity-check', 1) сверяет с содержимым и пишет «malformed»
YO = "replace(replace({}, 'ё', 'е'), 'Ё', 'Е')"
#: документ чата и текст расшифровки — в индексе первые INDEX_CHARS знаков: триггеры токенизируют в
#: транзакции хода и удаления (цикл событий), документ на 2 млн знаков — 0,65 с; удаление — то же тело
INDEX_CHARS = 200_000
_CHAT_MESSAGE = ("INSERT INTO search_docs(section, item, part, user_id, model, created, body)"
                 " SELECT 'chat', new.chat_id, new.id, c.user_id, new.model, new.created, new.content"
                 " FROM chats c WHERE c.id = new.chat_id")
_CHAT_DOCUMENT = ("INSERT INTO search_docs(section, item, part, user_id, model, created, body)"
                  " SELECT 'chat', m.chat_id, new.id, new.user_id, m.model, m.created,"
                  f" new.name || ' ' || substr(new.text, 1, {INDEX_CHARS})"
                  " FROM messages m WHERE m.id = new.message_id")
_TRANSCRIPT = f"new.name || ' ' || substr(COALESCE(new.text, ''), 1, {INDEX_CHARS})"
_DOC = "INSERT INTO search_docs(section, item, part, user_id, model, created, body) VALUES"
_SCAN = _TRANSCRIPT
_TRANSLATION = (f"new.name || ' ' || substr(COALESCE(new.source, ''), 1, {INDEX_CHARS})"
                f" || ' ' || substr(COALESCE(new.text, ''), 1, {INDEX_CHARS})")
_TRASH_58 = ("chats", "images", "videos", "speeches", "transcripts", "scans", "translations", "voices",
             "chat_media", "knowledge_bases", "kb_documents")
#: раздел поиска записи корзины: запись в корзине уходит из поиска (у чата — с сообщениями и вложениями: их `item` —
#: id чата)
_TRASH_SEARCH_58 = {"chats": "chat", "images": "photo", "videos": "video", "speeches": "speech",
                    "transcripts": "transcribe", "scans": "ocr", "translations": "translate"}

SCHEMA, STEPS, _SQL = core.database_schema(MODEL_OPTIONS_BACKFILL)


def __getattr__(name):
    if name in _SQL:
        return _SQL[name]
    raise AttributeError(name)
