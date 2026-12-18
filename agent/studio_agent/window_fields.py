"""Подписи, состояния и строки вкладок окна моста."""
from . import setup
from .i18n import language, tr
from urllib.parse import urlsplit


TITLE = "Studio Agent"

NOT_LINKED = "Не подключён"

NOTE_PASSWORD = "Пароль нужен один раз и на компьютере не хранится"

CONFIRM_OFF = ("Отключить компьютер от студии? Студия забудет этот компьютер, идущие ходы прервутся. "
               "Чаты останутся на компьютере.")

CONFIRM_PIN_OFF = "Убрать PIN? Компьютер откроется в студии без PIN."

CONFIRM_QUIT = "Идёт заданий: {0}. Выйти сейчас и прервать их?"

FAILED = "ошибка моста"

DASH = "—"

# Состояние ядра → (слова, токен цвета палитры).
STATUS = {"online": ("На связи", "ok"), "connecting": ("Подключается…", "muted"),
          "offline": ("Нет связи — переподключаюсь", "warn"), "revoked": ("Компьютер отозван в студии", "danger"),
          "disabled": ("Учётка отключена в студии — подключусь после включения", "warn"),
          "replaced": ("Ключ используется другим мостом", "danger"), "setup": (NOT_LINKED, "muted")}

PIN_WORDS = {"none": "PIN не задан", "set": "PIN задан", "locked": "PIN заблокирован после 5 ошибок"}

PIN_BUTTONS = {"none": ("set",), "set": ("change", "clear"), "locked": ("unlock", "change")}

BUTTONS = {"set": "Задать PIN", "change": "Изменить PIN", "clear": "Убрать PIN", "unlock": "Снять блок"}

REPLACED_HINT = "Подключить снова — этот компьютер заберёт канал у другого моста"

# Кнопка карточки «Подключение» → (слова, стиль): `off` — отвязка с подтверждением, `relogin` — после отзыва стереть
# ключ без запроса к студии, `reconnect` — заменённый забирает канал (`restart_link`; ничего не стирается).
MAIN_BUTTONS = {"off": ("Отключиться", "Danger.TButton"), "relogin": ("Войти заново", "Accent.TButton"),
                "reconnect": ("Подключить снова", "Accent.TButton")}

def view_of(enrolled: bool) -> str:
    """`link` — «Подключение» (есть ключ), `login` — «Вход»."""
    return "link" if enrolled else "login"

def status_of(state: str) -> tuple[str, str]:
    """Слова и цвет карточки «Подключение»; `setup` здесь — только что привязан, канал ещё не поднят."""
    words, token = STATUS["connecting"] if state == "setup" else STATUS.get(state, STATUS["connecting"])
    return tr(words), token

def card_of(state: str) -> tuple[str, str, str, str]:
    """Карточка состояния: слова, токен цвета точки, приглушённая строка у кнопки (или пусто), кнопка
    (`MAIN_BUTTONS`). Заменённый (`replaced`) ключ не стирает: второй мост той же учётки Windows в другом сеансе
    живёт с тем же `key.bin` и `pin.bin` — стёртый PIN открыл бы ему любую сессию без PIN."""
    words, token = status_of(state)
    if state == "replaced":
        return words, token, tr(REPLACED_HINT), "reconnect"
    return words, token, "", "relogin" if state == "revoked" else "off"

def state_action(view: str, state: str, busy: bool) -> str:
    """Что окну делать со сменой состояния ядра: `wait` — идёт операция или открыто подтверждение (применить после:
    её обработчики держат виджеты окна), `render` — сменился вид (Вход ↔ Подключение), `card` — карточку
    состояния на месте, `none` — форму входа с введённым не трогать."""
    if busy:
        return "wait"
    if view_of(state != "setup") != view:
        return "render"
    return "card" if view == "link" else "none"

def pin_row(status: str | None) -> tuple[str, tuple[str, ...]]:
    """Строка PIN и кнопки (`set`, `change`, `clear`, `unlock`); `None` — ещё не прочитан."""
    if status not in PIN_WORDS:
        return "", ()
    return tr(PIN_WORDS[status]), PIN_BUTTONS[status]

# Строки состояния помощников окна: ключ — как в `Controller.backend_status`.
BACKENDS = (("claude", "Claude Code"), ("codex", "Codex"), ("opencode", "OpenCode"), ("deepseek", "DeepSeek Harness"),
            ("antigravity", "Antigravity"), ("pi", "Pi Coding Agent"))

