"""Диалоги PIN и подтверждений окна моста."""
from __future__ import annotations
from typing import TYPE_CHECKING
from . import theme
from .i18n import tr
from .window_fields import FAILED, TITLE, pin_dialog_errors

if TYPE_CHECKING:
    from .window import MainWindow


class _Dialog:
    """Окно поверх главного той же темы: модальное, Escape и крестик — «Отмена»."""

    def __init__(self, main: MainWindow, title: str):
        tk, ttk = main.tk, main.ttk
        self.main = main
        self.win = tk.Toplevel(main.win, background=main.c["bg"])
        self.win.title(title)
        self.win.resizable(False, False)
        self.win.transient(main.win)
        self.win.protocol("WM_DELETE_WINDOW", self.close)
        self.win.bind("<Escape>", lambda e: self.close())
        theme.dark_title(self.win, main.c["dark"])
        self.body = ttk.Frame(self.win, padding=main.px(20))
        self.body.grid(row=0, column=0, sticky="nsew")
        self.body.columnconfigure(0, weight=1)
        main.hold()  # пока открыт — главное окно не перестраивается: `on_ok` держит его виджеты

    def buttons(self, row: int, ok: str, style: str, command):
        ttk = self.main.ttk
        bar = ttk.Frame(self.body)
        bar.grid(row=row, column=0, sticky="e", pady=(self.main.px(16), 0))
        go = ttk.Button(bar, text=ok, style=style, command=command)
        go.grid(row=0, column=0)
        ttk.Button(bar, text=tr("Отмена"), command=self.close).grid(row=0, column=1, padx=(self.main.px(8), 0))
        self.win.bind("<Return>", lambda e: command())
        return go

    def show(self) -> None:
        self.win.update_idletasks()
        m = self.main.win
        x = m.winfo_rootx() + (m.winfo_width() - self.win.winfo_reqwidth()) // 2
        y = m.winfo_rooty() + (m.winfo_height() - self.win.winfo_reqheight()) // 3
        self.win.geometry(f"+{max(x, 0)}+{max(y, 0)}")
        self.win.grab_set()
        self.win.focus_force()

    def close(self) -> None:
        if self.win.winfo_exists():
            self.win.grab_release()
            self.win.destroy()
            self.main.release()


def confirm(main: MainWindow, text: str, ok: str, on_ok) -> None:
    """Подтверждение: опасная кнопка `ok` и «Отмена»."""
    dialog = _Dialog(main, TITLE)
    main.ttk.Label(dialog.body, text=text, wraplength=main.px(340), justify="left").grid(row=0, column=0, sticky="w")

    def go() -> None:
        on_ok()  # операция занимает окно раньше, чем диалог его отпустит: между ними перестроения нет
        dialog.close()

    dialog.buttons(1, ok, "Danger.TButton", go).focus_set()
    dialog.show()


class PinDialog(_Dialog):
    """«Задать PIN» / «Изменить PIN»: старый PIN не спрашивается (на машине — владелец учётки Windows)."""

    def __init__(self, main: MainWindow, title: str):
        super().__init__(main, title)
        tk, ttk = main.tk, main.ttk
        self.pin, self.pin2, self.errors = tk.StringVar(), tk.StringVar(), tk.StringVar()
        first = None
        for i, (label, var) in enumerate((("Новый PIN", self.pin), ("Ещё раз", self.pin2))):
            ttk.Label(self.body, text=tr(label)).grid(row=2 * i, column=0, sticky="w")
            entry = ttk.Entry(self.body, textvariable=var, show="•", width=24)
            entry.grid(row=2 * i + 1, column=0, sticky="ew", pady=(main.px(3), main.px(10)))
            first = first or entry
        ttk.Label(self.body, textvariable=self.errors, style="Error.TLabel").grid(row=4, column=0, sticky="w")
        self.go = self.buttons(5, tr("Сохранить"), "Accent.TButton", self.save)
        first.focus_set()
        self.show()

    def save(self) -> None:
        if not self.go.instate(["!disabled"]):
            return
        pin, pin2 = self.pin.get(), self.pin2.get()
        self.pin.set("")
        self.pin2.set("")
        found = pin_dialog_errors(pin, pin2)
        if found:
            self.errors.set("\n".join(found))
            return
        self.go.state(["disabled"])
        self.errors.set("")

        def done(_, failed) -> None:
            if failed:
                if self.win.winfo_exists():
                    self.go.state(["!disabled"])
                    self.errors.set(tr(FAILED))
                return
            self.close()
            self.main.refresh_pin()

        self.main.work(lambda: self.main.ctrl.set_pin(pin), done)
