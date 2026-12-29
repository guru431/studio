"""Цепочка промптов картинки и ролика (спека 2026-10-20, решение 11, раздел 6.6).

Шаг — словарь: `kind` (upload / generation / edit / brush / video) и что известно о шаге — `image_id`
или `video_id`, `media_id`, `model`, `prompt`, `size`, `seed`, `strength`, `created`, у ролика ещё
`seconds`, `quality`, `prompt_source`. Цепочка — снимок на момент создания (столбец `chain`):
цепочка исходника плюс свой шаг, поэтому удалённая промежуточная картинка не уносит промпт. Старые
строки (`chain` NULL) собираются по ссылкам `source_media_id` → картинка с таким `media_id`.

Читаются только строки этого `user_id`: чужой исходник — шаг `upload` без промпта, а его файл в
ответе не называется (`annotate`). В журнал ничего. Только синхронное чтение базы: create_job и
create_video зовут of_source без `await` между проверкой исходника и INSERT.
"""
import state
from studio_native import core

MAX_DEPTH = 50                     # шагов, собранных по ссылкам у старой строки


image_step = core.image_step
video_step = core.video_step


def _image_row(user_id: int, media_id: str):
    return core.chain_source_image(state.DB, user_id, media_id)


def of_source(user_id: int, media_id: "str | None") -> list[dict]:
    """Цепочка исходника: картинка истории этого пользователя — её цепочка, прочее — шаг `upload`."""
    sources = core.GallerySources(state.DB, user_id, of_image)
    return core.source_chain(media_id, sources.local, sources.remote, MAX_DEPTH)


def of_image(user_id: int, row) -> list[dict]:
    return core.image_chain(row, lambda mid: _image_row(user_id, mid), MAX_DEPTH)


def of_video(user_id: int, row) -> list[dict]:
    return core.video_chain(row, lambda mid: of_source(user_id, mid))


def video_counts(user_id: int, rows) -> dict[str, int]:
    """Число шагов ленты без полных цепочек; предки старых роликов — одним запросом, только свои."""
    return core.video_history_counts(state.DB, user_id, rows, MAX_DEPTH, lambda mid: of_source(user_id, mid))


def annotate(user_id: int, chain: list[dict]) -> list[dict]:
    """Копия для ответа API: `gone` — картинки или ролика шага больше нет или он в корзине (сборка цепочки
    старой строки корзину читает: промпт шага — часть снимка); `media_id` — только своего живого файла."""
    return core.visible_chain(chain, core.GallerySources(state.DB, user_id, of_image).live)