def backend_row(status: dict | None) -> tuple[str, str]:
    """Результат собственной проверки помощника; связь со студией этого статуса не определяет."""
    if not status or status.get("status") == "checking":
        return tr("Проверка…"), "muted"
    if status.get("status") == "ready":
        return tr("Доступен · моделей: {0}", status['models']), "ok"
    if status.get("reason") == "node":  # DeepSeek Harness стоит, но Node.js старше нужного
        return tr("Недоступен · нужен Node.js новее"), "warn"
    return tr("Недоступен"), "warn"

# Самопроверка (`selfcheck`): подписи пунктов, слова кодов и цвет состояния.
CHECKS = {"git": "Git", "claude": "Claude Code", "codex": "Codex", "opencode": "OpenCode",
          "deepseek": "DeepSeek Harness", "antigravity": "Antigravity", "pi": "Pi Coding Agent",
          "projects": "Папки проектов", "home": "Запись в каталог моста",
          "link": "Канал со студией", "desktop": "Удалённый рабочий стол", "disk": "Свободное место"}

CHECK_CODES = {"missing": "Не найден", "timeout": "Не ответил вовремя", "error": "Ошибка проверки",
               "node": "Нужен Node.js новее", "login": "Нет входа", "none": "Не настроены",
               "unreadable": "Нет доступа", "read_only": "Нет записи", "disabled": "Выключен в окне моста",
               "unsupported": "Не поддерживается", "screen": "Нет разрешения на запись экрана",
               "input": "Нет разрешения на управление вводом", "low": "Мало места"}

CHECK_TOKENS = {"ok": "ok", "warn": "warn", "fail": "danger", "off": "muted"}

def check_rows(data: dict | None) -> list[tuple[str, str, str]]:
    """Пункты самопроверки → (подпись, слова, токен цвета); без итога — одна строка «не удалось»."""
    if not data:
        return [(tr("Самопроверка"), tr("Не удалось проверить"), "danger")]
    rows = []
    for item in data["items"]:
        code = item.get("code")
        words = [tr(CHECK_CODES[code]) if code in CHECK_CODES else tr(STATUS[code][0]) if code in STATUS
                 else tr("В порядке") if item["state"] == "ok" else tr("Ошибка проверки")]
        if item.get("version"):
            words.append(item["version"])
        if item.get("login") in ("yes", "unknown") and code != "login":
            words.append(tr("вход есть" if item["login"] == "yes" else "вход не проверен"))
        if "total" in item and item["total"]:
            words.append(tr("доступно {0} из {1}", item["count"], item["total"]))
        if "free" in item:
            words.append(tr("свободно {0} ГБ", f"{item['free'] / 1024 ** 3:.1f}"))
        rows.append((tr(CHECKS.get(item["id"], item["id"])), " · ".join(words), CHECK_TOKENS.get(item["state"], "muted")))
    return rows

def pin_dialog_errors(pin: str, pin2: str) -> list[str]:
    """Окно «Задать / Изменить PIN»: пустой — не PIN."""
    return [tr(setup.PIN_WORDS)] if not pin else setup.pin_errors(pin, pin2)

def host_of(url: str) -> str:
    try:
        return urlsplit(url).hostname or url or DASH
    except ValueError:
        return url or DASH

def memory_row(data: dict | None) -> str:
    if data is None:
        return tr("Недоступно")
    available, total = (data[key] / 1024 ** 3 for key in ("available", "total"))
    comma = (lambda n: n.replace(".", ",")) if language() == "ru" else str
    return tr("Доступно {0} из {1} ГБ", comma(f"{available:.1f}"), comma(f"{total:.1f}"))

def permission_rows(data) -> str:
    allowed = {True: 'Разрешено', False: 'Нет доступа', None: 'Не удалось проверить'}
    session = {'ready': 'Доступен', 'locked': 'Экран заблокирован',
               'unavailable': 'Недоступен — откройте Studio Agent из «Приложений»'}
    return "\n".join((tr("Запись экрана: {0}", tr(allowed[data['screen']])),
                      tr("Управление вводом: {0}", tr(allowed[data['input']])),
                      tr("Графический сеанс: {0}", tr(session[data['session']]))))
