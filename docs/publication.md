# Публикация и локальная установка

Основная ветка содержит полную очищенную историю разработки. Для публикации нужно [поручение владельца](../AGENTS.md#полномочия-и-публикация).
После проверки приватности один и тот же коммит отправляется в приватный `origin` (пример — `git.example.net/xadmin/studio`) и GitHub.
Gitea получает его с основного сервера через pull-зеркало. Отдельный публичный снимок не нужен.
Старые приватные Git-bundle остаются только в локальном служебном каталоге и
никогда не отправляются в публичные ветки или теги.

Из всех коммитов исключены локальные настройки помощников, секретные файлы и
эксплуатационные записи. Адреса, имена узлов и пути в документации и шаблонах
заменены примерами. Это относится также к сообщениям и метаданным коммитов.
Перед каждым публичным push обязательны проверки всего исходящего диапазона:
имён файлов, форматов ключей, персонального denylist и значений секретов.
Правила `.sanitize-patterns` и `.github-push-deny` остаются локальными.
Перед проверкой исходящих коммитов запустите `.venv/Scripts/python -m pytest -q -n0 tests/test_publication_rules.py`.
Тест проверяет закрытые имена из `.gitignore` и разбирает обе таблицы правил средствами Python и POSIX ERE.

Проверка `python tools/public_audits.py` входит в быстрый набор тестов и выполняется перед публикацией
JSON из `docs/audits/`. Для подготовки отчёта запустите её с `--redact`. Имена локальных проектов
заменяются стабильными в пределах одного отчёта метками `project-001`, `project-002` и т. д.,
путь каталога моста — `<projects>`. Остальные приватные поля охватывает общая проверка исходящего диапазона.

2026-11-23 история основной ветки переписана (`git filter-repo --replace-text`): локальные пути машины разработки
в старых планах и `CLAUDE.md` заменены на `<repo>` и `<projects>`, дерево HEAD не изменилось, хеши коммитов с
2026-10-26 — новые. Клон, сделанный раньше, переходит на новую историю через `git fetch` и
`git reset --hard origin/main` (свои незапушенные коммиты — сначала перенести `cherry-pick`).

## Профиль собственной установки

`deploy/deploy.sh` читает игнорируемый `deploy/local-profile.sh`; другой файл
можно задать через `STUDIO_DEPLOY_PROFILE`. Это доверенный локальный shell-файл.
При выкладке на два экземпляра запустите скрипт для каждого профиля с одним и тем же HEAD и проверьте оба HTTPS-адреса.
Значения ключей и паролей туда не помещаются: они по-прежнему поступают из vault
или секретного файла сервера через stdin.

Профиль задаёт `STUDIO_SSH`, `STUDIO_SSH_PORT`, `STUDIO_SSH_KEY`, `STUDIO_VAULT`,
`STUDIO_URL`, `STUDIO_REMOTE_ROOT`, `STUDIO_MEDIA_DIR` и `STUDIO_HAIRPIN_IP`.
`STUDIO_CERT_DIR` выбирает каталог сертификата Apache, `STUDIO_APACHE_PORT` —
порт его vhost и метку порта в именах журналов.
Для адреса с частным центром сертификации или самоподписанным сертификатом `STUDIO_TLS_CERT` задаёт путь к локальному PEM-файлу доверия для проверки `/health`.

Для автономного установщика macOS профиль также задаёт `STUDIO_MACOS_BUILD_SSH`,
`STUDIO_MACOS_BUILD_PORT`, `STUDIO_MACOS_BUILD_KEY` и `STUDIO_MACOS_BUILD_ROOT` — абсолютный корень
проекта Studio на Mac. Например, `builder@macos.example.net`, порт `22`, ключ SSH и
`/Users/builder/projects/studio`. Нужны macOS, штатные `pkgbuild`/`productbuild` и системный Python 3.9+.
Сборщик передаёт ZIP моста, скрипт и lock runtime. На Mac он использует временную папку в `.tmp/`
для упаковки и держит общий кэш зависимостей в `.cache/studio-agent-macos/` проекта. Архивы Python
проверяются по закреплённому SHA-256 при каждой распаковке. Если системный Python поддерживает
фильтры tarfile, сборщик явно выбирает `data`. Он сохраняет относительные ссылки внутри среды
и отклоняет ссылки за пределы каталога распаковки. Колёса берутся из набора той же
архитектуры и версии runtime, если совпадают `requirements.txt` и `constraints.txt`.
Сборщик проверяет автономную установку, забирает PKG и убирает временную папку.

Для выпуска Developer ID укажите в игнорируемом `deploy/local-profile.sh` SHA-1 сертификата
**Developer ID Application** в `STUDIO_MACOS_SIGNING_IDENTITY`. Сертификат и его закрытый ключ
должны быть доступны `codesign` в Keychain сборочной учётной записи. Для подписи самого PKG
служит `STUDIO_MACOS_INSTALLER_IDENTITY` (SHA-1 **Developer ID Installer** той же команды).
После одобрения Apple задайте `STUDIO_MACOS_CAPTURE_PROFILE` — абсолютный путь **на сборочном Mac**
к Developer ID provisioning profile для `com.studio.agent` с правом
`com.apple.developer.persistent-content-capture`. Профиль встраивается в распространяемое приложение.
Настройте зарегистрированный App ID и запросите право в своей команде разработчика.
[Persistent Content Capture](https://developer.apple.com/documentation/bundleresources/entitlements/com.apple.developer.persistent-content-capture).

При заданной подписи сборка сверяет сертификат, команду, App ID, срок профиля и разрешённое право.
Ошибка останавливает выпуск. Закрытые ключи остаются в Keychain. Сборка проверяет обе подписи Universal2,
запускает встроенный runtime на архитектуре сборщика и проверяет .app после распаковки конечного PKG.
Нотаризация в Apple является отдельной операцией.
При необходимости `STUDIO_PYTHON` выбирает интерпретатор локальной среды.
Шаблон профиля:

```bash
STUDIO_SSH=${STUDIO_SSH:-deploy@server.example.net}
STUDIO_SSH_PORT=${STUDIO_SSH_PORT:-22}
STUDIO_SSH_KEY=${STUDIO_SSH_KEY:-$HOME/.ssh/studio_deploy_key}
STUDIO_VAULT=${STUDIO_VAULT:-$HOME/.config/studio/vault.env}
STUDIO_URL=${STUDIO_URL:-https://studio.example.com}
STUDIO_REMOTE_ROOT=${STUDIO_REMOTE_ROOT:-/opt/services/studio}
STUDIO_MEDIA_DIR=${STUDIO_MEDIA_DIR:-/mnt/storage/SharedData/studio}
STUDIO_HAIRPIN_IP=${STUDIO_HAIRPIN_IP:-}
STUDIO_CERT_DIR=${STUDIO_CERT_DIR:-/etc/letsencrypt/live/example.net}
STUDIO_APACHE_PORT=${STUDIO_APACHE_PORT:-8443}
```

Перед обращением к серверу профиль проверяется. Поток `git archive` проходит
через `deploy/render-profile.py`: подстановка затрагивает серверный установщик,
Apache, systemd-юниты и настройки Docker/nginx. Она идёт за один проход по целым адресам: значение,
в котором есть пример другого параметра (`10.77.1.150` при примере прокси `10.77.1.10`), не портится.
Комплект моста один для всех экземпляров. Для Windows и macOS страница установки показывает адрес
открытого экземпляра, его вставляют в поле «Адрес студии». Команда Linux получает адрес от сервера,
а существующие мосты берут его из локального конфига.

Git Bash сохраняет `STUDIO_REMOTE_ROOT`, `STUDIO_MEDIA_DIR` и `STUDIO_CERT_DIR`
без преобразования в пути Windows при запуске нативного Python. Преобразование
локальных аргументов и заданные вызывающим процессом исключения MSYS сохраняются.
При необходимости задайте `STUDIO_HAIRPIN_IP` для входов через общий маршрутизатор. На этом адресе
ограничение попыток входа действует по паре «логин + IP». Профиль Docker дополнительно задаёт доверенный адрес Apache,
адрес публикации nginx, upstream и SSH-параметры отдельного прокси-хоста:
[deploy-docker](architecture/deploy-docker.md). При переносе SQLite остаётся на локальном диске,
каталог медиа сохраняется на прежней шаре.

## Рабочая станция выкладки

`deploy/deploy.sh` запускается из Git Bash на Windows с `.venv` проекта или `STUDIO_PYTHON`.
Для нового комплекта нужны инструменты сборки Windows и Mac по SSH. При первой сборке
`deploy/agent_toolchain.py` загружает закреплённые версии Rust, Zig, cargo-zigbuild, LLVM dlltool
и Inno Setup в `.cache/studio-agent-toolchain/` и проверяет SHA-256 дистрибутивов. Инструменты
можно подготовить заранее командой `.venv/Scripts/python deploy/agent_toolchain.py`.
Свою среду можно выбрать через `STUDIO_ISCC` и полный комплект инструментов в PATH.
В ней нужны цели Rust `x86_64-unknown-linux-gnu`, `aarch64-unknown-linux-gnu`, `x86_64-apple-darwin`
и `aarch64-apple-darwin`. Для первой загрузки сред и пакетов нужен Интернет.
`deploy/build-agent-bundle.py` хранит последний обычный комплект ZIP, EXE, PKG и SH в
`.cache/studio-agent-bundle/`. Для Windows требуется локальный файл `agent/antigravity-cli/agy.exe`
с размером и SHA-256 из `agent/studio_agent/antigravity_cli.py`. Он хранится вне Git.
Размер и SHA-256 закрепляются за файлом, предоставленным владельцем. Меняйте их только для нового файла
от владельца. Сборщик сверяет оба значения с выбранным коммитом до проверки кэша и проверяет SHA-256 копии
в комплекте. Файл входит в установщик Windows и поставляется как `studio-agent-agy.exe` для обновлений.
Проверенный комплект переиспользуется по содержимому экспортируемых файлов моста, исходникам Rust,
сборочным скриптам и хэшу CLI. Тесты, исключённые из архива, компиляцию не запускают.
При совпадении ключа скрипт проверяет все пять файлов и копирует их из кэша. Результаты компиляции
Rust и колёса закреплённых зависимостей Windows и Linux повторно используются между выпусками.
Сборка с параметрами Developer ID каждый раз проверяет действующий сертификат и профиль на Mac.

## Конвертер PDF

Для экспорта чатов в PDF выкладка берёт `deploy/md2pdf.py` из архива выкладываемого коммита.
Основа — `home-claude/bin/md2pdf.py` из `claude-bundle`, ревизия `04734a592c2e`.
Вариант Studio из коммита `47b5ffff` встраивает локальные изображения из каталога документа
в HTML как `data:` URL и блокирует загрузку изображений по `file:` в браузере.
SHA-256 конвертера сверяется с `deploy/md2pdf.sha256` до первого SSH и повторно на хосте
до подмены кода (`install.sh`) или при сборке образа (Dockerfile). В старых профилях
`STUDIO_MD2PDF_SOURCE` дополнительно проверяется на совпадение с закреплённой копией.
`install.sh` проверяет Chromium, ставит его при отсутствии и сохраняет прежний код до проверок.

Свой конвертер подходит, если выполняет контракт `chat_exports.render_pdf`:

- вызов `python md2pdf.py <вход.md> <выход.pdf>` интерпретатором службы (в образе — Python 3.13 с пакетами
  `requirements.txt`, в том числе markdown-it-py); вход — CommonMark с сырым HTML в UTF-8;
- успех — код 0 и файл PDF (начинается с `%PDF-`, не меньше 1 КиБ и не больше `chat_exports.PDF_MAX_BYTES`);
  вывод в stdout и stderr служба отбрасывает;
- `MD2PDF_TIMEOUT` — общий срок работы в секундах (служба передаёт `chat_exports.PDF_SECONDS` и убивает
  процесс на 30 с позже), `MD2PDF_BROWSER` из окружения службы, если задан, — путь к браузеру семейства
  Chromium вместо автопоиска;
  `TMPDIR`, `HOME` и `XDG_*` указывают во временный каталог задания, `STUDIO_DATA_KEY` в окружение не попадает.

При смене конвертера обновите `deploy/md2pdf.py`, его SHA-256 и ревизию источника выше. Перед коммитом
прогоните `tests/test_chat_exports.py` и `tests/test_ui_chat_exports.py` (`-m integration` для браузера).
Путь конвертера внутри работающей службы задаёт `STUDIO_MD2PDF` (`chat_exports.converter`).
