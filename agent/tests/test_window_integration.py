"""Настоящий Tk: содержимое остаётся доступно на невысоком экране и при увеличенном DPI."""

from types import SimpleNamespace

import pytest

from studio_agent import store, window


@pytest.fixture(scope="module")
def tk_app():
    """Один интерпретатор Tk, как у приложения; каждый тест получает чистое окно."""
    import tkinter as tk

    root = tk.Tk()
    root.withdraw()
    yield root
    root.destroy()


@pytest.fixture
def tk_root(tk_app):
    scale = tk_app.tk.call("tk", "scaling")
    yield tk_app
    for child in tk_app.winfo_children():
        child.destroy()
    tk_app.update()
    tk_app.tk.call("tk", "scaling", scale)


@pytest.mark.integration
@pytest.mark.parametrize("scale", [1.0, 1.5, 2.0])
@pytest.mark.parametrize("state", ["setup", "online", "offline", "revoked", "replaced"])
@pytest.mark.parametrize("lang", ["ru", "en"])
def test_short_screen_keeps_all_controls_reachable(monkeypatch, request, scale, state, lang, tk_root):
    from studio_agent import i18n

    monkeypatch.setenv("STUDIO_AGENT_LANG", lang)  # английские подписи другой длины — окно тоже должно уложиться
    i18n.language.cache_clear()
    request.addfinalizer(i18n.language.cache_clear)
    root = tk_root
    assert all(value > 0 for value in window._work_area(root)[2:])
    root.tk.call("tk", "scaling", scale * 96 / 72)
    cfg = store.Config(projects_root="C:/work/projects", max_turns=8)
    ctrl = SimpleNamespace(state=state, studio_version="0.1.0", config=lambda: cfg, autostart_enabled=lambda: False,
                           backend_status=lambda: {}, studio_status=lambda: {"state": "offline"},
                           login="owner", pin_status=lambda: "set",
                           activity_status=lambda: {"tasks": 0, "waiting": 0, "desktop_active": False,
                                                    "quit_when_idle": False},
                           stop_desktop_session=lambda: None, set_quit_when_idle=lambda enabled: None,
                           request_quit=lambda: None)
    monkeypatch.setattr(window.MainWindow, "lift", lambda self: None)
    monkeypatch.setattr(window.MainWindow, "work", lambda *args, **kwargs: None)
    # Подмена только границ монитора: настоящую геометрию и прокрутку рассчитывает Tk.
    monkeypatch.setattr(window, "_work_area", lambda win: (0, 0, 1274, 733), raising=False)
    main = window.MainWindow(root, ctrl)
    main.pin = "set"
    if state != "setup":
        main.show_pin()
    root.update()
    # Обычное окно укладывается в 440 логических пикселей без уменьшения шрифта.
    assert main.body.winfo_reqheight() <= main.px(440)
    assert main.win.winfo_height() <= 733 - main.px(48)
    assert main.viewport.winfo_height() <= 733 - main.px(48)
    main.viewport.yview_moveto(1)
    root.update()
    assert main.body.winfo_rooty() + main.body.winfo_height() <= \
        main.viewport.winfo_rooty() + main.viewport.winfo_height() + 1
    if state != "setup":
        main.sections.select(main.settings_page)
        root.update()
        assert main.pin_line.winfo_rooty() >= main.viewport.winfo_rooty()
        main.viewport.yview_moveto(0)
        main.pin_line.winfo_children()[-1].focus_force()
        main.pin_line.winfo_children()[-1].event_generate("<FocusIn>")
        root.update()
        pin_bottom = main.pin_line.winfo_rooty() + main.pin_line.winfo_height()
        assert pin_bottom <= main.viewport.winfo_rooty() + main.viewport.winfo_height() + 1
    root.update()
    place = main.viewport.yview()
    main.apply_theme("dark")
    main.apply_theme("light")
    root.update()
    # Смена темы перекрашивает на месте: прокрутка не сдвигается. Прежнее `== 1.0` держалось только при одном порядке
    # случаев — строка PIN выше в фокусе прокручивает окно ровно до неё, а не до конца.
    assert main.viewport.yview() == place


