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


def image_step(*, image_id: str, kind: str, model: str, prompt: str, size: str, seed: int,
               strength: "float | None", created: float) -> dict:
    return {"kind": kind, "image_id": image_id, "model": model, "prompt": prompt, "size": size, "seed": seed,
            "strength": strength, "created": created}


def video_step(*, video_id: str, prompt: str, prompt_source: "str | None", seconds: int, quality: str,
               created: float) -> dict:
    return {"kind": "video", "video_id": video_id, "prompt": prompt, "prompt_source": prompt_source,
            "seconds": seconds, "quality": quality, "created": created}


def _image_row(user_id: int, media_id: str):
    return state.DB.execute("SELECT * FROM images WHERE user_id = ? AND media_id = ?", (user_id, media_id)).fetchone()


def of_source(user_id: int, media_id: "str | None") -> list[dict]:
    """Цепочка исходника: картинка истории этого пользователя — её цепочка, прочее — шаг `upload`."""
    def local(mid):
        row = _image_row(user_id, mid)
        return of_image(user_id, row) if row is not None else None

    def external(mid):
        import images
        remote = images._mcp_photo_row(user_id, mid)
        if remote and state.DB.execute("SELECT 1 FROM mcp_servers WHERE id = ? AND protected = 0",
                                       (remote["server_id"],)).fetchone():
            return images._mcp_photo_out(remote)
        return None

    return core.source_chain(media_id, local, external, MAX_DEPTH)


def of_image(user_id: int, row) -> list[dict]:
    return core.image_chain(row, lambda mid: _image_row(user_id, mid), MAX_DEPTH)


def of_video(user_id: int, row) -> list[dict]:
    return core.video_chain(row, lambda mid: of_source(user_id, mid))


def video_counts(user_id: int, rows) -> dict[str, int]:
    """Число шагов ленты без полных цепочек; предки старых роликов — одним запросом, только свои."""
    sources = list({r["source_media_id"] for r in rows if r["chain"] is None and r["source_media_id"] is not None})
    parents = {}
    if sources:
        marks = ",".join("?" for _ in sources)
        ancestors = state.DB.execute(
            "WITH RECURSIVE ancestors(id, media_id, source_media_id, steps, depth) AS ("
            " SELECT id, media_id, source_media_id, json_array_length(chain), 1 FROM images"
            f" WHERE user_id = ? AND media_id IN ({marks})"
            " UNION SELECT i.id, i.media_id, i.source_media_id, json_array_length(i.chain), a.depth + 1"
            " FROM images i JOIN ancestors a ON i.media_id = a.source_media_id"
            " WHERE i.user_id = ? AND a.steps IS NULL AND a.depth < ?)"
            " SELECT id, media_id, source_media_id, steps FROM ancestors",
            (user_id, *sources, user_id, MAX_DEPTH))
        parents = {r["media_id"]: r for r in ancestors}
    return core.video_counts(rows, parents, lambda mid: of_source(user_id, mid), MAX_DEPTH)


def annotate(user_id: int, chain: list[dict]) -> list[dict]:
    """Копия для ответа API: `gone` — картинки или ролика шага больше нет или он в корзине (сборка цепочки
    старой строки корзину читает: промпт шага — часть снимка); `media_id` — только своего живого файла."""
    def live(kind, ident):
        if kind == "mcp":
            import images
            return images._mcp_photo_row(user_id, ident) is not None
        sql = {"image": "SELECT 1 FROM images WHERE id = ? AND user_id = ? AND deleted IS NULL",
               "video": "SELECT 1 FROM videos WHERE id = ? AND user_id = ? AND deleted IS NULL",
               "media": "SELECT 1 FROM media WHERE id = ? AND user_id = ?"}
        return state.DB.execute(sql[kind], (ident, user_id)).fetchone() is not None

    return core.visible_chain(chain, live)
