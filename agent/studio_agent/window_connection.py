"""Вход, подключение и программы в окне моста."""
import socket
import webbrowser
from . import antigravity_cli, computer_info, enroll, host, setup, software, studio_install
from .i18n import tr
from .window_dialogs import confirm
from .window_fields import (
    BACKENDS, CONFIRM_OFF, DASH, FAILED, MAIN_BUTTONS, NOTE_PASSWORD, backend_row, card_of, check_rows,
    host_of, memory_row, permission_rows, view_of,
)


class ConnectionTab:
    def login_view(self) -> None:
        tk, ttk = self.tk, self.ttk
        cfg = self.ctrl.config()
        row = 1
        if self.notice:
            ttk.Label(self.body, text=self.notice, style="Error.TLabel", wraplength=self.px(380)).grid(
                row=row, column=0, sticky="w", pady=(0, self.px(12)))
            row += 1
        box = self.card(row)
        box.columnconfigure(1, weight=1)
        url = tk.StringVar(value=cfg.url)
        login, password = tk.StringVar(), tk.StringVar()
        email_code = tk.StringVar()
        name = tk.StringVar(value=cfg.name or socket.gethostname())
        folders = list(cfg.projects_roots)
        pin, pin2 = tk.StringVar(), tk.StringVar()
        auto = tk.BooleanVar(value=cfg.autostart)
        errors = tk.StringVar()
        gap = self.px(6)
        r = 0

        def field(label: str, var, *, secret: bool = False):
            ttk.Label(box, text=label, style="Card.TLabel").grid(row=r, column=0, sticky="w", padx=(0, gap))
            entry = ttk.Entry(box, textvariable=var, width=30, show="•" if secret else "")
            entry.grid(row=r, column=1, sticky="ew", pady=(0, gap))
            return entry

        field(tr("Адрес студии"), url)
        r += 1
        first = field(tr("Логин или email"), login)
        r += 1
        secret = field(tr("Пароль"), password, secret=True)
        ttk.Label(box, text=tr(NOTE_PASSWORD), style="Card.Muted.TLabel").grid(row=r + 1, column=0, columnspan=2,
                                                                          sticky="w", pady=(0, gap))
        r += 2
        code_entry = field(tr("Код из письма или приложения"), email_code)
        code_widgets = box.grid_slaves(row=r)
        for widget in code_widgets:
            widget.grid_remove()
        r += 1
        field(tr("Имя компьютера"), name)
        r += 1
        self.folders_control(box, row=r, folders=folders, problem=errors)
        r += 2
        pin_box = ttk.Frame(box, style="Card.TFrame")
        pin_box.grid(row=r, column=0, columnspan=2, sticky="ew", pady=(0, gap))
        for column, (label, variable) in enumerate((("PIN (по желанию)", pin), ("Ещё раз", pin2))):
            ttk.Label(pin_box, text=tr(label), style="Card.TLabel").grid(
                row=0, column=column * 2, sticky="w", padx=(0, gap))
            ttk.Entry(pin_box, textvariable=variable, width=8, show="•").grid(
                row=0, column=column * 2 + 1, sticky="ew", padx=(0, gap))
            pin_box.columnconfigure(column * 2 + 1, weight=1)
        r += 1
        ttk.Checkbutton(box, text=tr("Запускать при входе в macOS" if host.MACOS else "Запускать при входе в Windows"), variable=auto, style="Card.TCheckbutton").grid(
            row=r, column=0, columnspan=2, sticky="w")
        foot = ttk.Frame(self.body)
        foot.grid(row=row + 1, column=0, sticky="ew")
        foot.columnconfigure(0, weight=1)
        ttk.Label(foot, textvariable=errors, style="Error.TLabel", wraplength=self.px(260), justify="left").grid(
            row=0, column=0, sticky="w")
        go = ttk.Button(foot, text=tr("Подключить"), style="Accent.TButton")
        go.grid(row=0, column=1, sticky="ne", padx=(self.px(12), 0))

        def submit() -> None:
            if not go.instate(["!disabled"]):
                return
            form = {"url": url.get(), "login": login.get(), "password": password.get(), "name": name.get(),
                    "email_code": email_code.get(),
                    "projects_roots": list(folders), "pin": pin.get(), "pin2": pin2.get(), "no_pin": False,
                    "autostart": auto.get()}
            # Сначала проверка без сети: при опечатке пароль и PIN остаются в полях. Пара логин/пароль — мягко
            # (`enrolled=True`): привязан ли компьютер к этому адресу, знает ядро (`apply_setup`), окно DPAPI не читает.
            found = setup.validate(form, enrolled=True)
            if found:
                errors.set("\n".join(found))
                return
            password.set("")
            pin.set("")
            pin2.set("")
            errors.set("")
            go.state(["disabled"])

            def done(found, failed) -> None:
                if failed or found:
                    if go.winfo_exists():
                        go.state(["!disabled"])
                        errors.set("\n".join(found) if found else tr(FAILED))
                        if found and any(word in (tr(enroll.EMAIL_CODE_REQUIRED), tr(enroll.EMAIL_CODE_INVALID), tr(enroll.TOTP_CODE_REQUIRED),
                                                    tr(enroll.TOTP_CODE_INVALID)) for word in found):
                            for widget in code_widgets:
                                widget.grid()
                            code_entry.focus_set()
                            self.schedule_fit()
                    return
                self.notice = ""
                self.enrolled = True
                self.render()
                self.refresh_pin()

            self.work(lambda: self.ctrl.apply_setup(form), done)

        go.configure(command=submit)
        self.win.bind("<Return>", lambda e: submit() if view_of(self.enrolled) == "login" else None)
        (first if not login.get() else secret).focus_set()

    def link_view(self) -> None:
        ttk = self.ttk
        cfg = self.ctrl.config()
        self.sections = ttk.Notebook(self.body)
        self.sections.grid(row=1, column=0, sticky="ew")
        self.sections.enable_traversal()
        connection = ttk.Frame(self.sections, padding=(0, self.px(6), 0, 0))
        self.agents_page = ttk.Frame(self.sections, padding=(0, self.px(6), 0, 0))
        self.activity_page = ttk.Frame(self.sections, padding=(0, self.px(6), 0, 0))
        self.settings_page = ttk.Frame(self.sections, padding=(0, self.px(6), 0, 0))
        for page, label in ((connection, "Подключение"), (self.agents_page, "Агенты"), (self.activity_page, "Работа"),
                            (self.settings_page, "Настройки")):
            page.columnconfigure(0, weight=1)
            self.sections.add(page, text=tr(label))
        if host.MACOS:
            self.access_page = ttk.Frame(self.sections, padding=(0, self.px(6), 0, 0))
            self.access_page.columnconfigure(0, weight=1)
            self.sections.add(self.access_page, text=tr("Доступ"))
        else:
            self.sections.bind("<<NotebookTabChanged>>", lambda e: self.viewport.yview_moveto(0))
        box = self.card(0, host=connection)
        box.columnconfigure(0, weight=0)
        box.columnconfigure(1, weight=1)
        # Короткий экран: обычное окно укладывается в 440 логических px (test_window_integration) — самопроверка
        # кнопкой в строке состояния, её пункты под ней; строка-подсказка — у главной кнопки, а не отдельной строкой.
        head = ttk.Frame(box, style="Card.TFrame")
        head.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, self.px(5)))
        head.columnconfigure(1, weight=1)
        d = self.px(14)
        dot = self.tk.Canvas(head, width=d, height=d, highlightthickness=0, background=self.c["panel"])
        oval = dot.create_oval(1, 1, d - 1, d - 1)
        dot.grid(row=0, column=0, padx=(0, self.px(10)))
        words = ttk.Label(head, style="Card.Status.TLabel", wraplength=self.px(330), justify="left")
        words.grid(row=0, column=1, sticky="w")
        self.check_control(head, box)
        studio = self.card(0, host=self.agents_page)
        ttk.Label(studio, text=tr("Агенты студии"), style="Card.Head.TLabel").grid(row=0, column=0, sticky="w")
        self.studio_action = ttk.Button(studio, command=self.check_studio)
        self.studio_action.grid(row=0, column=1, rowspan=2, sticky="e")
        ttk.Label(studio, text=f"Studio CLI {studio_install.CLI}", style="Card.TLabel").grid(row=1, column=0, sticky="w")
        self.studio_note = ttk.Label(studio, style="Card.Muted.TLabel", wraplength=self.px(395), justify="left")
        self.studio_note.grid(row=2, column=0, columnspan=2, sticky="w", pady=(self.px(4), 0))
        self.studio_busy = False
        self.show_studio()
        if not host.MACOS and not host.LINUX:
            ttk.Label(studio, text=f"Antigravity CLI {antigravity_cli.VERSION}", style="Card.TLabel").grid(
                row=3, column=0, sticky="w", pady=(self.px(4), 0))
            self.antigravity_action = ttk.Button(studio, command=self.check_antigravity)
            self.antigravity_action.grid(row=3, column=1, sticky="e", pady=(self.px(4), 0))
            self.antigravity_note = ttk.Label(studio, style="Card.Muted.TLabel", wraplength=self.px(395))
            self.antigravity_note.grid(row=4, column=0, columnspan=2, sticky="w")
        local = self.card(1, host=self.agents_page)
        ttk.Label(local, text=tr("Агенты компьютера"), style="Card.Head.TLabel").grid(row=0, column=0, sticky="w")
        self.programs_button = ttk.Button(local, text=tr("Программы"), command=self.show_programs)
        self.programs_button.grid(row=0, column=1, sticky="e", padx=(self.px(6), 0))
        helpers = ttk.Frame(local, style="Card.TFrame")
        helpers.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(self.px(5), 0))
        helpers.columnconfigure(1, weight=1)
        for row, (key, label) in enumerate(BACKENDS):
            ttk.Label(helpers, text=label, style="Card.TLabel").grid(row=row, column=0, sticky="w")
            line = ttk.Frame(helpers, style="Card.TFrame")
            line.grid(row=row, column=1, sticky="e", padx=(self.px(20), 0))
            size = self.px(8)
            light = self.tk.Canvas(line, width=size, height=size, highlightthickness=0, background=self.c["panel"])
            point = light.create_oval(0, 0, size - 1, size - 1)
            light.grid(row=0, column=0, padx=(0, self.px(8)))
            value = ttk.Label(line, style="Card.TLabel")
            value.grid(row=0, column=1, sticky="e")
            self.backend_widgets[key] = (light, point, value)
        self.show_backends()
        login = self.ctrl.login
        for i, (label, value) in enumerate((("Студия", host_of(cfg.url)), ("Вход", login or DASH),
                                            ("Компьютер", cfg.name or DASH), ("Версия Studio", DASH),
                                            ("Оперативная память", DASH)), start=3):
            ttk.Label(box, text=tr(label), style="Card.Muted.TLabel").grid(row=i, column=0, sticky="w",
                                                                       padx=(0, self.px(16)))
            shown = ttk.Label(box, text=value, style="Card.TLabel", wraplength=self.px(280), justify="left")
            shown.grid(row=i, column=1, sticky="w")
            if label == "Вход":
                self.login_value = shown
            elif label == "Версия Studio":
                self.studio_version_value = shown
            elif label == "Оперативная память":
                self.memory_value = shown
        bar = ttk.Frame(box, style="Card.TFrame")
        bar.grid(row=8, column=0, columnspan=2, sticky="ew", pady=(self.px(5), 0))
        bar.columnconfigure(0, weight=1)
        notes = ttk.Frame(bar, style="Card.TFrame")
        notes.grid(row=0, column=0, sticky="w", padx=(0, self.px(12)))
        hint = ttk.Label(notes, style="Card.Muted.TLabel", wraplength=self.px(250), justify="left")
        hint.grid(row=0, column=0, sticky="w")
        self.card_problem = self.tk.StringVar()
        problem = ttk.Label(notes, textvariable=self.card_problem, style="Card.Error.TLabel", wraplength=self.px(250))
        problem.grid(row=1, column=0, sticky="w")
        problem.grid_remove()
        self.card_problem.trace_add("write", lambda *_: problem.grid() if self.card_problem.get() else problem.grid_remove())
        main = ttk.Button(bar)
        main.grid(row=0, column=1, sticky="e")
        self.buttons.append(main)
        self.card_widgets = (dot, oval, words, hint, main)
        self.show_card()
        self.activity_card()
        self.settings_card(cfg)
        self.sync_buttons()
        self.win.bind("<Return>", lambda e: None)

    def check_control(self, head, box) -> None:
        """Самопроверка по кнопке строки состояния (`Controller.self_check`, в потоке): пункты — под строкой,
        «подпись — слова» цветом состояния; до первой проверки места не занимают."""
        ttk = self.ttk
        button = ttk.Button(head, text=tr("Самопроверка"))
        button.grid(row=0, column=2, sticky="e", padx=(self.px(12), 0))
        rows = ttk.Frame(box, style="Card.TFrame")
        rows.columnconfigure(1, weight=1)

        def done(data, failed) -> None:
            if not rows.winfo_exists():
                return
            button.state(["!disabled"])
            for child in rows.winfo_children():
                child.destroy()
            rows.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(0, self.px(8)))
            for r, (label, words, token) in enumerate(check_rows(None if failed else data)):
                ttk.Label(rows, text=label, style="Card.Muted.TLabel").grid(
                    row=r, column=0, sticky="nw", padx=(0, self.px(16)), pady=self.px(1))
                ttk.Label(rows, text=words, style="Card.TLabel", foreground=self.c[token], wraplength=self.px(260),
                          justify="left").grid(row=r, column=1, sticky="w", pady=self.px(1))
            self.schedule_fit()

        def run() -> None:
            button.state(["disabled"])
            self.work(self.ctrl.self_check, done, hold=False)

        button.configure(command=run)

    def show_card(self) -> None:
        """Карточка состояния на месте (`card_of`): точка, слова, строка у кнопки, кнопка; прочее окна не трогается."""
        if self.card_widgets is None:
            return
        dot, oval, words, hint, main = self.card_widgets
        text, token, under, kind = card_of(self.state)
        dot.itemconfigure(oval, fill=self.c[token], outline=self.c[token])
        words.configure(text=text)
        hint.configure(text=under)
        if under:
            hint.grid()
        else:
            hint.grid_remove()
        label, style = MAIN_BUTTONS[kind]
        main.configure(text=tr(label), style=style, command=lambda: self.main_action(kind))
        version = self.ctrl.studio_version if self.state == "online" else None
        self.studio_version_value.configure(text=version or tr("Неизвестна" if self.state == "online" else "Нет связи"))

    def refresh_connection_info(self) -> None:
        """Сведения и права раз в пять секунд, пока окно открыто; без запроса разрешений."""
        if not self.alive():
            return
        if self.enrolled:
            self.memory_value.configure(text=memory_row(computer_info.memory_status()))
            self.show_studio()
        if host.MACOS:
            self.refresh_permissions()
        self.root.after(5000, self.refresh_connection_info)

    def refresh_permissions(self) -> None:
        label = self.permission_value
        if not self.alive() or label is None or not label.winfo_exists() or self._permission_check:
            return
        from .desktop_macos import permission_status

        self._permission_check = True
        def done(value, failed):
            self._permission_check = False
            label = self.permission_value
            if label is not None and label.winfo_exists():
                label.configure(text=permission_rows(value) if not failed else tr('Не удалось проверить разрешения macOS'))
                self.schedule_fit()
        self.work(permission_status, done, hold=False)

    def show_login(self, login: str) -> None:
        if self.login_value is not None and self.login_value.winfo_exists():
            self.login_value.configure(text=login or DASH)

    def show_studio(self) -> None:
        if self.studio_busy:
            return
        data = self.ctrl.studio_status()
        state = data["state"]
        label = {"warning": "Повторить проверку", "ready": "Проверить связь", "denied": "Проверить доступ",
                 "outdated": "Обновить", "error": "Повторить установку"}.get(state, "Установить Studio CLI")
        self.studio_note.configure(text=studio_install.describe(data),
                                   foreground=self.c["warn" if state in ("warning", "error", "disconnected") else
                                                     "ok" if state == "ready" else "muted"])
        if state in ("installing", "offline", "checking", "disconnected"):
            self.studio_action.grid_remove()
        else:
            self.studio_action.configure(text=tr(label))
            self.studio_action.grid()

    def check_studio(self) -> None:
        install = self.ctrl.studio_status()["state"] in ("available", "outdated", "error")
        self.studio_busy = True
        self.studio_action.state(["disabled"])
        self.studio_note.configure(text=tr("Проверяю доступ…" if install else "Проверяю связь…"))

        def done(_, failed):
            self.studio_busy = False
            if self.enrolled and self.studio_action.winfo_exists():
                self.studio_action.state(["!disabled"])
                self.show_studio()
                if failed:
                    self.studio_note.configure(text=tr("Не удалось проверить доступ"), foreground=self.c["warn"])

        self.work(lambda: self.ctrl.studio_check(install), done, hold=False)

    def show_antigravity(self, data):
        state = data.get("status", "checking")
        reason = data.get("reason")
        if state == "ready":
            words, token = backend_row(data)
        elif state == "unavailable":
            words = tr({"missing": "Требуется восстановить CLI с сервера Студии.",
                        "install_failed": "Не удалось восстановить CLI с сервера Студии.",
                        "login": "Вход не выполнен. Подпись Google недействительна.",
                        "login_failed": "Вход не завершён. Повторите попытку."}.get(reason, "Не удалось получить модели"))
            token = "warn"
        else:
            words = tr({"installing": "Загружаю Antigravity CLI…", "authorizing": "Завершите вход в браузере"}.get(
                state, "Проверка…"))
            token = "muted"
        self.antigravity_note.configure(text=words, foreground=self.c[token])
        action = "Войти через Google"
        if reason in ("missing", "install_failed"):
            action = "Восстановить CLI"
        elif state == "ready" or reason == "check":
            action = "Проверить связь"
        self.antigravity_action.configure(text=tr(action))
        self.antigravity_action.state(["!disabled"] if state in ("ready", "unavailable") else ["disabled"])

    def check_antigravity(self):
        data = self.ctrl.backend_status().get("antigravity", {})
        reason = data.get("reason")
        repair = reason in ("missing", "install_failed")
        sign_in = data.get("status") == "unavailable" and reason in ("login", "login_failed")
        self.antigravity_action.state(["disabled"])

        def done(_, failed):
            if self.enrolled and self.antigravity_action.winfo_exists():
                self.show_backends()
                if failed:
                    self.antigravity_note.configure(text=tr("Не удалось проверить доступ"), foreground=self.c["warn"])

        self.work(lambda: self.ctrl.check_antigravity(sign_in=sign_in, repair=repair), done, hold=False)

    def show_backends(self) -> None:
        status = self.ctrl.backend_status()
        action = getattr(self, "antigravity_action", None)
        if action is not None and action.winfo_exists():
            self.show_antigravity(status.get("antigravity", {}))
        for key, (dot, oval, label) in self.backend_widgets.items():
            words, token = backend_row(status.get(key))
            dot.itemconfigure(oval, fill=self.c[token], outline=self.c[token])
            label.configure(text=words, foreground=self.c[token])
        programs = getattr(self, "programs_button", None)
        if programs is not None and programs.winfo_exists():
            no_backends = all(status.get(key, {}).get("status") == "unavailable" for key, _ in BACKENDS)
            programs.configure(text=tr("Установить помощника" if no_backends else "Программы"))

    def show_programs(self) -> None:
        programs = getattr(self, "programs_window", None)
        if programs is not None and programs.winfo_exists():
            programs.lift()
            return
        programs = self.programs_window = self.tk.Toplevel(self.win)
        programs.title(tr("Программы"))
        programs.transient(self.win)
        programs.columnconfigure(0, weight=1)
        programs.rowconfigure(0, weight=1)
        ttk = self.ttk
        tree = ttk.Treeview(programs, columns=("source", "version", "used"), show="tree headings", selectmode="browse")
        for column, title, size in (("#0", "Программа", 150), ("source", "Источник", 170),
                                    ("version", "Версия", 115), ("used", "Состояние", 180)):
            tree.heading(column, text=tr(title))
            tree.column(column, width=self.px(size), minwidth=self.px(75))
        tree.grid(row=0, column=0, sticky="nsew", padx=(self.px(8), 0), pady=self.px(8))
        scroll = ttk.Scrollbar(programs, orient="vertical", command=tree.yview)
        scroll.grid(row=0, column=1, sticky="ns", pady=self.px(8))
        tree.configure(yscrollcommand=scroll.set)
        location = ttk.Label(programs, wraplength=self.px(570))
        location.grid(row=1, column=0, sticky="w", padx=self.px(8))
        status = ttk.Label(programs, text=tr("Проверяю версии программ…"), wraplength=self.px(425))
        status.grid(row=2, column=0, sticky="w", padx=self.px(8))
        buttons = ttk.Frame(programs)
        buttons.grid(row=3, column=0, sticky="e", padx=self.px(8), pady=self.px(8))
        names = {**dict(BACKENDS), 'vscode': 'Visual Studio Code', 'vscode-insiders': 'VS Code Insiders'}
        sources = {'vscode': 'Расширение VS Code', 'vscode_insiders': 'Расширение VS Code Insiders',
                   'desktop': 'Приложение Desktop', 'store': 'Desktop из Microsoft Store', 'npm': 'npm',
                   'python': 'Python', 'winget': 'WinGet', 'homebrew': 'Homebrew', 'native': 'Отдельный CLI'}
        states = {'waiting': 'Ожидает завершения заданий', 'updating': 'Устанавливаю обновление…',
                  'done': 'Версия проверена', 'error': 'Обновление не удалось', 'cancelled': 'Обновление отменено'}
        failures = {'license': 'WinGet не запускается: недоступна лицензия App Installer',
                    'files_in_use': 'Файлы программы заняты другим процессом',
                    'access_denied': 'Установщику отказано в доступе',
                    'verification': 'Установленную версию не удалось подтвердить'}
        available, locations, guides = {}, {}, {}
        busy = False

        def selection(*_):
            selected = next(iter(tree.selection()), None)
            update.configure(text=tr('Как установить' if selected in guides else 'Обновить'))
            update.state(['!disabled'] if not busy and (selected in available or selected in guides) else ['disabled'])
            location.configure(text=locations.get(selected, ''))

        def action():
            selected = next(iter(tree.selection()), None)
            if selected in guides:
                webbrowser.open_new_tab(guides[selected])
            elif selected in available:
                load(selected=available[selected])

        def show(data, failed):
            nonlocal busy
            if not programs.winfo_exists():
                return
            busy = bool(data and data['update']['state'] in ('waiting', 'updating'))
            refresh.state(['disabled'] if busy else ['!disabled'])
            if failed or not data:
                status.configure(text=tr('Не удалось проверить программы'))
                selection()
                return
            state = data['update']['state']
            details = data['update'].get('details', [])
            result = next((row for row in details if row['state'] == 'error'), details[-1] if details else {})
            message = failures.get(result.get('reason'), states.get(state, ''))
            if result.get('state') == 'current' and state == 'done':
                message = 'Установлена актуальная версия'
            elif result.get('state') == 'pending' and state == 'done':
                message = 'Установщик завершился, версия пока не изменилась'
            if result.get('state') == 'error' and type(result.get('code')) is int:
                status.configure(text=f"{tr(message)} (0x{result['code']:08X})")
            else:
                status.configure(text=tr(message))
            chosen = tree.selection()
            tree.delete(*tree.get_children())
            available.clear()
            locations.clear()
            guides.clear()
            for item in data['items']:
                variants = item.get('installations') or [item]
                for variant in variants:
                    key = variant.get('installation') or item['id']
                    locations[key] = variant.get('path', '')
                    reason = variant.get('reason')
                    detail = failures.get(reason, 'Обновите программу на компьютере' if reason == 'manual' else '')
                    if variant.get('used'):
                        detail = ' · '.join(word for word in (tr('Используется мостом'), tr(detail)) if word)
                    else:
                        detail = tr(detail)
                    if variant.get('can_update'):
                        available[key] = (item['id'], variant.get('installation'))
                    if reason == 'not_installed' and item['id'] in software.INSTALL_GUIDES:
                        guides[key] = software.INSTALL_GUIDES[item['id']]
                    tree.insert('', 'end', iid=key, text=names[item['id']], values=(tr(sources.get(variant['source'], '')),
                        variant['version'] or (tr('Неизвестна') if variant['installed'] else tr('Не установлено')), detail))
            if chosen and tree.exists(chosen[0]):
                tree.selection_set(chosen[0])
            selection()
            if busy:
                programs.after(2000, load)

        def load(force=False, selected=None):
            nonlocal busy
            if not programs.winfo_exists():
                return
            busy = True
            refresh.state(['disabled'])
            selection()
            self.work(lambda: self.ctrl.programs(refresh=force, update=selected), show, hold=False)

        refresh = ttk.Button(buttons, text=tr('Проверить версии'), command=lambda: load(True))
        refresh.pack(side='left')
        update = ttk.Button(buttons, text=tr('Обновить'), command=action)
        update.pack(side='left', padx=self.px(6))
        ttk.Button(buttons, text=tr('Закрыть'), command=programs.destroy).pack(side='left')
        tree.bind('<<TreeviewSelect>>', selection)
        load()

    def main_action(self, kind: str) -> None:
        if self.busy:
            return
        self.card_problem.set("")
        if kind == "reconnect":  # канал заберёт этот мост, другой получит 4409; ключ и PIN не трогаются
            self.ctrl.restart_link()
        elif kind == "relogin":
            self.unenroll(ask_studio=False)
        else:
            confirm(self, tr(CONFIRM_OFF), tr("Отключить"), lambda: self.unenroll(ask_studio=True))

    def unenroll(self, *, ask_studio: bool) -> None:
        def done(result, failed) -> None:
            if failed:
                self.card_problem.set(tr(FAILED))
                return
            erased, words = result
            self.notice = words  # не стёрто, а ключа уже нет — ядро даст `setup`: слова над формой входа
            if not erased:
                self.card_problem.set(words)
                return
            self.enrolled = False
            self.pin = None
            self.render()

        self.work(lambda: self.ctrl.unenroll(ask_studio=ask_studio), done)