@pytest.mark.integration
def test_google_login_in_studio_agents_without_computer_agent(home, monkeypatch, tk_root):
    from studio_agent.app import Controller
    from studio_agent import host

    monkeypatch.setattr(host, 'MACOS', False)
    monkeypatch.setattr(host, 'LINUX', False)
    store.save_config(home, store.Config(projects_root='C:/work/projects'))
    ctrl = Controller(home, autostart=SimpleNamespace(enabled=lambda: False))
    ctrl.state = 'online'
    ctrl._set_backend('antigravity', 'unavailable', reason='login')
    requests = []

    def check_antigravity(*, sign_in, repair):
        requests.append((sign_in, repair))
        ctrl._set_backend('antigravity', 'ready', 8)

    monkeypatch.setattr(ctrl, 'check_antigravity', check_antigravity)
    monkeypatch.setattr(window.MainWindow, 'lift', lambda self: None)
    monkeypatch.setattr(window.MainWindow, 'work', lambda self, fn, done, **kw: done(fn(), False))
    main = window.MainWindow(tk_root, ctrl)
    main.sections.select(main.agents_page)
    tk_root.update()
    assert 'antigravity' not in main.backend_widgets
    assert main.studio_action.master == main.antigravity_action.master
    assert main.antigravity_action.cget('text') == 'Войти через Google'
    assert main.antigravity_action.winfo_ismapped()
    main.antigravity_action.invoke()
    tk_root.update()
    assert requests == [(True, False)]
    assert main.antigravity_note.cget('text') == 'Доступен · моделей: 8'
    assert main.antigravity_action.cget('text') == 'Проверить связь'
    main.antigravity_action.invoke()
    assert requests == [(True, False), (False, False)]
    ctrl._set_backend('antigravity', 'unavailable', reason='missing')
    main.show_backends()
    assert main.antigravity_action.cget('text') == 'Восстановить CLI'
    main.antigravity_action.invoke()
    assert requests == [(True, False), (False, False), (False, True)]


@pytest.mark.integration
def test_programs_window_offers_install_guides_and_updates_a_separate_installation(home, monkeypatch, tk_root):
    from studio_agent.app import Controller

    store.save_config(home, store.Config(projects_root='C:/work/projects'))
    ctrl = Controller(home, autostart=SimpleNamespace(enabled=lambda: False))
    ctrl.state = 'online'
    key = 'b' * 24
    requests = []
    data = {'items': [{'id': 'codex', 'installations': [
        {'installation': 'a' * 24, 'source': 'store', 'version': '26.1123.13983.0', 'used': True, 'installed': True},
        {'installation': key, 'source': 'npm', 'version': '0.163.0', 'installed': True, 'can_update': True}]},
        {'id': 'claude', 'source': 'native', 'version': None, 'installed': False, 'reason': 'not_installed'}],
        'update': {'state': 'idle'}}

    def programs(**kwargs):
        requests.append(kwargs)
        return data

    monkeypatch.setattr(ctrl, 'programs', programs)
    monkeypatch.setattr(window.MainWindow, 'lift', lambda self: None)
    monkeypatch.setattr(window.MainWindow, 'work', lambda self, fn, done, **kwargs: done(fn(), False))
    main = window.MainWindow(tk_root, ctrl)
    main.show_programs()
    tk_root.update()
    panel = main.programs_window
    tree = next(child for child in panel.winfo_children() if child.winfo_class() == 'Treeview')
    assert tree.item('a' * 24, 'values')[-1] == 'Используется мостом'
    assert tree.item('claude', 'values')[1] == 'Не установлено'
    opened = []
    monkeypatch.setattr(window.webbrowser, 'open_new_tab', opened.append)
    tree.selection_set('claude')
    tk_root.update()
    bar = next(child for child in panel.winfo_children() if child.winfo_class() == 'TFrame')
    action = next(child for child in bar.winfo_children() if child.cget('text') == 'Как установить')
    action.invoke()
    assert opened == ['https://code.claude.com/docs/en/overview#get-started']
    assert len(requests) == 1
    tree.selection_set(key)
    tk_root.update()
    update = next(child for child in bar.winfo_children() if child.cget('text') == 'Обновить')
    update.invoke()
    assert requests[-1]['update'] == ('codex', key)


