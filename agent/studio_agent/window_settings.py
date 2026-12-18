"""Локальные настройки, PIN и активные задания в окне моста."""
import logging
import os
from . import host
from .i18n import tr
from .window_dialogs import PinDialog, confirm
from .window_fields import BUTTONS, CONFIRM_PIN_OFF, FAILED, pin_row

log = logging.getLogger(__name__)


class SettingsTabs:
    def settings_card(self, cfg) -> None:
        tk, ttk = self.tk, self.ttk
        box = self.card(0, host=self.settings_page)
        box.columnconfigure(0, weight=1)
        self.theme_controls(box, row=1, card=True)
        problem = tk.StringVar()
        self.folders_control(box, row=2, folders=list(cfg.projects_roots), problem=problem, save=True)
        self.turn_limit_control(box, row=4, value=cfg.max_turns, problem=problem)
        auto = tk.BooleanVar(value=self.ctrl.autostart_enabled())  # реестр, а не config.json

        def toggle() -> None:
            on = auto.get()
            problem.set("")

            def done(_, failed) -> None:
                if failed:
                    auto.set(not on)
                    problem.set(tr(FAILED))

            self.work(lambda: self.ctrl.set_autostart(on), done)

        box_auto = ttk.Checkbutton(box, text=tr("Запускать при входе в macOS" if host.MACOS else "Запускать при входе в Windows"), variable=auto, command=toggle,
                                   style="Card.TCheckbutton")
        box_auto.grid(row=5, column=0, columnspan=2, sticky="w", pady=self.px(6))
        self.buttons.append(box_auto)
        if host.MACOS:
            access = self.card(0, host=self.access_page)
            access_problem = tk.StringVar()
            self.desktop_control(access, row=0, enabled=cfg.desktop_enabled, problem=access_problem)
            ttk.Label(access, textvariable=access_problem, style="Card.Error.TLabel",
                      wraplength=self.px(380)).grid(row=1, column=0, sticky='w')
        else:
            self.desktop_control(box, row=6, enabled=cfg.desktop_enabled, problem=problem)
        self.pin_line = ttk.Frame(box, style="Card.TFrame")
        self.pin_line.grid(row=7, column=0, columnspan=2, sticky="ew")
        self.pin_line.columnconfigure(0, weight=1)
        error = ttk.Label(box, textvariable=problem, style="Card.Error.TLabel", wraplength=self.px(380))
        error.grid(row=8, column=0, columnspan=2, sticky="w")
        error.grid_remove()
        problem.trace_add("write", lambda *_: error.grid() if problem.get() else error.grid_remove())
        self.settings_problem = problem
        self.show_pin()

    def activity_card(self) -> None:
        box = self.card(0, host=self.activity_page)
        box.columnconfigure(0, weight=1)
        ttk = self.ttk
        ttk.Label(box, text=tr("Работа на компьютере"), style="Card.Head.TLabel").grid(
            row=0, column=0, sticky="w", pady=(0, self.px(8)))
        tasks = ttk.Label(box, style="Card.TLabel")
        tasks.grid(row=1, column=0, sticky="w")
        desktop = ttk.Label(box, style="Card.TLabel", wraplength=self.px(380))
        desktop.grid(row=2, column=0, sticky="w", pady=(self.px(8), self.px(4)))
        stop = ttk.Button(box, text=tr("Завершить этот сеанс"), command=self.ctrl.stop_desktop_session)
        stop.grid(row=3, column=0, sticky="w", pady=(0, self.px(8)))
        bar = ttk.Frame(box, style="Card.TFrame")
        bar.grid(row=4, column=0, sticky="ew")
        idle = ttk.Button(bar, command=lambda: self.ctrl.set_quit_when_idle(
            not self.ctrl.activity_status()["quit_when_idle"]))
        idle.grid(row=0, column=0, sticky="w", padx=(0, self.px(6)))
        immediate = ttk.Button(bar, command=self.ask_quit)
        immediate.grid(row=0, column=1, sticky="w")
        self.activity_widgets = tasks, desktop, stop, idle, immediate
        self.show_activity()

    def show_activity(self) -> None:
        if self.activity_widgets is None:
            return
        value = self.ctrl.activity_status()
        tasks, desktop, stop, idle, immediate = self.activity_widgets
        tasks.configure(text=tr("Заданий: {0} · ждут ответа: {1}", value['tasks'], value['waiting']))
        desktop.configure(text=tr("Удалённый рабочий стол подключён") if value["desktop_active"]
                          else tr("Удалённый рабочий стол не подключён"))
        stop.state(["!disabled"] if value["desktop_active"] else ["disabled"])
        idle.configure(text=tr("Отменить выход" if value["quit_when_idle"] else "Выйти после завершения"))
        immediate.configure(text=tr("Выйти сейчас"))

    def desktop_control(self, box, *, row: int, enabled: bool, problem) -> None:
        selected = self.tk.BooleanVar(value=enabled)

        def toggle():
            proposed = selected.get()
            problem.set("")

            def done(_, failed):
                if failed:
                    selected.set(self.ctrl.config().desktop_enabled)
                    problem.set(tr(FAILED))

            self.work(lambda: self.ctrl.set_desktop_enabled(proposed), done)

        area = self.ttk.Frame(box, style="Card.TFrame")
        area.grid(row=row, column=0, columnspan=2, sticky="ew", pady=(0, self.px(6)))
        button = self.ttk.Checkbutton(area, text=tr("Разрешить удалённый рабочий стол"), variable=selected,
                                     command=toggle, style="Card.TCheckbutton")
        button.grid(row=0, column=0, sticky="w")
        self.ttk.Label(area, text=tr("Экран, ввод и буфер. Выбор сохраняется; меняется только здесь."),
                       style="Card.Muted.TLabel", wraplength=self.px(380), justify="left").grid(
            row=1, column=0, sticky="w", pady=(self.px(4), 0))
        self.buttons.append(button)
        if host.MACOS:
            from .desktop_macos import persistent_capture_build, request_permission

            def permit(kind):
                problem.set("")
                try:
                    request_permission(kind)
                except Exception as error:
                    log.warning('разрешения macOS: %s', type(error).__name__)
                    problem.set(tr('Откройте «Конфиденциальность и безопасность» в настройках macOS'))
                self.refresh_permissions()

            self.ttk.Label(area, text=tr("Подтвердите запрос macOS для Studio Agent."
                                         " После выдачи права на запись экрана macOS может попросить перезапуск."),
                           style="Card.Muted.TLabel", wraplength=self.px(380), justify="left").grid(
                row=2, column=0, sticky="w", pady=(self.px(4), 0))
            self.permission_value = self.ttk.Label(area, text=tr('Проверка разрешений macOS…'),
                style='Card.TLabel', justify='left', wraplength=self.px(380))
            self.permission_value.grid(row=3, column=0, sticky='w', pady=(self.px(4), 0))
            actions = self.ttk.Frame(area, style="Card.TFrame")
            actions.grid(row=4, column=0, sticky='w', pady=(self.px(6), 0))
            permissions = [("screen", "Запись экрана…"), ("input", "Универсальный доступ…")]
            if persistent_capture_build():
                permissions.append(("remote", "Удалённый рабочий стол…"))
            for index, (kind, label) in enumerate(permissions):
                permission = self.ttk.Button(actions, text=tr(label), command=lambda k=kind: permit(k))
                permission.grid(row=index // 2, column=index % 2, sticky="w", padx=(0, self.px(6)))
                self.buttons.append(permission)
            self.refresh_permissions()

    def turn_limit_control(self, box, *, row: int, value: int, problem) -> None:
        tk, ttk = self.tk, self.ttk
        area = ttk.Frame(box, style="Card.TFrame")
        area.grid(row=row, column=0, columnspan=2, sticky="ew")
        area.columnconfigure(0, weight=1)
        ttk.Label(area, text=tr("Одновременных заданий"), style="Card.TLabel").grid(row=0, column=0, sticky="w")
        limit = tk.StringVar(value=str(value))
        entry = ttk.Entry(area, textvariable=limit, width=5)
        entry.grid(row=0, column=1, padx=(self.px(8), self.px(8)))

        def save() -> None:
            problem.set("")
            try:
                proposed = int(limit.get())
                if proposed < 1:
                    raise ValueError
            except ValueError:
                problem.set(tr("Число заданий — целое число больше нуля"))
                return

            def done(_, failed) -> None:
                if failed:
                    problem.set(tr(FAILED))
                else:
                    limit.set(str(self.ctrl.config().max_turns))

            self.work(lambda: self.ctrl.set_max_turns(proposed), done)

        button = ttk.Button(area, text=tr("Сохранить"), command=save)
        button.grid(row=0, column=2, sticky="e")
        self.buttons.extend([entry, button])

    def folders_control(self, box, *, row: int, folders: list[str], problem, save: bool = False) -> None:
        """Список разрешённых папок и добавление/удаление; при привязке сохраняется сразу."""
        ttk = self.ttk
        ttk.Label(box, text=tr("Папки проектов"), style="Card.Muted.TLabel").grid(
            row=row, column=0, columnspan=2, sticky="w")
        area = ttk.Frame(box, style="Card.TFrame")
        area.grid(row=row + 1, column=0, columnspan=2, sticky="ew", pady=(self.px(3), self.px(6)))
        area.columnconfigure(0, weight=1)
        if host.MACOS:
            listing = ttk.Combobox(area, state="readonly", width=27)
            listing.grid(row=0, column=0, sticky='ew')
        else:
            viewport = ttk.Frame(area, width=self.px(285), height=self.px(52), style="Card.TFrame")
            viewport.grid(row=0, column=0, sticky="ew")
            viewport.grid_propagate(False)
            viewport.rowconfigure(0, weight=1)
            viewport.columnconfigure(0, weight=1)
            listing = ttk.Treeview(viewport, show="tree", selectmode="browse", height=2, style="Folders.Treeview")
            listing.column("#0", minwidth=self.px(180), width=self.px(285), stretch=False)
            listing.grid(row=0, column=0, sticky="nsew")
            scroll = ttk.Scrollbar(area, orient="vertical", command=listing.yview)
            scroll.grid(row=0, column=1, sticky="ns")
            listing.configure(yscrollcommand=scroll.set)
            horizontal = ttk.Scrollbar(area, orient="horizontal", command=listing.xview)
            horizontal.grid(row=1, column=0, sticky="ew")
            listing.configure(xscrollcommand=horizontal.set)
        bar = ttk.Frame(area, style="Card.TFrame")
        bar.grid(row=0, column=2, rowspan=2, sticky="n", padx=(self.px(6), 0))

        def render() -> None:
            if host.MACOS:
                listing.configure(values=folders)
                if folders:
                    listing.current(len(folders) - 1)
                return
            import tkinter.font as tkfont

            listing.delete(*listing.get_children())
            font = tkfont.nametofont("TkDefaultFont", self.root)
            listing.column("#0", width=max(self.px(285), max((font.measure(p) for p in folders), default=0) + self.px(24)))
            for index, path in enumerate(folders):
                listing.insert("", "end", iid=str(index), text=path)
            if folders:
                listing.selection_set(str(len(folders) - 1))
                listing.see(str(len(folders) - 1))

        def apply(proposed: list[str]) -> None:
            problem.set("")
            if not save:
                folders[:] = proposed
                render()
                return

            def done(found, failed) -> None:
                if failed or found:
                    problem.set("\n".join(found) if found else tr(FAILED))
                    return
                folders[:] = self.ctrl.config().projects_roots
                render()

            self.work(lambda: self.ctrl.set_folders(proposed), done)

        def add() -> None:
            from tkinter import filedialog

            if self.busy:
                return
            chosen = filedialog.askdirectory(parent=self.win, initialdir=folders[-1] if folders else None, mustexist=True)
            if chosen:
                path = os.path.normpath(chosen)
                if os.path.normcase(path) not in {os.path.normcase(p) for p in folders}:
                    apply([*folders, path])

        def remove() -> None:
            if self.busy:
                return
            index = listing.current() if host.MACOS else int(next(iter(listing.selection()), -1))
            if index < 0:
                return
            if len(folders) <= 1:
                problem.set(tr("Нужна хотя бы одна папка проектов"))
                return
            apply(folders[:index] + folders[index + 1:])

        for index, (label, action) in enumerate((("Добавить…", add), ("Убрать", remove))):
            button = ttk.Button(bar, text=tr(label), command=action)
            button.grid(row=index, column=0, sticky="ew", pady=(0, self.px(4)))
            self.buttons.append(button)
        render()

    def show_pin(self) -> None:
        """Строка PIN (`pin_row`) на месте: слова и кнопки."""
        line, ttk = self.pin_line, self.ttk
        if line is None or not line.winfo_exists():
            return
        for child in line.winfo_children():
            child.destroy()
        words, buttons = pin_row(self.pin)
        ttk.Label(line, text=words or "PIN…", style="Card.TLabel", wraplength=self.px(170), justify="left").grid(
            row=0, column=0, sticky="w")
        actions = {"set": lambda: PinDialog(self, tr(BUTTONS["set"])), "change": lambda: PinDialog(self, tr(BUTTONS["change"])),
                   "clear": lambda: confirm(self, tr(CONFIRM_PIN_OFF), tr("Убрать"), self.clear_pin),
                   "unlock": self.unlock_pin}
        for i, key in enumerate(buttons):
            b = ttk.Button(line, text=tr(BUTTONS[key]), command=actions[key])
            b.grid(row=0, column=1 + i, padx=(self.px(8), 0))
            self.buttons.append(b)
        self.sync_buttons()

    def clear_pin(self) -> None:
        self.settings_problem.set("")
        self.work(lambda: self.ctrl.set_pin(None), lambda _, failed: self.after_pin(failed))

    def unlock_pin(self) -> None:
        self.settings_problem.set("")
        self.work(self.ctrl.reset_pin, lambda _, failed: self.after_pin(failed))  # меню трея — `on_pin_changed` ядра

    def after_pin(self, failed: bool) -> None:
        self.refresh_pin()  # строку PIN — заново, ошибку под ней — после: перечитывание её не стирает
        if failed:
            self.settings_problem.set(tr(FAILED))
