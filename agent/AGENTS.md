# Studio Agent

Мост Windows, macOS и Linux держит исходящий WebSocket к Studio. Поддерживает Claude Code, Codex, OpenCode, DeepSeek Harness, Antigravity, Pi и Studio CLI. Отдельного репозитория и remote у моста нет.

- Для установки и переноса откройте [README](README.md), для выбора модуля — [карту пакета](../docs/architecture/agent-bridge.md#карта-пакета).
  В `studio_agent/` находятся `app.py` (Controller), `link.py` (канал), `agent.py` (просьбы и PIN), `turns.py` (SDK).
- Перед изменением канала сопоставьте [протокол v1](../docs/superpowers/specs/2026-10-28-studio-code-bridge-protocol.md), [пределы](../docs/architecture/agent-bridge.md#ограничения-протокола), [сервер](../docs/architecture/agents-server.md) и [FakeMachine](../tests/fake_bridge.py).
  Внесите новое поле `hello` в [таблицу возможностей](../docs/architecture/agent-bridge.md#capability-и-версии-моста). Версию `studio_agent/__init__.py::VERSION` меняйте вместе с `rust/Cargo.toml` и `rust/Cargo.lock`.

## Доступ к машине

- Ключ устройства передавайте только в `Authorization: Bearer`. Пароль вводится в окне или через `getpass`, без argv и сохранения.
  Для ключа и PIN используйте DPAPI пользователя Windows, Fernet с Keychain на macOS, Secret Service или резервный ключ 0600 на Linux.
- [PIN проверяет мост](../docs/architecture/agent-bridge.md#pin-компьютера). Записывайте попытку до scrypt. После пяти неверных PIN разблокировка только на машине.
  Сессии живут в памяти. Проверяйте `req.idle_sec` на каждой просьбе. Срок продлевают только принятые активные просьбы. Переподключение его сохраняет, `restart_link` сбрасывает доступ.
- Проверяйте [права участника](../docs/architecture/project-collaboration.md) на каждую просьбу. Не открывайте ему компьютер и не выдавайте PIN или ключи. Реальный путь файла должен оставаться в проекте.
- Режим разрешений и sandbox меняйте только по явному выбору в Studio. Сохраняйте карточки подтверждения.
  Обычному ходу Claude Code нужен отдельный клиент с `setting_sources=["user", "project", "local"]`. Различайте [ход, фоновое чтение и Studio CLI](../docs/architecture/agent-bridge.md#фоновая-проверка-и-ход-claude-code).
- Сохраняйте соответствия UUID чатов и настройки при обновлении. Файлы DeepSeek Harness пользователя мост только читает. Пробные сессии и наложения храните отдельно.
- Git проекта недоверенный. Используйте `gitinfo.SAFE` и `gitinfo.OFFLINE`, отключайте фильтры, хуки и дозагрузку объектов. Исключение — явное действие владельца `worktree add`.
- Сверяйте [внешние адреса моста](../docs/architecture/agent-bridge.md#внешние-адреса-моста) с `limits.HOSTS`, исключите посторонние перенаправления.
- В `agent.log` допустимы только id, коды, числа и типы исключений. Отбрасывайте stderr Claude Code. Логгер `websockets` на DEBUG раскрывает заголовки, оставляйте уровень не ниже INFO.

## Реализация и сборка

- Отправляйте `json.dumps(frame, ensure_ascii=True, allow_nan=False)` из-за одиночных суррогатов в именах Windows. Файлы, scrypt, SDK и Git выносите в `asyncio.to_thread`, чтобы не задерживать пинги.
- Используйте `host.private_dir`, `host.new_dir`, `host.temporary_dir`. На Windows режим 0700 после повышения прав может лишить обычный сеанс доступа.
- Автозапуск Windows — HKCU Run и ярлык, планировщик задач не трогайте. В тестах только временная APPDATA и тестовый ключ реестра.
- На macOS используйте [LaunchAgent и автономный PKG](../docs/architecture/agent-macos.md), на Linux — [пользовательский systemd и XDG-портал](README.md#linux).
  Автообновление через `updater.py` дожидается всех Runner и просит штатный выход GUI до переключения копий.
- Комментарии, докстринги и исходные тексты пишите по-русски. Сохраняйте формулировки [плана](../docs/superpowers/plans/2026-10-28-studio-agent-bridge.md) и `errors.py`.
  Подписи окна, трея и консоли переводите через `i18n.tr` и `i18n.EN`. Отказы `Refused` и журнал не переводите.
- `.py` — UTF-8 без BOM, LF. `.ps1` — UTF-8 с BOM, CRLF. В [.gitattributes](.gitattributes) сохраняйте `export-ignore` и последнее правило CRLF для `.cmd`.
  [Сборщик](../docs/architecture/deploy-docker.md#сборка-комплекта-моста) получает ZIP из `HEAD:agent`.

## Проверка

Команды выполняйте из `agent/` в своей среде. Зависимости моста не ставьте в корневую `.venv`.

- Подготовка — `py -3.14 -m venv .venv`, затем `.venv/Scripts/python -m pip install -r requirements-dev.txt`.
- До запуска и тестов соберите ядро — `.venv/Scripts/python rust/build.py`. Проверьте `cargo fmt --manifest-path rust/Cargo.toml --check`, `cargo clippy --manifest-path rust/Cargo.toml --all-targets --locked -- -D warnings` и `cargo test --manifest-path rust/Cargo.toml --release --locked --lib`. Проверки ядра — `.venv/Scripts/python -m pytest -q tests/test_native.py`.
- Уже привязанный мост без трея — `.venv/Scripts/python -m studio_agent run --console`.
- Быстрый набор — `.venv/Scripts/python -m pytest -q` (один процесс, 60 с). Точечно — `.venv/Scripts/python -m pytest -q tests/test_agent.py`.
  Используйте фикстуру `home`, `fake_studio.py`, `fake_sdk.py`, подставные `now` и `sleep`.
- Интеграции — `.venv/Scripts/python -m pytest -q -m integration` (Git, реестр, PowerShell, установка, окно). После изменений протокола и модулей проверьте также `tests/test_docs.py` из корня Studio.
- [Живые пробы](../docs/architecture/agent-testing.md#живые-пробы) расходуют квоту. Выбирайте разрешённый файл, например `.venv/Scripts/python -m pytest tests/test_deepseek_live.py -q -m manual --durations=5`.
  Общий запуск `-m manual` включает Claude Code и сейчас приостановлен.
