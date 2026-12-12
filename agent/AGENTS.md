# AGENTS.md — компонент agent проекта studio

Мост Windows/macOS/Linux: отдаёт студии `studio.example.com` локальные Claude Code, Codex, OpenCode, DeepSeek Harness, Antigravity и Pi по протоколу v1. Часть репозитория studio.
Общие правила — [../CLAUDE.md](../CLAUDE.md), устройство моста — [CLAUDE.md](CLAUDE.md), установка — [README.md](README.md).

## Ключевые файлы

- Протокол (контракт): `../docs/superpowers/specs/2026-10-28-studio-code-bridge-protocol.md`
- Спека: `../docs/superpowers/specs/2026-10-28-studio-claude-code-design.md`
- Эталон машины для сервера: `../tests/fake_bridge.py` (`FakeMachine`)
- Ядро: `studio_agent/link.py` (канал), `agent.py` (просьбы, PIN), `turns.py` (ход через Agent SDK), `app.py` (`Controller`)
- Codex: `codex.py` (каталог, чаты, ходы), `codex_rpc.py` (локальный app-server по stdio); соответствие UUID — `codex-chats.json`.
- OpenCode: `opencode.py`, `opencode_rpc.py` (ACP по stdio); соответствие UUID — `opencode-chats.json`, настройки — `opencode/choices.json`.
- DeepSeek Harness: `deepseek.py` поверх общей основы ACP `acp.py`, установки — `deepseek_rpc.py`, наложение профиля Web/Desktop — `deepseek_settings.py`, история из файлов сессий — `deepseek_history.py`, баланс — `deepseek_usage.py`; соответствие UUID — `deepseek-chats.json`, настройки — `deepseek/choices.json`. Файлы DSH человека мост только читает. Живая проба — `tests/test_deepseek_live.py` (`manual`, провайдер из окружения).
- Пределы — `studio_agent/limits.py`, слова отказов — `studio_agent/errors.py`
- Сквозная проверка с живой студией — `tests/test_live_studio.py` (`manual`, тратит квоту)

## Ловушки

- Секреты: Windows DPAPI; macOS — ключ Fernet в Keychain (`macos_keychain.py`), без ключей в argv и открытых файлах.
- macOS: один автономный `studio-agent-setup.pkg`; сборка — `../deploy/build-agent-macos.py`, системные различия — `host.py`, автозапуск — LaunchAgent пользователя; [подробности](../docs/architecture/agent-macos.md).
- Linux: один `studio-agent-setup.sh`, пользовательская служба systemd, консольное меню и XDG-портал для рабочего стола. Сборка — `../deploy/build-agent-linux.py`; [установка](README.md#linux).
- Ключ устройства — только заголовком `Authorization`; логгер `websockets` не ниже INFO (на DEBUG пишет ключ).
- PIN проверяет мост; счёт неверных пишется на диск **до** scrypt. Открытые сессии — в памяти; срок простоя — `req.idle_sec` (настраивается в студии, по умолчанию `OPEN_IDLE_SEC`, 3 часа), продлевают только принятые не фоновые просьбы (`passive`); переподключение сохраняет отметки без продления; явная настройка сбрасывает доступ.
- Журнал `agent.log` — только id, коды, числа, имена типов исключений. Ни ключа, ни PIN, ни путей, ни текстов.
- Кадры — `json.dumps(..., ensure_ascii=True, allow_nan=False)`: имена файлов Windows бывают с одинокими суррогатами.
- Ход: клиент SDK на ход, `setting_sources=["user", "project", "local"]`; `permission_mode` и sandbox меняются только явным выбором прав в студии.
- Блокирующее — `asyncio.to_thread`, иначе встают пинги канала.
- Закрытие/фон/блокировка Студии снимают только наблюдателя, задания продолжаются. Выкладка сервера не требует перезапуска моста.
- Не завершать мост из его задания (Stop-Process/kill). Ручная установка — после завершения заданий и выхода в трее; `updater.py` сам дожидается всех Runner и просит штатный выход GUI перед переключением копий.
- Тесты без реального времени: часы и паузы — параметрами (`now`, `sleep`).
- `.ps1` — UTF-8 с BOM и CRLF; `.py` — UTF-8 без BOM и LF.
- Пароль студии — не в argv и не на диске. Находки — в `../FINDINGS.md`, идеи — в `../IDEAS.md` (вне Git: след закрытия — сообщение коммита с заголовком записи).
- Устройство моста подробно — [../docs/architecture/agent-bridge.md](../docs/architecture/agent-bridge.md).
