# Проверки Studio Agent

Читайте перед изменением моста и перед ручными прогонами. Для общих параметров, `STUDIO_TESTS_STRICT=1` и изоляции процессов см. [проверки Studio](testing.md).

## Локальные команды

Контракт — `local-config/cron/project-registry.json::studio.tests` (набор `agent`, `cwd: agent` относительно корня
studio). Команды ниже — из `agent/`, с отдельной средой для моста; среда сервера в корне не меняется.

    py -3.14 -m venv .venv
    .venv/Scripts/python -m pip install -r requirements-dev.txt
    .venv/Scripts/python rust/build.py
    .venv/Scripts/python -m pytest -q                       # быстрый набор, ≤ 60 с
    .venv/Scripts/python -m pytest -q -m integration        # настоящий git, реестр, PowerShell, установка
    .venv/Scripts/python -m pytest -q -m manual             # все живые пробы, тратят квоты

Ядро требует Rust stable и компоновщик под текущую систему. На Linux и macOS замените `.venv/Scripts/python`
на `.venv/bin/python`. После изменения Rust собирайте ядро заново. Локальная библиотека находится в
`studio_agent/_native` вне Git. Она нужна и для запуска из исходников, и для тестов.
В [матрице доступа](../../agent/tests/access_matrix.json) операции сгруппированы по ожидаемым ответам.
Для каждого варианта запроса проверяются закрытая сессия, открытая сессия, выход и перезапуск.
При изменении прав сверяйте ответы с протоколом. Проверяйте версию и загрузку
модуля на машине командой `.venv/Scripts/python -c "from studio_agent.native import core; print(core.VERSION)"`.
При несовпадении версии локальной библиотеки и адаптеров pytest до сбора тестов покажет путь к библиотеке и команду сборки из `agent/`.

