"""Зеркала проекта — группа равноправных копий (шаг схемы 63).

Группа — копии одного проекта у одного пользователя и их общие постоянные исключения (шифром). Копия — папка
компьютера: `project` — id проекта на нём, `root` + `name_key` + `location` (шифром `{name, folder}`) — адрес для
записи; неизвестное — NULL, дописывается `place`; `auto` — «синхронизировать после хода» (`project_mirrors.after_turn`); `held` (шифром `{путь: [запись, …]}`) — накопленные записи копии на
её синхронизациях, последние `HELD_MAX` на путь: правило 3 «уже держал» не теряет их, когда передача переписывает
состояние копии в паре. Пара — состояния двух копий на их последнюю синхронизацию
(шифром) и её время; стороны хранятся по возрастанию id (`a < b`), наружу — с точки зрения запрошенной копии.

Функции, кроме `adopt`, без своих транзакций: записи вызывающий оборачивает в `transaction()`.
Блобы состояний при переносе пар не расшифровываются. В журнал — только числа.
"""
import logging
import sqlite3
from typing import NamedTuple

from cryptography.fernet import InvalidToken

import security
import state
from studio_native import core

log = logging.getLogger("studio")
EXCLUDE_MAX = 64
HELD_MAX = 8  # накопленное «держал» копии: последних различных записей на путь
PATTERN_POLICY = b"studio-mirror-patterns"


class TooManyExclusions(OverflowError):
    """The existing rules would no longer fit after combining groups."""


class Pair(NamedTuple):
    state_x: dict | None
    state_y: dict | None
    synced: float | None
    mark: str | None


_json = core.mirror_json


def transaction():
    return state.transaction(immediate=True, nested=False)


def name_key(name: str) -> str:
    return security.digest(name.casefold())


def find(aid: int, pid: str) -> sqlite3.Row | None:
    return core.mirror_find_copy(state.DB, aid, pid, None)


def project_counts(aid: int) -> dict[str, int]:
    """Число остальных копий для списка проектов одного компьютера. Как `find`, берём первую запись проекта."""
    return core.mirror_project_counts(state.DB, aid)


def get(cid: int) -> sqlite3.Row | None:
    return core.mirror_get_copy(state.DB, cid, False)


def members(grp: int) -> list[sqlite3.Row]:
    return core.mirror_group_members(state.DB, grp)


def unlocated(aid: int, *, names=True, projects=True) -> list[sqlite3.Row]:
    return core.mirror_unknown_copies(state.DB, aid, names, projects)


def _unseal(blob):
    return core.json_decode(security.decrypt(blob))


def location(row) -> dict | None:
    """`{name, folder}` копии; адрес неизвестен — None. Сменённый ключ — `InvalidToken`."""
    return core.mirror_address(row, security.decrypt)


def create_group(user_id: int) -> int:
    return state.DB.execute("INSERT INTO mirror_groups(user_id) VALUES(?)", (user_id,)).lastrowid


def add(grp: int, agent: int, project: str | None, root: str | None, name: str | None, folder: str | None) -> int:
    return core.mirror_insert_copy(state.DB, grp, agent, project, (root, name, folder), name_key, _seal)


def exclusion_policy(grp: int) -> tuple[list[str], list[str]]:
    """Исключения группы; группы нет (удалили, пока шла передача) — `LookupError`: пустой список вместо прежнего
    дал бы мосту удалить исключённое в копии."""
    return core.mirror_exclusion_policy(state.DB, grp, _unseal)


def exclusions(grp: int) -> list[str]:
    return exclusion_policy(grp)[0]


def set_exclusions(grp: int, paths: list[str], patterns: list[str] | None = None) -> None:
    if patterns is None:
        try:
            patterns = exclusion_policy(grp)[1]
        except InvalidToken:
            patterns = []
    core.mirror_write_policy(state.DB, grp, paths, patterns, PATTERN_POLICY, _seal)


def clashes(g1: int, g2: int) -> list[str]:
    return core.mirror_group_clashes(state.DB, g1, g2)


def _union(left, right):
    try:
        return core.mirror_union(left, right, EXCLUDE_MAX)
    except ValueError:
        raise TooManyExclusions from None


def merge(into: int, other: int) -> None:
    """Копии `other` — в `into`, исключения — объединением (нечитаемые уступают читаемым), `other` удаляется."""
    core.mirror_merge_groups(state.DB, into, other, exclusion_policy, set_exclusions,
                             (InvalidToken, TooManyExclusions), EXCLUDE_MAX)


def remove(cid: int, *, prune: bool = True) -> None:
    """Удалить копию; при `prune` группа, где осталось меньше двух копий, удаляется (с оставшейся копией)."""
    core.mirror_remove_copy(state.DB, cid, prune)


def _row(x, y):
    a, b = sorted((x, y))
    return state.DB.execute("SELECT * FROM mirror_pairs WHERE a=? AND b=?", (a, b)).fetchone()


def _state(blob):
    if blob is None:
        return None
    try:
        return _unseal(blob)
    except InvalidToken:
        return None


def file_revisions(cid: int) -> dict:
    return core.mirror_copy_data(state.DB, cid, True, _state)


def save_file_revisions(cid: int, confirmed: dict | None) -> None:
    state.DB.execute("UPDATE mirror_copies SET file_revisions=? WHERE id=?", (_seal(confirmed or None), cid))


