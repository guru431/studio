"""Ответы Open WebUI 0.13 → вид Студии (спека 2026-11-22-studio-open-webui-design, «Вид чата для страницы»).

Ответы Open WebUI преобразует studio_native/src/owui.rs без ввода-вывода и записи в журнал.
Формы — по исходнику Open WebUI v0.13.4: `routers/chats.py` (`ChatTitleIdResponse`, `ChatResponse`), `routers/folders.py`
(`FolderNameIdResponse`), `main.py` (`GET /api/models`), `utils/middleware.py` (элементы `output`: `reasoning`, `message`,
`function_call`, `function_call_output`), `utils/ask_user.py` (вопросы модели).

- `chat_item` — строка списка чатов; `folder_item`, `model_item` — папка и модель.
- `branch` — текущая ветка чата: от `currentId` по `parentId`, не больше числа сообщений чата; цикл и пропавший
  родитель — конец ветки, не исключение. Ответ — `{id, title, models, folder_id, messages}`.
- `chat_files` — прежние документы чата для `files` продолжения (Open WebUI перезаписывает ими `chat.files`).
- Неожиданная форма (нет ключа, список вместо объекта, ветка без текущего сообщения) — `Shape`: маршрут превращает
  её в 502 `owui_shape`. Текст `Shape` — только слова кода, ничего из ответа Open WebUI.
- Неизвестный элемент `output` — не ошибка: его тип попадает в `other`, страница показывает «элемент <тип>».
- `normalize` — событие `events` сокета Open WebUI → короткий набор событий Студии для SSE; неизвестное — `[]`.
"""
from studio_native import core

Shape = core.owui.Shape
RESULT_MAX = core.owui.RESULT_MAX
ARGS_MAX = core.owui.ARGS_MAX
TYPE_MAX = core.owui.TYPE_MAX
OPTION_LABEL_MAX = core.owui.OPTION_LABEL_MAX
OPTION_DESCRIPTION_MAX = core.owui.OPTION_DESCRIPTION_MAX
OPTION_INDEX_MAX = core.owui.OPTION_INDEX_MAX
PAUSED = core.owui.PAUSED

chat_item = core.owui.chat_item
folder_item = core.owui.folder_item
model_item = core.owui.model_item
prompt_suggestions = core.owui.prompt_suggestions
branch = core.owui.branch
chat_files = core.owui.chat_files
call_questions = core.owui.call_questions
normalize = core.owui.normalize