@pytest.mark.integration
@pytest.mark.parametrize('persistent', [False, True])
def test_macos_permission_indicators_refresh_without_requesting_permissions(home, monkeypatch, tk_root, persistent):
    from studio_agent.app import Controller
    from studio_agent import desktop_macos

    store.save_config(home, store.Config(projects_root='C:/work/projects'))
    ctrl = Controller(home, autostart=SimpleNamespace(enabled=lambda: False))
    ctrl.state = 'online'
    grants = {'screen': True, 'input': False, 'session': 'ready'}
    monkeypatch.setattr(window.host, 'MACOS', True)
    monkeypatch.setattr(desktop_macos, 'permission_status', lambda: dict(grants))
    requested = []
    monkeypatch.setattr(desktop_macos, 'persistent_capture_build', lambda: persistent)
    monkeypatch.setattr(desktop_macos, 'request_permission', requested.append)
    monkeypatch.setattr(window.MainWindow, 'lift', lambda self: None)
    monkeypatch.setattr(window.MainWindow, 'work', lambda self, fn, done, **kwargs: done(fn(), False))
    monkeypatch.setattr(window, '_work_area', lambda win: (0, 0, 1024, 768))
    main = window.MainWindow(tk_root, ctrl)
    main.sections.select(main.access_page)
    tk_root.update()
    assert not main.win.bind('<MouseWheel>')
    assert not any(widget.winfo_class() == 'TScrollbar' for widget in main.win.winfo_children())
    assert main.permission_value.winfo_viewable()
    assert 'Запись экрана: Разрешено' in main.permission_value.cget('text')
    assert 'Управление вводом: Нет доступа' in main.permission_value.cget('text')
    grants['input'] = True
    grants['session'] = 'locked'
    main.refresh_permissions()
    assert 'Управление вводом: Разрешено' in main.permission_value.cget('text')
    assert 'Графический сеанс: Экран заблокирован' in main.permission_value.cget('text')
    assert not requested
    remote = [b for b in main.buttons if b.winfo_class() == 'TButton' and b.cget('text') == 'Удалённый рабочий стол…']
    assert bool(remote) == persistent
    if persistent:
        remote[0].invoke()
        assert requested == ['remote']


