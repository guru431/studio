"""Окно «Studio Agent» (`Toplevel` скрытого корня Tk): вид «Вход» до привязки и «Подключение» после; окна PIN и
подтверждений — `Toplevel` той же темы (`theme`).

Окно одно: повторный `open_main` поднимает открытое, состояние ядра приходит `update(state)` из очереди Tk
(`app.main`): окно перестраивает только смена вида, карточка состояния меняется на месте, а пока идёт операция или
открыт диалог — ничего (`state_action`). Всё блокирующее (сеть, DPAPI, scrypt, реестр) — `Controller` в своём
потоке, окно ждёт итог `root.after`. Пароль и PIN стираются из полей сразу после нажатия. Вид — чистые функции
(`view_of`, `STATUS`, `status_of`, `card_of`, `state_action`, `pin_row`, `pin_dialog_errors`, `host_of`): их
проверяют тесты без Tk."""

import logging
import os
import threading
import webbrowser

from . import VERSION, computer_info, host, theme
from .window_connection import ConnectionTab
from .window_settings import SettingsTabs
from .window_dialogs import PinDialog, confirm
from .window_fields import (
    BACKENDS, BUTTONS, CHECKS, CHECK_CODES, CHECK_TOKENS, CONFIRM_OFF, CONFIRM_PIN_OFF, CONFIRM_QUIT,
    DASH, FAILED, MAIN_BUTTONS, NOTE_PASSWORD, NOT_LINKED, PIN_BUTTONS, PIN_WORDS, REPLACED_HINT,
    STATUS, TITLE, backend_row, card_of, check_rows, host_of, memory_row, permission_rows,
    pin_dialog_errors, pin_row, state_action, status_of, view_of,
)
from .i18n import tr

log = logging.getLogger(__name__)


_window = None


def _work_area(win):
    """Рабочая область монитора окна, без панели задач; запасной вариант — границы Tk."""
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        class MonitorInfo(ctypes.Structure):
            _fields_ = [("size", wintypes.DWORD), ("monitor", wintypes.RECT),
                        ("work", wintypes.RECT), ("flags", wintypes.DWORD)]

        user = ctypes.WinDLL("user32", use_last_error=True)
        user.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
        user.MonitorFromWindow.restype = wintypes.HANDLE
        user.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.POINTER(MonitorInfo)]
        info = MonitorInfo(size=ctypes.sizeof(MonitorInfo))
        monitor = user.MonitorFromWindow(int(win.wm_frame(), 0), 2)
        if monitor and user.GetMonitorInfoW(monitor, ctypes.byref(info)):
            area = info.work
            return area.left, area.top, area.right - area.left, area.bottom - area.top
    width, height = win.wm_maxsize()
    return 0, 0, min(width, win.winfo_screenwidth()), min(height, win.winfo_screenheight())


def open_main(root, controller):
    """Окно моста; открыто — поднять."""
    global _window
    if _window is not None and _window.alive():
        _window.lift()
        return _window
    _window = MainWindow(root, controller)
    return _window


open_setup = open_main  # прежнее имя


def update(state: str) -> None:
    """Состояние ядра (из очереди Tk): открытое окно — по `state_action`."""
    if _window is not None and _window.alive():
        _window.on_state(state)


def login_changed(login: str) -> None:
    """Логин из `welcome` записан (событие ядра `login`): строка «Вход» открытого окна."""
    if _window is not None and _window.alive():
        _window.show_login(login)


def pin_changed() -> None:
    """PIN сменили мимо окна (трей «Снять блок PIN»): открытое окно перечитывает строку PIN."""
    if _window is not None and _window.alive() and _window.enrolled:
        _window.refresh_pin()


def backends_changed() -> None:
    """Проверка Claude Code или Codex закончилась: обновить только их строки."""
    if _window is not None and _window.alive():
        _window.show_backends()


def activity_changed() -> None:
    """Только локальные счётчики и подключение экрана; снимки и тексты задач сюда не передаются."""
    if _window is not None and _window.alive():
        _window.show_activity()


def prepare(root, dark: bool | None = None) -> dict:
    """Тема корня и значок окон — один раз; итог — палитра."""
    c = getattr(root, "_studio_palette", None)
    if c is None or (dark is not None and c["dark"] != dark):
        from PIL import ImageTk

        from . import tray

        c = root._studio_palette = theme.apply(root, dark)
        root._studio_icons = [ImageTk.PhotoImage(tray.icon(n), master=root) for n in (64, 32, 16)]
        root.iconphoto(True, *root._studio_icons)
    return c