def pair(x: int, y: int) -> Pair:
    return core.mirror_pair_view(_row(x, y), x, _state, Pair)


def synced(x: int, y: int) -> float | None:
    row = _row(x, y)
    return row["synced"] if row is not None else None


def _kept(cid) -> dict[str, list]:
    """Накопленное копии `{путь: [запись, …]}` (новые — в конце); нет копии или нечитаемо (сменился ключ) — пусто."""
    return core.mirror_copy_data(state.DB, cid, False, _state)


def held_blobs(x: int) -> list[bytes | None]:
    """Сырые блобы для `held_from` (читаются на цикле событий): накопленное копии и её состояния в парах."""
    return core.mirror_held_blobs(state.DB, x)


def held_from(blobs: list[bytes | None]) -> dict[str, set[tuple]]:
    """Разбор `held_blobs` (без базы — можно вне цикла событий)."""
    return core.held_versions(_state(blobs[0]) or {}, (_state(blob) or {} for blob in blobs[1:]))


def held(x: int) -> dict[str, set[tuple]]:
    """Записи `(вид, значение, размер, режим)` (кроме пропущенных), которые копия `x` держала на момент любой из своих
    синхронизаций: накопленное копии и её состояния в парах (пары перенесённых зеркал накопленного не имеют)."""
    return held_from(held_blobs(x))


def _seal(value):
    return security.encrypt(_json(value)) if value is not None else None


def snapshot(x: int, y: int) -> tuple:
    """Сырые блобы перед записью синхронизации X → Y (на цикле событий): прежние состояния X и Y в паре и их
    накопленное."""
    return tuple(state.DB.execute(*core.mirror_snapshot_query(x, y)).fetchone())


def compute(snap: tuple, state_x: dict, state_y: dict) -> tuple:
    """Блобы записи синхронизации (без базы — можно вне цикла событий): оба состояния пары и накопленное обеих
    копий. В накопленное копии идут её прежнее состояние в паре (его она держала на прошлой синхронизации этой пары —
    у перенесённого зеркала это прежняя база) и новое; путей, которых в новом состоянии копии нет, накопленное больше
    не держит (только добавляет конфликты — осторожная сторона — и не даёт блобу расти мёртвыми путями)."""
    return core.mirror_seal_states(snap, state_x, state_y, _state, _seal, HELD_MAX)


def commit(x: int, y: int, snap: tuple, blobs: tuple, synced: float | None, *, only_new=False) -> bool | None:
    """Записать `compute` в транзакции вызывающего. Записано ли; блобы с `snapshot` изменились (другая передача той
    же копии) — None: посчитать заново."""
    return core.mirror_commit_pair(state.DB, x, y, snap, blobs, synced, only_new)


def save(x: int, y: int, state_x: dict, state_y: dict, synced: float | None) -> None:
    """Синхронизация X → Y: оба состояния — в пару и в накопленное своей копии (см. `compute`)."""
    snap = snapshot(x, y)
    commit(x, y, snap, compute(snap, state_x, state_y), synced)


def seal(x: int, y: int, state_x: dict, state_y: dict) -> None:
    """Первая сверка совпадающих копий: записать, только если состояния `y` в паре ещё нет."""
    snap = snapshot(x, y)
    commit(x, y, snap, compute(snap, state_x, state_y), None, only_new=True)


def _merge_copies(keep, drop):
    """Две строки одной папки — в одну: группы сливаются, пары `drop` переходят к `keep` (из двух пар с одной
    третьей копией остаётся более поздняя), строка `drop` удаляется, недостающие поля `keep` — из неё. Накопленное
    `drop` и состояния сторон отброшенных или перезаписанных пар не теряются — уходят в накопленное своих копий
    (`drop` и `keep` — одна папка)."""
    core.mirror_combine_copies(state.DB, keep, drop, merge, (_kept, _state, _seal), HELD_MAX)


def place(cid: int, *, project: str | None = None, root: str | None = None, name: str | None = None,
          folder: str | None = None) -> int:
    """Дописать известное о копии. Та же папка уже есть другой строкой того же компьютера (тот же `project` или
    тот же адрес) — строки сливаются; возвращается id оставшейся. Остаётся строка `cid`, если её адрес известен
    (он свежее: им только что пользовались), иначе — другая."""
    return core.mirror_place(state.DB, cid, project, (root, name, folder), name_key, _seal, _merge_copies)


def _adopt_row(row) -> None:
    """Одна строка `project_mirrors` — в группу."""
    core.mirror_adopt_row(state.DB, row, (_unseal, _seal), InvalidToken, (exclusions, _union, set_exclusions, merge))


def adopt() -> int:
    """При запуске: строки `project_mirrors`, ещё не перенесённые (прежний код, в том числе после отката), — в группы;
    группы без копий (все компьютеры группы отозваны) удаляются. Строка, перенос которой упал, откатывается к своей
    точке сохранения и не отмечается — запуск службы идёт дальше, следующий запуск попробует снова; в журнал — числа
    и имена типов ошибок. Число перенесённых строк."""
    with transaction():
        moved, failed = core.mirror_adopt(state.DB, _adopt_row)
    if moved:
        log.info("зеркала: перенесено строк %d", moved)
    if failed:
        log.warning("зеркала: не перенесено строк %d (%s)", len(failed), ", ".join(sorted(set(failed))))
    return moved