@pytest.mark.integration
def test_tabs_keyboard_and_theme_keep_settings_and_live_status(home, monkeypatch, tk_root):
    from tkinter import ttk
    from studio_agent.app import Controller

    store.save_config(home, store.Config(projects_root="C:/work/projects", theme="light"))
    ctrl = Controller(home, autostart=SimpleNamespace(enabled=lambda: False))
    ctrl.state = "online"
    ctrl.studio_version = "0.1.0"
    memory = {"available": 4 * 1024 ** 3, "total": 16 * 1024 ** 3}
    monkeypatch.setattr(window.computer_info, "memory_status", lambda: memory)
    root = tk_root
    monkeypatch.setattr(window.MainWindow, "lift", lambda self: None)
    monkeypatch.setattr(window.MainWindow, "work", lambda self, fn, done, **kwargs: done(fn(), False))
    monkeypatch.setattr(window, "_work_area", lambda win: (0, 0, 1024, 600))
    main = window.MainWindow(root, ctrl)
    main.pin = "locked"
    main.show_pin()
    root.update()
    assert main.studio_version_value.cget("text") == "0.1.0"
    assert main.memory_value.cget("text") == "Доступно 4,0 из 16,0 ГБ"
    memory["available"] = 0
    main.refresh_connection_info()
    assert main.memory_value.cget("text") == "Доступно 0,0 из 16,0 ГБ"
    assert [main.sections.tab(tab, "text") for tab in main.sections.tabs()] == [
        "Подключение", "Агенты", "Работа", "Настройки"]
    main.sections.focus_force()
    for page in (main.agents_page, main.activity_page, main.settings_page):
        main.sections.event_generate("<Control-Tab>")
        root.update()
        assert main.sections.select() == str(page)
        if page == main.agents_page:
            ctrl.studio = SimpleNamespace(state="available", info={"allowed": True})
            selected = []
            monkeypatch.setattr(ctrl, "studio_check", lambda install: selected.append(install))
            main.show_studio()
            main.studio_action.invoke()
            assert selected == [True] and main.studio_action.cget("text") == "Установить Studio CLI"
            ctrl.studio.state = "ready"
            ctrl.studio.info = {"warning": "network"}
            main.show_studio()
            assert "Предупреждение" in main.studio_note.cget("text")
            main.studio_action.invoke()
            assert selected == [True, False]
            ctrl.studio.info = {"model": "demo", "context": 1048576}
            main.show_studio()
            root.update()
            assert "demo" in main.studio_note.cget("text") and "1 048 576" in main.studio_note.cget("text")
            assert main.studio_note.winfo_ismapped()
            assert all(label.winfo_ismapped() for _, _, label in main.backend_widgets.values())
    limit = next(widget for widget in main.buttons if isinstance(widget, ttk.Entry))
    limit.delete(0, "end")
    limit.insert(0, "11")
    for label, choice in (("Тёмная", "dark"), ("Светлая", "light")):
        radio = next(widget for widget in main.buttons if isinstance(widget, ttk.Radiobutton)
                     and widget.cget("text") == label)
        radio.invoke()
        root.update()
        assert store.load_config(home).theme == choice
        assert main.sections.select() == str(main.settings_page)
        assert limit.get() == "11"
    main.on_state("offline")
    assert main.studio_version_value.cget("text") == "Нет связи"
    main.show_login("new-owner")
    assert main.sections.select() == str(main.settings_page)
    assert main.card_widgets[2].cget("text") == window.STATUS["offline"][0]
    assert main.login_value.cget("text") == "new-owner"
    limit.delete(0, "end")
    limit.insert(0, "0")
    save = next(widget for widget in limit.master.winfo_children() if isinstance(widget, ttk.Button))
    save.invoke()
    root.update()
    assert main.settings_problem.get() == "Число заданий — целое число больше нуля"
    limit.delete(0, "end")
    limit.insert(0, "11")
    save.invoke()
    root.update()
    assert store.load_config(home).max_turns == 11 and not main.settings_problem.get()
    assert main.win.winfo_height() <= 600 - main.px(48)
    main.sections.event_generate("<Control-Shift-Tab>")
    root.update()
    assert main.sections.select() == str(main.activity_page)


@pytest.mark.integration
@pytest.mark.parametrize('macos', [False, True])
def test_local_desktop_checkbox_persists_without_restarting_or_contacting_studio(home, monkeypatch, tk_root, macos):
    from tkinter import ttk
    from studio_agent.app import Controller

    monkeypatch.setattr(window.host, 'MACOS', macos)

    store.save_config(home, store.Config(projects_root='C:/work/projects'))
    ctrl = Controller(home, autostart=SimpleNamespace(enabled=lambda: False))
    ctrl.state = 'online'
    root = tk_root
    monkeypatch.setattr(window.MainWindow, 'lift', lambda self: None)
    monkeypatch.setattr(window.MainWindow, 'work', lambda self, fn, done, **kwargs: done(fn(), False))

    def checkbox(main):
        return next(widget for widget in main.buttons if isinstance(widget, ttk.Checkbutton)
                    and widget.cget('text') == 'Разрешить удалённый рабочий стол')

    main = window.MainWindow(root, ctrl)
    root.update()
    assert not checkbox(main).instate(['selected'])
    checkbox(main).invoke()
    root.update()
    assert store.load_config(home).desktop_enabled is True
    main.close()
    another = Controller(home, autostart=SimpleNamespace(enabled=lambda: False))
    another.state = 'online'
    restarted = window.MainWindow(root, another)
    root.update()
    assert checkbox(restarted).instate(['selected'])
    restarted.ctrl.set_desktop_enabled(False)
    assert not store.load_config(home).desktop_enabled
    assert ctrl.agent is None and ctrl._link is None