В Windows локальный сборщик сначала ищет Cargo в `PATH`. Если его там нет, он проверяет
[кэш комплекта](../publication.md#рабочая-станция-выкладки) `.cache/studio-agent-toolchain`, затем
прежний `.cache/bridge-tools` в корне Studio. Из LLVM MinGW нужен только `llvm-dlltool.exe`.
Сборщик передаёт его полный путь PyO3 и rustc. Если добавить весь каталог LLVM в `PATH`,
его `gcc.exe` может подменить компоновщик Rust при сборке зависимостей.
После смены версии запустите из `agent/` сборку и проверку паритета в новых процессах.

    .venv/Scripts/python rust/build.py
    .venv/Scripts/python -m pytest -q tests/test_native.py

Для проверки установщика Windows задайте `STUDIO_TEST_WINDOWS_PAYLOAD` путём к подготовленной папке
`desktop` и выполните `.venv/Scripts/python -m pytest -q -m integration tests/test_windows_setup.py`.
Тест собирает отдельный EXE с временными каталогом, ключом Run и мьютексом. Он устанавливает и обновляет
мост, проверяет отказ при занятом мьютексе и удаление с сохранением данных. На каждый запуск
Inno Setup отводится 180 секунд, на сценарий со сборкой и пятью запусками — 30 минут.
При тайм-ауте тест завершает дерево процессов установщика и ждёт, пока Windows его освободит.

Быстрый набор ранее занимал 14–18 с. Команда с `-m manual` запускает в том числе Claude Code. До сообщения владельца о восстановлении подписки не запускайте её целиком. Для разрешённой проверки другого CLI укажите его файл.

## Изоляция и интеграции

`timeout = 30`, `asyncio_mode = auto`; pytest-xdist нет — набор идёт одним процессом.
Временный корень — `.tmp/.pytest_cache/agent` внутри корня Studio (вне синхронизации), успешные временные каталоги удаляются; явные `--basetemp`
и `PYTEST_DEBUG_TEMPROOT` сохраняются. Изоляция и два одновременных прогона — `tests/test_tmp_isolation.py`.
Оба набора [проверяют пути pytest](testing.md) до записи кэша и очистки временного каталога.
Хук `pytest_asyncio_loop_factories` (pytest-asyncio ≥ 1.4) выбирает общий тестовый Proactor из
`../tools/pytest_support.py`: при WinError 995 действующего внутреннего чтения IOCP чтение возобновляется.
Отмена, остальные ошибки и общий таймаут сохраняются; регрессия и условие удаления обхода —
[проверки Studio](testing.md).
`verbosity_test_cases = 1` сохраняет имя теста перед сбоем, `faulthandler_timeout = 20` выводит стеки напрямую в stderr
до завершения процесса по таймауту, в том числе при закрытии asyncio Runner. Регрессия — `tests/test_suite_timeout.py`
(`integration`, отдельный процесс с намеренно незавершаемой задачей).
Реального времени в быстрых тестах нет: часы — параметр `now`, паузы — параметр `sleep`.
`tests/test_subagents.py` ждёт завершения задачи хода под общим таймаутом pytest, включая запись состояния
в рабочем потоке. При первой остановке простаивающего CLI тест проверяет отмену задачи, отключение клиента,
освобождение чата и единственное событие `done` со статусом `stopped`.
Каталог моста в тестах — фикстура `home` (`tests/conftest.py`,
`STUDIO_AGENT_HOME` во временной папке). Студия в быстрых тестах — подставная (`tests/fake_studio.py`, `websockets` на
`127.0.0.1:0`), SDK — `tests/fake_sdk.py`. Окно и трей — без Tk: чистые функции `window`, `tray`, `theme`
(`test_window_logic.py`, `test_tray.py`, `test_theme.py`); снимки вида — вручную. `test_pin.py` проверяет счёт и
сохранение с уменьшенным N scrypt; отдельный `integration`-сценарий сверяет рабочие параметры и настоящий PIN после
повторного чтения. Tk-сценарии используют один корень на модуль, как приложение, очищают окна и восстанавливают DPI
после каждого случая: повторное создание интерпретаторов в одном процессе давало перемежающиеся ошибки чтения Tcl.
Геометрия окна при 100/150/200% DPI и смене темы — `tests/test_window_integration.py` (`integration`).
Установка — `tests/test_install.py` (`integration`): «архив» — рабочее дерево без `export-ignore` в папке без `.git`,
`LOCALAPPDATA` временная, `-NoVenv -NoStart` (сети нет), `-RunKey` — тестовый ключ (настоящий `Run` тесты не трогают);
работающий мост подменяет `python.exe` с путём копии. Недоверенный конфиг Git — `tests/test_git_untrusted_config.py`
(`integration`), Job Object — `tests/test_jobs.py`.

`tests/test_opencode_native.py` запускает установленный OpenCode с отдельными каталогами XDG.
В проверке фоновых подзадач локальная имитация модели задерживает шесть ответов до первого
`end_turn`. Проверяются список во время работы, получение всех отчётов родителем, итоговый ответ,
повторное чтение истории и метрики детей. Квота провайдера не расходуется.

## Живые пробы

`tests/test_codex_live.py` — отдельная ручная проверка настоящего Codex (два коротких ответа квоты): временный проект
только для чтения, ход → чтение состояния → продолжение того же чата. Проверяет реальную блокировку writer app-server;
созданный диагностический thread затем архивируется.

`tests/test_opencode_live.py` — один короткий ответ установленного OpenCode, затем история и состояние:
`.venv/Scripts/python -m pytest tests/test_opencode_live.py -q -m manual --durations=5`. Временный проект, без
инструментов; после проверки удаляется только созданная ею сессия. `tests/test_opencode.py` и `test_opencode_rpc.py`
проверяют ACP без CLI и квоты.

`tests/test_deepseek_live.py` — один короткий ответ настоящего DeepSeek Harness, затем история из файлов сессий, чаты и
состояние: `.venv/Scripts/python -m pytest tests/test_deepseek_live.py -q -m manual --durations=5`. Временные проект и
`DSH_HOME`; провайдер — сторонний OpenAI-совместимый из окружения теста: `DSH_LIVE_BASE_URL`, `DSH_LIVE_MODEL`,
`DSH_LIVE_API_KEY` (ключ только окружением, DSH читает его по `apiKeyEnv`). `DSH_LIVE_PROFILE` выбирает установку
`web` или `desktop`, по умолчанию проверяется профиль найденной установки. `DSH_LIVE_SHELL=1` дополнительно проверяет
вызов `bash` на macOS/Linux без записи файлов. `DSH_TEST_PACKAGE` — каталог пакета
`@deepseek-ai/dsh`, если DSH не установлен глобально. Без настроек провайдера — пропуск. Node DSH не принимает
самоподписанный сертификат без имени адреса — такому шлюзу нужен его HTTP-порт частной сети.

### Claude Code и сервер

Сквозная проверка — `tests/test_live_studio.py` (`manual`, **четыре коротких хода квоты** — не гонять по кругу):
`tests/live_studio_server.py` поднимает живую студию её средой (`<STUDIO_REPO>/.venv`, по умолчанию корень studio над
`agent/`; `start_live_app`, `READY <адрес>`, гаснет по закрытию stdin), мост — настоящие `Agent`, `Runner` (SDK и
`claude.exe`) и `Link` в цикле теста, браузер — `urllib` в потоке. Сценарий: привязка, «на связи», `open`, проекты,
новый чат, ход «Ответь одним словом: готово», ход с Bash — карточка `permission`, `allow`, итог шага; чаты (`origin:
"studio"`), история из 4 сообщений, файлы, чтение, git; ход с Bash — карточка, «Остановить» (настоящий `interrupt()`) —
`done` `stopped`; следующий ход того же чата (не `running`) — вопрос `AskUserQuestion`, `answers`, в ответе выбранный
вариант; PIN на машине и новый канал — `pin_needed`, с PIN — 204. Окружение моста — как у `app.prepare_env` (тест идёт
и из Claude Code). Файл сессии пробы тест убирает из `~/.claude/projects`. Перед ним — отладить всё без хода.