class MainWindow(ConnectionTab, SettingsTabs):
    def ask_quit(self):
        ask_quit(self.root, self.ctrl, self.ctrl.request_quit)

    def __init__(self, root, controller):
        import tkinter as tk
        from tkinter import ttk

        self.tk, self.ttk = tk, ttk
        self.root, self.ctrl = root, controller
        self.c = prepare(root, theme.dark_for(controller.config().theme))
        self.scale = root.winfo_fpixels("1i") / 96
        self.state = controller.state
        self.enrolled = controller.state != "setup"
        self.notice = ""  # над формой входа: студия не забыла компьютер при отвязке
        self.pin: str | None = None
        self.busy = 0  # идут операции окна и открыты его диалоги: окно не перестраивается, кнопки неактивны
        self.pending = False  # состояние пришло, пока окно занято, — применить после
        self.buttons: list = []  # кнопки вида «Подключение», что гаснут на время операции
        self.win = tk.Toplevel(root, background=self.c["bg"])
        self.win.title(TITLE)
        self.win.resizable(False, False)
        self.win.protocol("WM_DELETE_WINDOW", self.close)
        self.win.bind("<Escape>", lambda e: self.close())
        theme.dark_title(self.win, self.c["dark"])
        self.win.rowconfigure(0, weight=1)
        self.win.columnconfigure(0, weight=1)
        self.viewport = None
        self._fit_pending = False
        self._body_window = None
        self.permission_value = None
        self._permission_check = False
        if host.MACOS:
            self.win.bind('<FocusIn>', lambda _: self.refresh_permissions())
        else:
            self.viewport = tk.Canvas(self.win, background=self.c["bg"], highlightthickness=0,
                                      borderwidth=0, takefocus=False)
            self.viewport.grid(row=0, column=0, sticky="nsew")
            self.scroll = ttk.Scrollbar(self.win, orient="vertical", command=self.viewport.yview)
            self.viewport.configure(yscrollcommand=self.scroll.set)
            self.win.bind("<MouseWheel>", self.scroll_wheel)
            self.win.bind("<FocusIn>", self.reveal_focus)
        self.body = None
        self.render()
        self.refresh_connection_info()
        self.lift()
        if self.enrolled:
            self.refresh_pin()

    # --- общее ---

    def px(self, n: float) -> int:
        return round(n * self.scale)

    def schedule_fit(self, _event=None) -> None:
        if not self._fit_pending:
            self._fit_pending = True
            self.win.after_idle(self.fit_content)

    def fit_content(self) -> None:
        self._fit_pending = False
        if not self.alive():
            return
        left, top, available_width, available_height = _work_area(self.win)
        width, height = self.body.winfo_reqwidth(), self.body.winfo_reqheight()
        if self.viewport is not None:
            width = min(width, max(1, available_width - self.px(32)))
            content_height = height
            height = min(height, max(1, available_height - self.px(48)))
            if content_height > height:
                self.scroll.grid(row=0, column=1, sticky="ns")
            else:
                self.scroll.grid_remove()
            self.viewport.itemconfigure(self._body_window, width=width)
            self.viewport.configure(width=width, height=height, scrollregion=(0, 0, width, content_height))
            if content_height > height:
                width += self.scroll.winfo_reqwidth()
        x = max(left, min(self.win.winfo_x(), left + available_width - width - self.px(16)))
        y = max(top, min(self.win.winfo_y(), top + available_height - height - self.px(48)))
        self.win.geometry(f"{x:+d}{y:+d}")

    def scroll_wheel(self, event):
        if self.viewport.yview() != (0.0, 1.0):
            self.viewport.yview_scroll(-int(event.delta / 120) or (-1 if event.delta > 0 else 1), "units")
            return "break"

    def reveal_focus(self, event) -> None:
        widget = event.widget
        if widget is self.win or not str(widget).startswith(str(self.body) + "."):
            return
        self.win.after_idle(lambda: self.reveal_widget(widget))

    def reveal_widget(self, widget) -> None:
        if not self.alive() or not widget.winfo_exists():
            return
        top = widget.winfo_rooty() - self.viewport.winfo_rooty()
        bottom = top + widget.winfo_height()
        shift = top if top < 0 else bottom - self.viewport.winfo_height() if bottom > self.viewport.winfo_height() else 0
        if shift:
            position = self.viewport.canvasy(0) + shift
            self.viewport.yview_moveto(position / max(1, self.body.winfo_height()))

    def alive(self) -> bool:
        try:
            return bool(self.win.winfo_exists())
        except self.tk.TclError:
            return False

    def close(self) -> None:
        if self.alive():
            self.win.destroy()

    def lift(self) -> None:
        """Поверх прочих окон: корень скрыт, а окно открывает трей или автозапуск."""
        self.win.deiconify()
        self.win.lift()
        self.win.attributes("-topmost", True)
        self.root.after(300, lambda: self.alive() and self.win.attributes("-topmost", False))
        self.win.focus_force()

    def hold(self) -> None:
        """Операция или диалог начались: перестроения ждут, кнопки гаснут."""
        self.busy += 1
        self.sync_buttons()

    def release(self) -> None:
        """Операция или диалог кончились; последнее — пришедшее тем временем состояние применяется."""
        self.busy = max(self.busy - 1, 0)
        self.sync_buttons()
        if not self.busy and self.pending and self.alive():
            self.pending = False
            self.on_state(self.state)

    def sync_buttons(self) -> None:
        self.buttons = [b for b in self.buttons if b.winfo_exists()]
        for b in self.buttons:
            b.state(["disabled"] if self.busy else ["!disabled"])

    def work(self, fn, done, *, hold: bool = True) -> None:
        """`fn` — в своём потоке (сеть, DPAPI, scrypt); `done(итог, сбой)` — в потоке Tk, если окно открыто. `hold` —
        на это время окно занято (`hold`/`release`)."""
        result: dict = {}
        if hold:
            self.hold()

        def run() -> None:
            try:
                result["value"] = fn()
            except Exception as e:
                log.warning("окно: %s", type(e).__name__)
                result["failed"] = True

        threading.Thread(target=run, name="studio-agent-window", daemon=True).start()

        def check() -> None:
            if not self.alive():
                return
            if not result:
                self.root.after(50, check)
                return
            try:
                done(result.get("value"), bool(result.get("failed")))
            finally:
                if hold:
                    self.release()

        self.root.after(50, check)

    def on_state(self, state: str) -> None:
        self.state = state
        action = state_action(view_of(self.enrolled), state, self.busy > 0)
        if action == "wait":
            self.pending = True
        elif action == "render":
            self.enrolled = state != "setup"
            if self.enrolled:
                self.notice = ""
                self.pin = None
            self.render()
            if self.enrolled:
                self.refresh_pin()
        elif action == "card":
            self.show_card()
            self.show_studio()

    def refresh_pin(self) -> None:
        """Строка PIN заново (DPAPI — в потоке); прочее окна не трогает: ошибки под ней остаются."""
        def done(status, failed):
            self.pin = None if failed else status
            self.show_pin()

        self.work(self.ctrl.pin_status, done, hold=False)

    def render(self) -> None:
        ttk = self.ttk
        self.buttons = []
        self.card_widgets = self.pin_line = self.login_value = self.activity_widgets = self.permission_value = None
        self.backend_widgets = {}
        if self.body is not None:
            self.body.destroy()
        if self.viewport is None:
            self.body = ttk.Frame(self.win, padding=self.px(8))
            self.body.grid(row=0, column=0, sticky='nsew')
        else:
            if self._body_window is not None:
                self.viewport.delete(self._body_window)
            self.body = ttk.Frame(self.viewport, padding=self.px(8))
            self._body_window = self.viewport.create_window(0, 0, window=self.body, anchor="nw")
            self.viewport.yview_moveto(0)
        self.body.bind("<Configure>", self.schedule_fit)
        self.body.columnconfigure(0, weight=1, minsize=self.px(400))  # ширина не скачет со сменой состояния
        self.header()
        if view_of(self.enrolled) == "login":
            self.login_view()
        else:
            self.link_view()
        self.schedule_fit()

    def header(self) -> None:
        from PIL import ImageTk

        from . import tray

        ttk = self.ttk
        top = ttk.Frame(self.body)
        top.grid(row=0, column=0, sticky="ew", pady=(0, self.px(8)))
        top.columnconfigure(1, weight=1)
        self._logo = ImageTk.PhotoImage(tray.icon(self.px(24)), master=self.win)
        ttk.Label(top, image=self._logo).grid(row=0, column=0, padx=(0, self.px(10)))
        ttk.Label(top, text=f"{TITLE} {VERSION}", style="Title.TLabel").grid(row=0, column=1, sticky="w")
        if view_of(self.enrolled) == "login":
            controls = ttk.Frame(top)
            controls.grid(row=0, column=2, sticky="e", padx=(self.px(12), 0))
            self.theme_controls(controls, row=0, card=False, span=1)

    def theme_controls(self, host, *, row: int, card: bool, span: int = 2) -> None:
        """Два явных варианта темы; старый config до выбора следует Windows."""
        ttk = self.ttk
        prefix = "Card." if card else ""
        box = ttk.Frame(host, style=prefix + "TFrame")
        box.grid(row=row, column=0, columnspan=span, sticky="ew", pady=(0, self.px(6)))
        box.columnconfigure(0, weight=1)
        ttk.Label(box, text=tr("Тема"), style=prefix + "Muted.TLabel").grid(row=0, column=0, sticky="w")
        selected = self.tk.StringVar(value="dark" if self.c["dark"] else "light")
        problem = self.tk.StringVar()

        def change() -> None:
            previous = "dark" if self.c["dark"] else "light"
            choice = selected.get()
            if self.busy:
                selected.set(previous)
                return
            problem.set("")

            def done(_, failed):
                if failed:
                    selected.set(previous)
                    problem.set(tr(FAILED))
                else:
                    self.apply_theme(choice)

            self.work(lambda: self.ctrl.set_theme(choice), done)

        for column, (value, label) in enumerate((("light", "Светлая"), ("dark", "Тёмная")), start=1):
            button = ttk.Radiobutton(box, text=tr(label), value=value, variable=selected, command=change,
                                    style=prefix + "TRadiobutton")
            button.grid(row=0, column=column, sticky="e", padx=(self.px(12), 0))
            self.buttons.append(button)
        error = ttk.Label(box, textvariable=problem, style=prefix + "Error.TLabel")
        error.grid(row=1, column=0, columnspan=3, sticky="w")
        error.grid_remove()
        problem.trace_add("write", lambda *_: error.grid() if problem.get() else error.grid_remove())

    def apply_theme(self, choice: str) -> None:
        """Перекрасить на месте: введённые поля, сообщения об ошибках и PIN не теряются."""
        previous = self.c
        self.c = prepare(self.root, theme.dark_for(choice))

        def recolour(widget):
            if isinstance(widget, (self.tk.Frame, self.tk.Canvas, self.tk.Toplevel)):
                old = widget.cget("background")
                token = "panel" if old == previous["panel"] else "bg"
                widget.configure(background=self.c[token])
                if isinstance(widget, self.tk.Frame) and int(widget.cget("highlightthickness")):
                    widget.configure(highlightbackground=self.c["border"], highlightcolor=self.c["border"])
            for child in widget.winfo_children():
                recolour(child)

        recolour(self.win)
        theme.dark_title(self.win, self.c["dark"])
        self.show_card()
        self.show_backends()

    def card(self, row: int, *, host=None):
        """Карточка: панель с границей."""
        outer = self.tk.Frame(self.body if host is None else host, background=self.c["panel"], highlightthickness=1,
                              highlightbackground=self.c["border"], highlightcolor=self.c["border"])
        outer.grid(row=row, column=0, sticky="ew", pady=(0, self.px(6)))
        inner = self.ttk.Frame(outer, style="Card.TFrame", padding=self.px(10))
        inner.pack(fill="both", expand=True)
        inner.columnconfigure(0, weight=1)
        return inner

    # --- «Вход» ---


    # --- «Подключение» ---


def ask_quit(root, controller, quit_now) -> None:
    """«Выйти сейчас» окна и «Выход сейчас» трея: идут задания — сначала подтверждение в окне моста."""
    state = controller.activity_status()
    tasks = state["tasks"]
    if not tasks and not state.get("unsent"):
        quit_now()
        return
    message = tr(CONFIRM_QUIT, tasks)
    if state.get("unsent") or state.get("queued"):
        message += "\n" + tr("В очереди {0}, на паузе {1}, не восстановлено {2}. Вернитесь в чат перед выходом.",
                              state["queued"], state["paused"], state["unsent"])
    confirm(open_main(root, controller), message, tr("Выйти"), quit_now)
