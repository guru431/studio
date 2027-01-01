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


name_key = core.copy_name_key
find = core.copy_find

#: Число остальных копий для списка проектов одного компьютера. Как `find`, берём первую запись проекта.
project_counts = core.copy_project_counts
get = core.copy_get
members = core.copy_members
unlocated = core.copy_unlocated
_unseal = core.copy_unseal

#: `{name, folder}` копии; адрес неизвестен — None. Сменённый ключ — `InvalidToken`.
location = core.copy_location
create_group = core.copy_create_group
add = core.copy_add

#: Исключения группы; группы нет (удалили, пока шла передача) — `LookupError`: пустой список вместо прежнего
#: дал бы мосту удалить исключённое в копии.
exclusion_policy = core.copy_exclusion_policy
exclusions = core.copy_exclusions
set_exclusions = core.copy_write_exclusions
clashes = core.copy_clashes
_union = core.copy_union

#: Копии `other` — в `into`, исключения — объединением (нечитаемые уступают читаемым), `other` удаляется.
merge = core.copy_merge

#: Удалить копию; при `prune` группа, где осталось меньше двух копий, удаляется (с оставшейся копией).
remove = core.copy_remove
_state = core.copy_saved_state
file_revisions = core.copy_revisions
save_file_revisions = core.copy_save_revisions
pair = core.copy_pair
synced = core.copy_synced

#: Накопленное копии `{путь: [запись, …]}` (новые — в конце); нет копии или нечитаемо (сменился ключ) — пусто.
_kept = core.copy_kept

#: Сырые блобы для `held_from` (читаются на цикле событий): накопленное копии и её состояния в парах.
held_blobs = core.copy_held_blobs

#: Разбор `held_blobs` (без базы — можно вне цикла событий).
held_from = core.copy_held_from

#: Записи `(вид, значение, размер, режим)` (кроме пропущенных), которые копия `x` держала на момент любой из своих
#: синхронизаций: накопленное копии и её состояния в парах (пары перенесённых зеркал накопленного не имеют).
held = core.copy_held
_seal = core.copy_seal_value

#: Сырые блобы перед записью синхронизации X → Y (на цикле событий): прежние состояния X и Y в паре и их
#: накопленное.
snapshot = core.copy_snapshot

#: Блобы записи синхронизации (без базы — можно вне цикла событий): оба состояния пары и накопленное обеих
#: копий. В накопленное копии идут её прежнее состояние в паре (его она держала на прошлой синхронизации этой пары —
#: у перенесённого зеркала это прежняя база) и новое; путей, которых в новом состоянии копии нет, накопленное больше
#: не держит (только добавляет конфликты — осторожная сторона — и не даёт блобу расти мёртвыми путями).
compute = core.copy_compute

#: Записать `compute` в транзакции вызывающего. Записано ли; блобы с `snapshot` изменились (другая передача той
#: же копии) — None: посчитать заново.
commit = core.copy_commit

#: Синхронизация X → Y: оба состояния — в пару и в накопленное своей копии (см. `compute`).
save = core.copy_save

#: Первая сверка совпадающих копий: записать, только если состояния `y` в паре ещё нет.
seal = core.copy_seal_pair

#: Две строки одной папки — в одну: группы сливаются, пары `drop` переходят к `keep` (из двух пар с одной
#: третьей копией остаётся более поздняя), строка `drop` удаляется, недостающие поля `keep` — из неё. Накопленное
#: `drop` и состояния сторон отброшенных или перезаписанных пар не теряются — уходят в накопленное своих копий
#: (`drop` и `keep` — одна папка).
_merge_copies = core.copy_combine

#: Дописать известное о копии. Та же папка уже есть другой строкой того же компьютера (тот же `project` или
#: тот же адрес) — строки сливаются; возвращается id оставшейся. Остаётся строка `cid`, если её адрес известен
#: (он свежее: им только что пользовались), иначе — другая.
place = core.copy_place

#: Одна строка `project_mirrors` — в группу.
_adopt_row = core.copy_adopt_row

#: При запуске: строки `project_mirrors`, ещё не перенесённые (прежний код, в том числе после отката), — в группы;
#: группы без копий (все компьютеры группы отозваны) удаляются. Строка, перенос которой упал, откатывается к своей
#: точке сохранения и не отмечается — запуск службы идёт дальше, следующий запуск попробует снова; в журнал — числа
#: и имена типов ошибок. Число перенесённых строк.
adopt = core.copy_adopt