@pytest.mark.integration
def test_local_activity_buttons_stop_only_desktop_and_wait_for_work_before_exit(home, monkeypatch, tk_root):
    from studio_agent.app import Controller

    store.save_config(home, store.Config(projects_root='C:/work/projects', desktop_enabled=True))
    ctrl = Controller(home, autostart=SimpleNamespace(enabled=lambda: False))
    ctrl.state = 'online'
    desktop = {"active": True, "enabled": True}
    ctrl.agent = SimpleNamespace(desktop=SimpleNamespace(status=lambda: dict(desktop),
        revoke=lambda: desktop.update(active=False)), software=SimpleNamespace(busy=False),
        mirror_active=False, restart_blocking_requests=0)
    work = {"task": True}
    ctrl.codex = SimpleNamespace(live=lambda: dict(work))
    exits = []
    ctrl.on_idle_quit = lambda: exits.append(True)
    ctrl._refresh_activity()
    root = tk_root
    monkeypatch.setattr(window.MainWindow, 'lift', lambda self: None)
    monkeypatch.setattr(window.MainWindow, 'work', lambda self, fn, done, **kwargs: done(fn(), False))
    main = window.MainWindow(root, ctrl)
    root.update()
    tasks, label, stop, idle, immediate = main.activity_widgets
    assert tasks.cget('text') == 'Заданий: 1 · ждут ответа: 1'
    assert label.cget('text') == 'Удалённый рабочий стол подключён'
    stop.invoke()
    ctrl._refresh_activity()
    main.show_activity()
    root.update()
    assert not desktop['active'] and ctrl.config().desktop_enabled
    assert stop.instate(['disabled']) and label.cget('text').endswith('не подключён')
    idle.invoke()
    main.show_activity()
    assert not exits and idle.cget('text') == 'Отменить выход'
    idle.invoke()
    work.clear()
    ctrl._refresh_activity()
    main.show_activity()
    assert not exits
    idle.invoke()
    assert exits == [True]
    immediate.invoke()
    assert exits == [True, True]


def _widgets(widget):
    for child in widget.winfo_children():
        yield child
        yield from _widgets(child)


@pytest.mark.integration
@pytest.mark.parametrize("folder, pin2, error", [(False, "2468", "Папки нет"), (True, "1357", "PIN не совпадает")])
def test_login_form_keeps_password_and_pin_until_local_checks_pass(home, monkeypatch, tk_root, tmp_path,
                                                                   folder, pin2, error):
    """«Подключить» с ошибкой формы (нет папки, PIN не совпал) не стирает пароль и PIN и не зовёт привязку."""
    from tkinter import ttk

    cfg = store.Config(projects_roots=[str(tmp_path)] if folder else [])
    started = []  # привязка (`apply_setup` в потоке) — только после локальной проверки
    ctrl = SimpleNamespace(state="setup", studio_version=None, config=lambda: cfg, backend_status=lambda: {},
                           login="")
    monkeypatch.setattr(window.MainWindow, "lift", lambda self: None)
    monkeypatch.setattr(window.MainWindow, "work", lambda self, fn, done, **kwargs: started.append(fn))
    main = window.MainWindow(tk_root, ctrl)
    tk_root.update()
    entries = [w for w in _widgets(main.win) if isinstance(w, ttk.Entry)]
    secrets = [w for w in entries if w.cget("show")]
    login = next(w for w in entries if not w.cget("show") and not w.get())  # адрес и имя уже заполнены
    login.insert(0, "owner")
    for entry, value in zip(secrets, ("пароль", "2468", pin2)):
        entry.insert(0, value)
    go = next(w for w in _widgets(main.win) if isinstance(w, ttk.Button) and w.cget("text") == "Подключить")
    go.invoke()
    tk_root.update()
    assert started == [] and [w.get() for w in secrets] == ["пароль", "2468", pin2]
    assert any(isinstance(w, ttk.Label) and w.cget("text") == error for w in _widgets(main.win))
    assert go.instate(["!disabled"])
    if folder:
        secrets[2].delete(0, "end")
        secrets[2].insert(0, "2468")
        go.invoke()   # всё верно — привязка уходит в поток, секреты из полей стёрты
        tk_root.update()
        assert len(started) == 1 and [w.get() for w in secrets] == ["", "", ""]
