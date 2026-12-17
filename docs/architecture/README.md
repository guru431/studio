# Устройство студии по областям

Общие правила — [AGENTS.md](../../AGENTS.md). Выберите документ по области изменения.
Историю изменений смотрите в `git log`, совместимость с мостом определяйте по capability `hello.*`
(таблица версий — [agent-bridge.md](agent-bridge.md#capability-и-версии-моста)). Названия интерфейса —
[глоссарий](../glossary.md).

| Файл | Область |
|---|---|
| [modules.md](modules.md) | поиск модуля сервера и страницы, источники генерируемых файлов, версии, история и граница с llm_routers |
| [access.md](access.md) | до изменения маршрутов, журналов, исходящих запросов, защиты MCP или ключа данных |
| [shell.md](shell.md) | оболочка PWA, статика, навигация, тема и масштаб, часовой пояс, барьер создания истории |
| [ui-layout.md](ui-layout.md) | решения по интерфейсу, порядок кнопок и проверка компоновки на телефонах и компьютерах |
| [security-lock.md](security-lock.md) | вход, сессии, CSRF, блокировка и PIN, passkey, журнал безопасности, аварийный выход |
| [connections.md](connections.md) | подключения, разделы, список разрешённых адресов, проверка подключения, s06 |
| [email-accounts.md](email-accounts.md) | обязательная почта, приглашения, коды входа, восстановление пароля и настройки SMTP |
| [ldap.md](ldap.md) | доменный вход, привязка учёток, проверка каталога и откат |
| [chat.md](chat.md) | чат: поток, доставка хода, рассуждение, «Интернет», MCP, ожидание карты, Cleaner |
| [mcp-contracts.md](mcp-contracts.md) | контракты Studio для любых MCP-серверов: пометки инструментов, «Мои файлы», файлы пользователя, состояние источника, руководства и «Справка» |
| [media.md](media.md) | фото, видео, файлы на шаре, очередь удаления, архивы, выгрузка истории, хранилище |
| [speech.md](speech.md) | голосовой ввод, расшифровка, голоса, озвучка |
| [ocr-translate.md](ocr-translate.md) | «Сканы» (распознавание) и «Перевод» |
| [search.md](search.md) | поиск по истории (FTS5) |
| [notifications.md](notifications.md) | «В работе», Web Push, ntfy |
| [sharing-export.md](sharing-export.md) | ссылки «Поделиться» и экспорт PDF/Markdown |
| [agents-server.md](agents-server.md) | «Агенты» на сервере, компьютеры, канал моста, API `/api/code/*`, рабочее место |
| [agents-workspace.md](agents-workspace.md) | «Агенты» на странице: чат, файлы, Git, панель проектов, возможности по capability |
| [project-collaboration.md](project-collaboration.md) | совместная работа над проектом «Агентов»: участники, права, отзыв доступа |
| [open-webui.md](open-webui.md) | «Open WebUI»: учётки Open WebUI, токены сессии, дерево и чат, поток socket.io → SSE, пауза ответа |
| [agent-bridge.md](agent-bridge.md) | мост Windows/macOS/Linux, модули, решения, пределы, внешние адреса, capability → версия |
| [agent-testing.md](agent-testing.md) | тесты моста, изоляция, ручная приёмка по CLI и расход квоты |
| [agent-macos.md](agent-macos.md) | Установка macOS, Keychain, LaunchAgent, процессы и системные проверки |
| [deploy-docker.md](deploy-docker.md) | Docker Compose, защищённый вход через Apache, переезд, копия базы и откат |
| [deploy-host.md](deploy-host.md) | прежний нативный хост debian и откат по шагам схемы (подробно) |
| [rollback.md](rollback.md) | при каждой миграции и до возврата на прежний код, совместимость по шагам и SQL-обходы |
| [testing.md](testing.md) | наборы тестов, среда, живая приёмка, медленная сеть |

Ссылки вида `` `модуль.символ` `` на `app/` (на `agent/studio_agent/` в agent-bridge.md, agent-macos.md и agent-testing.md),
пары «`модуль.КОНСТАНТА` (значение)» и относительные ссылки сверяет [test_docs.py](../../tests/test_docs.py).
Команда проверки и правила обновления таблиц приведены в [testing.md](testing.md#документация).
