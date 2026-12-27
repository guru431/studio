# Модули Studio и граница со шлюзом

Перед изменением раздела найдите его серверные модули и код страницы в таблице. Для нового модуля `app/` добавьте имя в обратных кавычках. Полноту карты сверяет [test_docs.py](../../tests/test_docs.py).

## Карта модулей

Серверное ядро [studio_native](../../app/studio_native/) собирается отдельно от ядра моста.
PyO3 передаёт значения внутри процесса. Сервер выбирает доступные данные, читает SQLite, проверяет
права и управляет отменой. Библиотека обрабатывает переданные ей значения без сети и своего хранилища.
Команды сборки и сверки с Python приведены в [описании проверок](testing.md#ядро-сервера).

| Исходник в `app/studio_native/src` | Задачи |
|---|---|
| [lib.rs](../../app/studio_native/src/lib.rs) | регистрация функций и классов PyO3, версия интерфейса ядра |
| [http_views.rs](../../app/studio_native/src/http_views.rs) | версия и снимок статики, подстановки страниц, адрес возврата после входа и ответ на неверный запрос |
| [turn_material.rs](../../app/studio_native/src/turn_material.rs) | состав выдержек и снимков хода, граница пересказа, порядок встроенных инструментов |
| [mcp_addresses.rs](../../app/studio_native/src/mcp_addresses.rs) | проверка ссылок во вложенных аргументах и ключах объектов по правилам защищённого источника |
| [desktop_view.rs](../../app/studio_native/src/desktop_view.rs) | проверка ответа рабочего стола, размеров и версии кадра, типов ввода и текста буфера |
| [file_blocks.rs](../../app/studio_native/src/file_blocks.rs) | потоковые CRC-32 и SHA-256, контроль размера файла ссылки, сборка пути от корня проекта |
| [binary.rs](../../app/studio_native/src/binary.rs), [digests.rs](../../app/studio_native/src/digests.rs), [url_fields.rs](../../app/studio_native/src/url_fields.rs) | кодирование и проверка Base64, SHA-256 блоков и сообщений, Base64url и адреса Web Push |
| [endpoints.rs](../../app/studio_native/src/endpoints.rs), [probes.rs](../../app/studio_native/src/probes.rs), [section_links.rs](../../app/studio_native/src/section_links.rs) | записи адресов подключений, заголовки Cleaner, паспорт и параметры пробы, модели разделов и умолчания |
| [screen.rs](../../app/studio_native/src/screen.rs), [user_settings.rs](../../app/studio_native/src/user_settings.rs) | область блокировки по маршруту и источникам файла, правки профиля, выбор помощников и состав групп доступа |
| [channel.rs](../../app/studio_native/src/channel.rs), [relay.rs](../../app/studio_native/src/relay.rs), [tab_state.rs](../../app/studio_native/src/tab_state.rs) | профиль Android, карточки и напоминания, части запросов Studio CLI, квитанции и рабочее место с вкладками |
| [folder.rs](../../app/studio_native/src/folder.rs), [mirror_view.rs](../../app/studio_native/src/mirror_view.rs) | выдача поиска файлов моста, сравнение Git, обход папок для ZIP, исключения зеркал, подбор и сводка копий |
| [streaming.rs](../../app/studio_native/src/streaming.rs), [dialog_rows.rs](../../app/studio_native/src/dialog_rows.rs) | параметры запроса, рассуждения, счётчики потока, инструменты ответа, части сообщений, черновики, ветки и статистика диалога |
| [assistant_tools.rs](../../app/studio_native/src/assistant_tools.rs), [chat_sheet.rs](../../app/studio_native/src/chat_sheet.rs) | команды личного проекта, выдача инструментов, имена документов, навыки и пересказ, сверка правок таблиц |
| [mcp_models.rs](../../app/studio_native/src/mcp_models.rs), [mcp_delivery.rs](../../app/studio_native/src/mcp_delivery.rs) | выбор моделей MCP, лимиты изображений, пакеты JSON-RPC, приём результатов, блоки загрузки и состояние заданий |
| [project_catalog.rs](../../app/studio_native/src/project_catalog.rs), [share_views.rs](../../app/studio_native/src/share_views.rs), [owui_events.rs](../../app/studio_native/src/owui_events.rs) | поиск и корзина проекта, пути и архивы, снимки по ссылке, поток Open WebUI и вложения |
| [export_state.rs](../../app/studio_native/src/export_state.rs) | выгрузка проектов учётки и галереи MCP, объёмы дерева, сроки заявок и опись файлов |
| [document_input.rs](../../app/studio_native/src/document_input.rs), [office_pipeline.rs](../../app/studio_native/src/office_pipeline.rs), [mail_read.rs](../../app/studio_native/src/mail_read.rs) | форматы загрузки, объединение файлов, пакеты обработчика документов, команды конвертера Office и разбор писем MSG и EML |
| [pdf_render.rs](../../app/studio_native/src/pdf_render.rs), [scan_jobs.rs](../../app/studio_native/src/scan_jobs.rs), [translation_jobs.rs](../../app/studio_native/src/translation_jobs.rs) | координаты и сжатие PDF, очередь, исправления и текстовый слой сканов, фрагменты, глоссарий и предпросмотр перевода |
| [knowledge_view.rs](../../app/studio_native/src/knowledge_view.rs), [transcript_history.rs](../../app/studio_native/src/transcript_history.rs) | параметры, выдача и выбор документов в «Знаниях», фрагменты поиска, правки расшифровок и имена говорящих |
| [directory_data.rs](../../app/studio_native/src/directory_data.rs), [web_inputs.rs](../../app/studio_native/src/web_inputs.rs) | курсы валют, коды МТС и каталоги, параметры поиска Exa и YouTube, тип содержимого страниц |
| [media_broker.rs](../../app/studio_native/src/media_broker.rs), [media_retry.rs](../../app/studio_native/src/media_retry.rs), [media_control.rs](../../app/studio_native/src/media_control.rs) | проверка адресов, прокси и cookies, повторы загрузок, скрипты и окружение воркера, файлы и лимиты задач |
| [disk_archive.rs](../../app/studio_native/src/disk_archive.rs), [media_inventory.rs](../../app/studio_native/src/media_inventory.rs), [job_activity.rs](../../app/studio_native/src/job_activity.rs) | обход папок Яндекс Диска, загрузки и архивы, очереди медиа, диапазоны ответа, библиотека и выдача «В работе» |
| [gallery_tasks.rs](../../app/studio_native/src/gallery_tasks.rs), [photo_delivery.rs](../../app/studio_native/src/photo_delivery.rs) | серии и стадии галереи, повтор видео, проверка изображений и обработка результатов генерации |
| [audio_pipeline.rs](../../app/studio_native/src/audio_pipeline.rs), [narration.rs](../../app/studio_native/src/narration.rs) | параметры голосового ввода, команды обработки звука, каталог голосов, озвучка, субтитры и план дубляжа |
| [job_panels.rs](../../app/studio_native/src/job_panels.rs), [page_images.rs](../../app/studio_native/src/page_images.rs), [reasoning.rs](../../app/studio_native/src/reasoning.rs) | статусы заданий, ресурсы и размеры изображений PDF, настройки рассуждений и вложения диалогов |
| [cleaner_data.rs](../../app/studio_native/src/cleaner_data.rs), [directory_settings.rs](../../app/studio_native/src/directory_settings.rs) | поля, запросы и события Cleaner, данные ручной очистки, настройка LDAP и сведения HTTPS |
| [personal_files.rs](../../app/studio_native/src/personal_files.rs), [tool_models.rs](../../app/studio_native/src/tool_models.rs), [version_data.rs](../../app/studio_native/src/version_data.rs) | карточки и загрузки «Моих файлов», параметры моделей и Studio CLI, проверка метаданных обновлений и список адресов компьютера |
| [backup_report.rs](../../app/studio_native/src/backup_report.rs), [mail_forms.rs](../../app/studio_native/src/mail_forms.rs) | отчёты проверки копий и сверки медиа, команды управления, поля SMTP, данные приглашений и уведомлений о входе |
| [event_feed.rs](../../app/studio_native/src/event_feed.rs) | ответы по квитанциям, события SSE для владельца и участников, представление временных визуализаций |
| [admin_view.rs](../../app/studio_native/src/admin_view.rs), [share_folders.rs](../../app/studio_native/src/share_folders.rs) | поля и сводки администрирования, состав разрешённых файлов ссылки и представление участников |
| [prompt_rules.rs](../../app/studio_native/src/prompt_rules.rs) | версии шаблонов оператора, подстановки, оглавление справки и отбор зависимостей PWA |
| [conversation.rs](../../app/studio_native/src/conversation.rs), [response.rs](../../app/studio_native/src/response.rs), [dialog_output.rs](../../app/studio_native/src/dialog_output.rs) | страницы диалогов, контекст, паузы и SSE чата, сборка ответа, печать и состав экспорта |
| [discovery.rs](../../app/studio_native/src/discovery.rs), [personas.rs](../../app/studio_native/src/personas.rs), [project_tree.rs](../../app/studio_native/src/project_tree.rs) | выдача каталогов MCP, роли и навыки, импорт, предпросмотр дерева и сводки проектных файлов |
| [owui_flow.rs](../../app/studio_native/src/owui_flow.rs) | представление учётки Open WebUI, снимки, настройки моделей, вложения и обработка событий хода |
| [evidence.rs](../../app/studio_native/src/evidence.rs), [retrieval.rs](../../app/studio_native/src/retrieval.rs), [history_search.rs](../../app/studio_native/src/history_search.rs) | пагинация записей и поиск по истории, извлечение кусков, эмбеддинги, ранжирование и источники |
| [templates.rs](../../app/studio_native/src/templates.rs), [office_xml.rs](../../app/studio_native/src/office_xml.rs), [packages.rs](../../app/studio_native/src/packages.rs) | поля и слияние Word, узлы перевода Office, заголовки книг и ограничения архивов |
| [translation_io.rs](../../app/studio_native/src/translation_io.rs), [file_api.rs](../../app/studio_native/src/file_api.rs) | поток перевода, OCR и субтитры, запросы и ответы файловых инструментов |
| [audio_jobs.rs](../../app/studio_native/src/audio_jobs.rs), [media_gateway.rs](../../app/studio_native/src/media_gateway.rs) | разделение аудиозаписей, реплики и дублирование, запросы распознавания, синтеза и видео |
| [media_index.rs](../../app/studio_native/src/media_index.rs), [media_completion.rs](../../app/studio_native/src/media_completion.rs), [photo.rs](../../app/studio_native/src/photo.rs) | индекс медиатеки, публикация результатов и история заданий, формы генерации, серии и цепочки фото |
| [catalogues.rs](../../app/studio_native/src/catalogues.rs), [reader.rs](../../app/studio_native/src/reader.rs) | выдача и объединение каталогов книг и трекеров, фильтры ссылок, чтение веб-страниц и аргументы поиска |
| [mts.rs](../../app/studio_native/src/mts.rs), [webdav.rs](../../app/studio_native/src/webdav.rs) | справочники, номера и запросы МТС, пути Яндекс Диска, разбор свойств и выдача каталогов WebDAV |
| [gateway.rs](../../app/studio_native/src/gateway.rs), [providers.rs](../../app/studio_native/src/providers.rs), [sections.rs](../../app/studio_native/src/sections.rs), [gpu_jobs.rs](../../app/studio_native/src/gpu_jobs.rs) | ошибки шлюза и Cleaner, диагностика подключений, профили, возможности моделей и очередь видеокарт |
| [machines.rs](../../app/studio_native/src/machines.rs), [turn_wire.rs](../../app/studio_native/src/turn_wire.rs), [remote_files.rs](../../app/studio_native/src/remote_files.rs) | карточки компьютеров, заголовки кадров, отказы, параметры хода, сведения папок и потоковая проверка текста |
| [mirror_plan.rs](../../app/studio_native/src/mirror_plan.rs) | версии и итог плана зеркала, проверка блоков, объединение исключений и расчёт прогресса |
| [notices.rs](../../app/studio_native/src/notices.rs), [account_view.rs](../../app/studio_native/src/account_view.rs), [recycle.rs](../../app/studio_native/src/recycle.rs), [takeout.rs](../../app/studio_native/src/takeout.rs) | подготовка уведомлений, представление профиля, группировка корзины и состав выгрузки учётной записи |
| [knowledge.rs](../../app/studio_native/src/knowledge.rs) | нарезка с перекрытием, FTS5 истории и баз, векторы и объединение результатов |
| [records.rs](../../app/studio_native/src/records.rs), [tables.rs](../../app/studio_native/src/tables.rs) | упоминания, даты, поиск встреч и сроков, маскирование столбцов, строки листов, фильтры и группы |
| [reports.rs](../../app/studio_native/src/reports.rs), [subtotals.rs](../../app/studio_native/src/subtotals.rs) | статистика и агрегация столбцов, отметки по исполнителям, точные суммы CSV и TSV, сверка поправок |
| [delimited.rs](../../app/studio_native/src/delimited.rs) | чтение CSV и TSV, выбор разделителя, перенос массива объектов JSON в таблицу |
| [devices.rs](../../app/studio_native/src/devices.rs) | браузер, ОС и модель устройства для списка сессий |
| [models.rs](../../app/studio_native/src/models.rs) | каталог моделей, возможности по имени и полям ответа, псевдонимы, окно контекста и результаты проб |
| [library.rs](../../app/studio_native/src/library.rs) | расчёт квоты медиатеки, раскрытие и отбор папок, размер содержимого |
| [mirrors.rs](../../app/studio_native/src/mirrors.rs) | сравнение манифестов, проверка цепочек ссылок, определение конфликтов, выбор изменений, пакеты чтения и версии копий |
| [chat.rs](../../app/studio_native/src/chat.rs), [context.rs](../../app/studio_native/src/context.rs) | составные сообщения, вложения, окно модели, расход токенов, план пересказа и число частей MCP |
| [handoff.rs](../../app/studio_native/src/handoff.rs), [artifacts.rs](../../app/studio_native/src/artifacts.rs) | точные выдержки из выбранных источников, имена и содержимое файлов ответа |
| [owui.rs](../../app/studio_native/src/owui.rs) | списки и ветки Open WebUI, файлы, вопросы, вызовы инструментов и события сокета |
| [speech.rs](../../app/studio_native/src/speech.rs), [phrases.rs](../../app/studio_native/src/phrases.rs) | разбор распознавания, объединение и правки реплик, фразы и язык озвучки |
| [subtitles.rs](../../app/studio_native/src/subtitles.rs) | SRT и WebVTT, переносы, проверка читаемости, интервалы озвучки и активность PCM |
| [markup.rs](../../app/studio_native/src/markup.rs), [sheets.rs](../../app/studio_native/src/sheets.rs), [word.rs](../../app/studio_native/src/word.rs) | разметка OCR, объединённые ячейки, CSV, XML листов Excel и документов Word |
| [layout.rs](../../app/studio_native/src/layout.rs) | координаты строк, блоки перевода на снимке, шрифты и текстовый слой PDF |
| [media.rs](../../app/studio_native/src/media.rs), [tracks.rs](../../app/studio_native/src/tracks.rs), [progress.rs](../../app/studio_native/src/progress.rs) | диапазоны монтажа, параметры FFmpeg, плейлисты, микширование, разбор событий загрузки и прогресса |
| [mcp.rs](../../app/studio_native/src/mcp.rs) | события SSE, чтение JSON-RPC и ограниченная сериализация результатов MCP |
| [contracts.rs](../../app/studio_native/src/contracts.rs) | объявления возможностей MCP, состояние и задания, разбор ответов, текстов и ссылок на файлы |
| [schema.rs](../../app/studio_native/src/schema.rs) | модели и схемы разделов MCP, разбиение сообщений, доступные параметры и пределы полей |
| [instructions.rs](../../app/studio_native/src/instructions.rs) | очистка правил MCP, проверка условий подтверждения, разметка выдержек из баз знаний |
| [web.rs](../../app/studio_native/src/web.rs) | поиск и нормализация ссылок, выбор дорожек и текст субтитров с отметками времени |
| [text.rs](../../app/studio_native/src/text.rs), [ocr.rs](../../app/studio_native/src/ocr.rs) | разбиение перевода, контекст, глоссарий, нумерация фрагментов, проверки OCR |
| [wire.rs](../../app/studio_native/src/wire.rs) | предел структуры кадров моста и разбор заголовков ID3 и MPEG |
| [hello.rs](../../app/studio_native/src/hello.rs), [computers.rs](../../app/studio_native/src/computers.rs) | разбор приветствия моста, каталоги моделей, проверка снимков компьютера, обновлений и результатов поиска |
| [history.rs](../../app/studio_native/src/history.rs) | сообщения для модели, отказы, выбранные документы, переиспользование навыков при пересказе |
| [generation.rs](../../app/studio_native/src/generation.rs) | профили моделей, параметры рассуждения, JSON потока, части ответа, сборка вызовов по индексу |
| [tool_context.rs](../../app/studio_native/src/tool_context.rs), [tool_view.rs](../../app/studio_native/src/tool_view.rs) | текстовые вызовы, сокращение результатов с сохранением ссылок, карточки вопросов и шагов, планы |
| [documents.rs](../../app/studio_native/src/documents.rs), [guides.rs](../../app/studio_native/src/guides.rs) | кодировки, имена документов, содержание и локальные ссылки справки |
| [raster.rs](../../app/studio_native/src/raster.rs), [pages.rs](../../app/studio_native/src/pages.rs) | наклон и ряды штрихов на скане, диапазоны страниц, план OCR, текст вложения и таблицы PDF |
| [analysis.rs](../../app/studio_native/src/analysis.rs), [lookup.rs](../../app/studio_native/src/lookup.rs) | отбор и сортировка строк отчёта, страницы индексированного листа, выдача упоминаний, встреч и сроков |
| [transcript.rs](../../app/studio_native/src/transcript.rs) | проверка и применение правок реплик, имена собеседников, текст для поиска, цитаты для протокола |
| [export.rs](../../app/studio_native/src/export.rs), [archive.rs](../../app/studio_native/src/archive.rs) | содержимое Markdown и PDF, имена записей, заголовки и каталог потокового ZIP и ZIP64 |
| [workbench.rs](../../app/studio_native/src/workbench.rs), [transfers.rs](../../app/studio_native/src/transfers.rs) | диапазоны загрузки, параметры yt-dlp и FFmpeg, общий прогресс, повторы и завершение дорожек |
| [jobs.rs](../../app/studio_native/src/jobs.rs) | история и сортировка заданий, группировка озвучки по чатам, карточки MCP, серии фото и статусы видео |
| [manifest.rs](../../app/studio_native/src/manifest.rs) | проверка манифеста моста, имена Windows, режимы файлов и предпросмотр исключений зеркал |
| [remote.rs](../../app/studio_native/src/remote.rs), [turn_input.rs](../../app/studio_native/src/turn_input.rs) | данные мониторов, адреса терминала, разметка шагов в UTF-16, имена и лимиты вложений моста |
| [project_files.rs](../../app/studio_native/src/project_files.rs) | отбор из разрешённых проектных файлов, поиск по маске и неотправленные сообщения автора |
| [dialogs.rs](../../app/studio_native/src/dialogs.rs), [requests.rs](../../app/studio_native/src/requests.rs) | сообщения страницы, группировка вариантов ответа, навыки и память, вид запроса Cleaner, результаты инструментов и продолжения |
| [catalog.rs](../../app/studio_native/src/catalog.rs), [arguments.rs](../../app/studio_native/src/arguments.rs), [result_files.rs](../../app/studio_native/src/result_files.rs) | каталог MCP, имена функций, подсказки, файлы ответа, схемы разделов, модели, проверка аргументов и история |
| [office.rs](../../app/studio_native/src/office.rs), [revisions.rs](../../app/studio_native/src/revisions.rs) | план презентации, ограничения таблицы и архива, сравнение строк и слов для правок Word |
| [translation.rs](../../app/studio_native/src/translation.rs), [reading.rs](../../app/studio_native/src/reading.rs) | замена полей в узлах Office, единицы перевода и длина строк SRT, чтение Word, токены Markdown и части перевода |
| [workbook.rs](../../app/studio_native/src/workbook.rs) | выгрузка текста и таблиц распознанных страниц, оглавление и служебные части XLSX |
| [gallery.rs](../../app/studio_native/src/gallery.rs), [downloads.rs](../../app/studio_native/src/downloads.rs), [media_forms.rs](../../app/studio_native/src/media_forms.rs) | лента фото и видео, прежние отчёты MCP, диапазоны HTTP, пороги плейлистов, параметры монтажа, страницы загрузок и перемещение в медиатеке |
| [calendar.rs](../../app/studio_native/src/calendar.rs), [services.rs](../../app/studio_native/src/services.rs) | разбор календарей, рабочие часы, серии курсов, выписки, скрытие полей SIM и выдача каталогов книг |
| [sources.rs](../../app/studio_native/src/sources.rs) | таблицы и текст веб-страниц, пути YouTube, глоссарий и контекст в запросе перевода |
| [assets.rs](../../app/studio_native/src/assets.rs), [localization.rs](../../app/studio_native/src/localization.rs) | статические импорты и граф зависимостей PWA, секции серверных шаблонов, английский словарь и подстановки для выгрузок |
| [activity.rs](../../app/studio_native/src/activity.rs), [panel.rs](../../app/studio_native/src/panel.rs), [queue.rs](../../app/studio_native/src/queue.rs) | строки ленты речи и переводов, сводка озвучки по чатам, карточки «В работе», очередь карты и медиана длительности |
| [turn.rs](../../app/studio_native/src/turn.rs), [pending.rs](../../app/studio_native/src/pending.rs), [counters.rs](../../app/studio_native/src/counters.rs) | контекст хода, навыки и выдержки, аргументы подтверждения и снятие паузы, статистика по дням и сводка ранних ходов |
| [versions.rs](../../app/studio_native/src/versions.rs), [table_sources.rs](../../app/studio_native/src/table_sources.rs) | файлы диалога, группировка версий и выбор пары для сравнения, видимые таблицы в сообщениях пользователя |
| [document_request.rs](../../app/studio_native/src/document_request.rs), [reply_word.rs](../../app/studio_native/src/reply_word.rs) | явно запрошенные форматы и имена файлов, разметка абзацев, списков, ссылок и таблиц Word |
| [snapshots.rs](../../app/studio_native/src/snapshots.rs), [publication.rs](../../app/studio_native/src/publication.rs), [selection.rs](../../app/studio_native/src/selection.rs) | поля снимков чата и агента, опись вложений, разрешённая разметка выделения и HTML для PDF |
| [attachments.rs](../../app/studio_native/src/attachments.rs), [preferences.rs](../../app/studio_native/src/preferences.rs) | прежние ссылки на документы MCP, локальные копии и согласия, выбор инструментов и публичные поля источника |
| [storage.rs](../../app/studio_native/src/storage.rs), [uploads.rs](../../app/studio_native/src/uploads.rs) | списки файлов Studio и MCP, виды предпросмотра, проверка полей, маски, изображения, звука и документов после разбора MIME |
| [scans.rs](../../app/studio_native/src/scans.rs), [pdf.rs](../../app/studio_native/src/pdf.rs) | номера страниц PDF и TIFF, гистограммы и карты OCR, общий план предпросмотра и записи PDF, текстовый слой |
| [excel.rs](../../app/studio_native/src/excel.rs), [editions.rs](../../app/studio_native/src/editions.rs) | строки, числовые форматы и формулы XLSX, порядок слайдов и заметок, разделы EPUB и заголовки книг |
| [mail.rs](../../app/studio_native/src/mail.rs), [minutes.rs](../../app/studio_native/src/minutes.rs) | свойства MSG, заголовок письма и имена вложений, разделы и цитаты протокола для Markdown и Word |
| [events.rs](../../app/studio_native/src/events.rs), [sessions.rs](../../app/studio_native/src/sessions.rs), [workspace.rs](../../app/studio_native/src/workspace.rs) | проверка событий и завершений моста, карточки подтверждения, активность, каталоги чатов и проектов, состояние Git и обновления |
| [copies.rs](../../app/studio_native/src/copies.rs), [visuals.rs](../../app/studio_native/src/visuals.rs) | выбор копий проектов и сверка адресов, локальные ссылки на изображения в HTML проекта |
| [cli.rs](../../app/studio_native/src/cli.rs), [owui_send.rs](../../app/studio_native/src/owui_send.rs) | тело запроса и пробы Studio CLI, инструменты, параметры модели и состав файлов хода Open WebUI |
| [samples.rs](../../app/studio_native/src/samples.rs), [creation.rs](../../app/studio_native/src/creation.rs), [chains.rs](../../app/studio_native/src/chains.rs) | диапазон и смена образцов голоса, запись WAV, серии фото и описание движения, восстановление цепочек галереи |
| [inputs.rs](../../app/studio_native/src/inputs.rs), [worker.rs](../../app/studio_native/src/worker.rs) | имена дорожек и файлов медиатеки, резерв места, архив повторных загрузок, обработка строк прогресса и ограничение журнала |
| [search_results.rs](../../app/studio_native/src/search_results.rs), [video_results.rs](../../app/studio_native/src/video_results.rs) | ответы поиска Exa и DDGS, границы текста страниц, данные плейлистов, роликов и субтитров |

Инструменты файлов и справочные запросы — `file_tools`, `aitools_api`, `office_tools`, `office_read`, `minutes`, `python_tool`, `table_analysis`, `reference_tools`, `reference_routes`, `sample_tools`, `prompt_catalog`, `library_search`, `mts_tools`, `mts_codes`.
Окно `studio-tools.js` использует `minutes.js` для выбора формы протокола и вызывает файловые операции по `POST /api/my-files/tools/files/{action}`.
Последняя часть формы содержит параметры JSON. Документы для конвертации обрабатывает изолированный
медиаконтейнер, для Markdown в PDF используется штатный экспорт чатов. Настройки отчётов и отбор строк
в интерфейсе реализует `table-analysis.js`. Запросы к `POST /api/knowledge/documents/{doc_id}/excel`
работают только с проиндексированными строками без раскрытия скрытых полей. Поиск упоминаний,
встреч и сроков через `POST /api/knowledge/records` повторно проверяет доступ после обработки.
Сохранение макетов и субтитров — `document_layout`, выдача полных документов и сроки — `knowledge_records`,
ссылки на файлы и папки проектов — `project_links`.

`protected_policy` определяет защиту источника MCP, историю происхождения файла и допустимость внешних получателей.
`mcp_catalog_policy` ведёт одобрение контрактов общих MCP и проверяет дрейф инструментов перед вызовом.

Встроенные документы ответа собирает `chat_documents`, текстовые файлы ответа выделяет `chat_artifacts`.
`db_migrations` хранит пошаговые изменения схемы и SQL новой базы.
`markdown_parser` создаёт общий разборщик CommonMark для файлов ответа и экспорта.
Форматированный показ офисных файлов через изолированный медиаконтейнер обеспечивает `office_preview`.
Публичные страницы без ключа Exa читает `web_page`.

| Область | Модули | Подробно |
|---|---|---|
| Ядро | `chat_stream` (ход и SSE), `chat_summary` (контекст и пересказ), `chat_mcp_turn` (ход MCP), `lifecycle` (остановка фоновых задач), `async_file` (файлы при отмене), `document_worker` (лимиты обработки документов), `main` (lifespan: `db.migrate`, `chat_shares.seal`, `sections.adopt`, `search.compose_once`, фоновые задачи), `db`, `config` (`config.REQUIRED`), `state`, `clock` (часы — `clock.NOW`, паузы — `clock.SLEEP`), `operations` (барьер создания истории), `security` (Fernet `STUDIO_DATA_KEY`), `static_assets`, `release` (версия Studio), `i18n_words` (слова сервера по-английски для выгрузок, как `StudioI18n.message`), `manage` (`create-admin`, `backup`, `verify-backup`) | [shell](shell.md) |
| Проекты | `chat_projects` (проекты, настройки и память), `chat_project_files` (хранилище проекта и ZIP) | [chat](chat.md#проекты) |
| Вход и защита | `auth`, `ldap_auth` (Active Directory), `totp` (приложение-аутентификатор и резервные коды), `account_profile`, `screenlock`, `lock_policy`, `account`, `session_devices`, `security_log`, `admin`, `cleaner_oidc` (вход в Cleaner) | [security-lock](security-lock.md), [ldap](ldap.md), [Cleaner](../cleaner-integration.md#вход-в-cleaner-через-studio) |
| Почта учётки | `email_accounts`, `account_mail`: обязательный email, приглашения, восстановление, коды входа | [email-accounts](email-accounts.md) |
| Домен и HTTPS | `site_https`: настройки для администратора, применение сертификата через Unix-сокет хоста, адрес в письмах | [deploy-docker](deploy-docker.md) |
| Подключения | `connections`, `sections`, `upstream`, `checks`, `capabilities`, `model_options` (подписи, ID API и параметры модели), `legacy_model_options` (данные миграции), `access` (группы доступа к общему), `cleaner_route` (внешние модели через шлюз Cleaner: настройки администратора, служебный ключ шифром), `profiles` (профиль подключения: системный текст, параметры запроса, подсказки) | [connections](connections.md) |
| Очистка | `cleaner_manual` (ручной перенос, личный доступ и ссылки на диалоги Cleaner) | [Ручная очистка](../cleaner-integration.md#ручная-очистка) |
| Чат | `chat` (ход и маршрутизатор), `chat_limits` (пределы), `chat_core` (схемы и история), `chat_records` (хранение и получатели), `chat_context` (оценка и завершение хода), `chat_dialogs`, `chat_uploads` (маршруты), `chat_summary_plan` (расчёт пересказа), `chat_sampling` (температура и `top_p` диалога), `chat_info` («Статистика» учётки и «Файлы диалога»), `chat_pending` (пауза хода: подтверждение инструмента, вопрос `ask_user`; push и напоминание о ней), `chat_fork` («Продолжить иначе»: ветка от своего сообщения), `chat_continue` («Новый диалог с итогом»: итог диалога — в поле наследника), `chat_list` (метки списка диалогов, взгляд на диалог), `chat_tools` (встроенные инструменты хода), `chat_native_tools` (команды личного проекта), `chat_system` (системное сообщение: дата, профиль, роль, правила MCP), `roles` (роли диалога и их умолчания), `chat_skills` (навык в начале сообщения хода: текст, отметка `messages.skill`, имя для ссылки и экспорта), `chat_parts` (инструмент `run_part`: часть ответа отдельным запросом с чистым контекстом, свой счёт и срок), `skills` (навыки учётки и их умолчания, быстрые действия «Агентов» — навыки с отметкой), `web`, `documents`, `cleaner_client`, `mcp_client` (подключения MCP, инструменты хода), `mcp_sources` (кэш каталогов MCP, пометки и политика инструментов, MCP диалога по умолчанию), `mcp_sections` (инструменты MCP разделов), `mcp_files` (файлы диалога на MCP с согласием, медиа диалога, файлы результатов), `mcp_contracts` (контракты Studio для любых MCP: возможности из `experimental`, файлы пользователя, состояние источника), `help` («Справка»: руководство Studio и руководства MCP), `memory` (личная память, шифром), `knowledge` (большие вложения и базы знаний: куски, BM25, эмбеддинги, переранжирование), `chat_preview` (окно HTML и SVG ответа: документ в памяти, своя CSP без сети), `chat_sources` (текст куска — источника «Знаний» под ответом) | [chat](chat.md), [mcp-contracts](mcp-contracts.md) |
| История и файлы чата | `chat_handoff` (исходные фрагменты при сжатии), `chat_tables` (суммы по видимым таблицам), `chat_file_labels` (имена файлов из ответа модели) | [chat](chat.md) |
| Ссылки и экспорт | `chat_shares`, `chat_exports`, `chat_export_selection`, `my_files` («Мои файлы» на серверах MCP, личная ссылка на файл на сутки и анонимный `/f`) | [sharing-export](sharing-export.md), [mcp-contracts](mcp-contracts.md) |
| Фото, видео, файлы | `images`, `image_upload`, `videos`, `forms`, `upload_parts` (разбор MIME), `chains`, `presets`, `media`, `takeout`, `history`, `trash` (корзина истории) | [media](media.md) |
| Медиа | `media_workbench` (HTTP), `media_options` (параметры форм), `media_unpack` (потоковая распаковка), `media_metadata` (отчёт yt-dlp), `ytdlp_versions` (проверенные сборки), `video_dub` (озвучка по репликам), `media_spool` (очередь), `media_library` (папки и квота), `media_progress` (проценты по файлам), `media_worker` (запуск утилит), `media_sandbox` (доступ к файлам), `media_broker` (исходящая сеть), `media_proxy` (общий и личный прокси загрузок), `public_address` (проверка IP для посредника и подключений), `yandex_disk` (личные настройки и выгрузка). Страница — `media-workbench.js` и `media-library.js` | [media](media.md), [deploy-docker](deploy-docker.md#обработка-медиа) |
| «Аудио», «Звук», голосовой ввод | `speech`, `audio`, `audio_worker`, `dictation`, `transcripts`, `voices`, `speeches`, `exports` | [speech](speech.md) |
| Сканы и перевод | `ocr`, `ocr_render`, `ocr_quality` (проверки текста и сверка страниц), `ocr_pdf` («PDF со слоем»), `pdf_tools` («Инструменты PDF»), `translate`, `translate_text`, `translate_spot` | [ocr-translate](ocr-translate.md) |
| Поиск, задания, уведомления | `search`, `jobs`, `card` (очередь карты шлюза), `push`, `ntfy` | [search](search.md), [notifications](notifications.md) |
| «Агенты» | `agents`, `agent_release`, `bridge`, `claude_code` (компьютеры), `code_transport`, `code_chats`, `code_files`, `code_git`, `studio_cli` (права, настройки и выдача хода), `studio_cli_api` (поток Messages), `workspace`, `code_activity`, `code_attention`, `code_usage`, `code_visualizations`, `code_actions`, `computer_info`, `desktop`, `terminal_links`, `project_access` (участники), `project_mirrors` (зеркала), `mirror_groups` (группы копий зеркал) | [agents-server](agents-server.md), [agents-workspace](agents-workspace.md), [project-collaboration](project-collaboration.md) |
| Open WebUI | `owui` (учётки Open WebUI), `owui_tokens` (постоянная сессия: долгий токен шифром, рабочий в памяти, обновление с ротацией), `owui_view` (ответы Open WebUI → вид Студии: ветка чата, элементы, пауза, события сокета), `owui_link` (соединение socket.io на учётку: события → SSE, отказ обратным вызовам, переподключение, закрытие по простою), `owui_share` («Поделиться» перепиской — снимок шифром, свой вид ссылки `chat_shares.OWUI`; экспорт PDF/Markdown); страница — `owui.js`, `owui-panel.js` (учётки и дерево), `owui-chat.js` (лента и поле), `owui-pending.js` (карточка паузы) | [open-webui](open-webui.md) |
| Мост `agent/` | Ядро `rust/src/`, адаптеры `studio_agent/*`, правила — [agent/AGENTS.md](../../agent/AGENTS.md) | [agent-bridge](agent-bridge.md) |
| Android | [Мост телефона](../../agent-android/README.md), канал и Studio CLI в Kotlin, панель `code-android.js`, пульт `code-phone-screen.js` | [Протокол](../superpowers/specs/2026-10-28-studio-code-bridge-protocol.md) |
| Страница: общее | `app/static/js/`: `app.js` (роутер, рельс `buildRail`, `announce`), `sections-meta.js` (реестр разделов), `icons.js` (значки), `menu.js` (меню и панели), `appearance.js` (тема, акцент, плотность, шрифт, масштаб), `settings.js` (страница), `settings-fields.js`, `settings-security.js`, `settings-notifications.js`, `settings-data.js`, `settings-input.js`, `settings-agents.js` (вкладки), `skills.js` («Настройки → Навыки» и умолчания навыков в панели), `account-security.js` (сессии, аварийный выход, журнал), `mobile-navigation.js`, `trash.js` («Корзина»), `my-files.js` («Мои файлы»), `help.js` («Справка»), `recorder.js` («Записать» встречу), `speech-read.js` («Прочитать»), `share-target.js` (принятое листом «Поделиться»), общие «Агентов» и «Проектов» — `status-bar.js` (строка состояния), `message-nav.js` (стрелки ленты), `dialog-drafts.js` (черновики вкладки), `slash.js` (меню «/» и чип навыка); `sound.js` (звуковые сигналы), `quote.js` («Цитировать»: чип над полем, кнопка у выделения), `message-menu.js` (меню сообщения ленты: правая кнопка, долгое нажатие); `file-link.js` — страница `/f`; `app/static/theme.js` — до модулей | [shell](shell.md), [security-lock](security-lock.md) |
| Страница «Проекты» | `chat.js`, `chat-projects.js`, `chat-project-files.js`, `chat-stream.js`, `chat-history.js`, `chat-messages.js`, `chat-quick-actions.js`, `chat-selection.js`, `chat-compare.js`, `chat-sampling.js`, `chat-pending.js` (карточка паузы хода), `chat-mcp.js`, `chat-files.js`, `chat-suggest.js` (подсказки), `chat-context.js` (кольцо контекста), `chat-skills.js` (меню «/», чип навыка, «Навык: имя» в ленте), `chat-parts.js` (части ответа `run_part`: шаг и кнопка «Части»), `chat-status.js` (строка состояния), `chat-context-window.js` («Диалог и контекст»), `chat-stats.js` («Статистика»), `chat-dialog-files.js` («Файлы диалога»), `chat-title.js` (название в шапке), `chat-usage.js` (числа ответа прямого подключения), `chat-voice.js` («Разговор»), `chat-drafts.js` (черновик на диалог), `chat-queue.js` («После ответа»), `chat-drop.js` (вставка и перетаскивание файлов), `knowledge.js` (чип «Знания»), `chat-share.js`, `chat-list.js` (метки, звезда, поиск списка), `chat-tabs.js` (вкладки диалогов), `chat-preview.js` (окно HTML и SVG), `chat-continue.js` («Новый диалог с итогом» у отказа по длине), `chat-summary.js` (отметка хранимого пересказа в ленте и «Показать»), `chat-knowledge-sources.js` (куски «Знаний» под ответом), `chat-result-images.js` (картинки результата MCP); `share-view.js` — страница `/share` | [chat](chat.md), [sharing-export](sharing-export.md) |
| Страница: «Агенты» | `code.js`, `code-panel.js`, `code-tabs.js`, `code-chat.js`, `code-workspace.js`, `code-files.js`, `code-markdown.js` (README), `code-file-links.js`, `code-git.js`, `code-worktrees.js`, `code-editor.js`, `code-desktop.js`, `code-terminal.js`, `code-queue.js`, `code-subagents.js`, `code-visualizations.js`, `code-opencode.js` и `code-deepseek.js` (настройки OpenCode и DeepSeek Harness в чате), `code-skills.js` (меню «/», чип навыка, кнопки пустого чата, набор в проект, «Проверить другим помощником»), `code-attach-limits.js` (пределы вложений по мосту), `code-find.js` (поиск по чату), `code-answer-tools.js` («Копировать» и модель под ответом) и др.; общий выбор-кнопка разделов — `picker.js` | [agents-workspace](agents-workspace.md) |

Фронтенд без сборки — `app/static/` (модули ES, библиотеки копией в `static/vendor/`, без CDN; importmap с SHA-CSP,
снимок статики в памяти — после правки статики служба и тестовый процесс требуют перезапуска). Протокол моста —
[2026-10-28-studio-code-bridge-protocol](../superpowers/specs/2026-10-28-studio-code-bridge-protocol.md).
SQLite `/var/lib/studio/studio.db` находится на локальном диске Docker-хоста, файлы в `/media` берутся из [хранилища установки](deploy-docker.md#данные-и-запуск-после-перезагрузки). Токены и ключи шифруются `STUDIO_DATA_KEY`, пароли и PIN хешируются scrypt.

Языки интерфейса — русский и английский: `static/en.js` (словарь), `static/i18n.js` (ранний запуск),
`static/js/i18n.js` (`tr`, `message`, `locale`). Новые подписи — через `tr`, HTML — `data-i18n`;
пользовательский текст не переводить. Выбор языка — на устройстве (`studio-language`), подробнее — [shell](shell.md#язык-интерфейса).

Оболочка и действия — `admin.js`, `api.js`, `chain.js`, `cleaner.js`, `compare.js`, `context-meter.js`, `drafts.js`, `editor.js`, `email-settings.js`, `feed.js`, `field.js`, `file-types.js`, `https-settings.js`, `i18n.js`, `jobs.js`, `ldap-settings.js`, `line-endings.js`, `lock-start.js`, `lock.js`, `markdown-worker.js`, `markdown.js`, `mic.js`, `mirror-folder.js`, `mirror-list.js`, `model-options.js`, `models.js`, `notify-prefs.js`, `ntfy-settings.js`, `ocr.js`, `passport.js`, `pdf-tools.js`, `photo.js`, `presets.js`, `push-sync.js`, `refresh.js`, `request-clipboard.js`, `resize-photo.js`, `roles.js`, `save.js`, `search.js`, `section-clear.js`, `section-tabs.js`, `select.js`, `series.js`, `session-sources.js`, `smtp-settings.js`, `speech.js`, `sse.js`, `stale.js`, `studio-tools.js`, `time.js`, `totp-settings.js`, `transcribe.js`, `turn-metrics.js`, `ui.js`, `video.js`, `viewer-navigation.js`, `views.js`, `visualization-markup.js`, `webauthn.js`, `yandex-disk.js`.

Подключения — `cleaner-access.js`, `connection-form.js`, `connection-order.js`, `connection-profile.js`, `mcp-file-actions.js`, `mcp-sections.js`, `mcp-settings.js`, `owui-chat-manage.js`.

Агенты — `code-activity.js`, `code-autocomplete.js`, `code-changes.js`, `code-chat-images.js`, `code-chat-manage.js`, `code-commands.js`, `code-computer.js`, `code-context.js`, `code-diagnostics.js`, `code-diff.js`, `code-followups.js`, `code-options.js`, `code-panel-split.js`, `code-progress.js`, `code-project-create.js`, `code-prompts.js`, `code-sessions.js`, `code-software.js`, `code-task-notice.js`, `code-usage.js`, `code-visualization-images.js`, `code-window.js`.

Обработка файлов и медиа — `document-actions.js`, `table-analysis.js`, `media-folders.js`, `speech-feed.js`, `tool-media.js`, `translate-glossary.js`, `translate-photo.js`, `translate.js`, `voice-editor.js`.

Проекты — `project-file-uploads.js`, `project-members.js`, `project-mirrors.js`, `project-pin.js`, `project-popover.js`.

## Исходники и производные файлы

- Инструкции Studio правятся в [AGENTS.md](../../AGENTS.md) и [agent/AGENTS.md](../../agent/AGENTS.md). Соседние `CLAUDE.md` импортируют только местные правила. Файлы хранятся в Git и не генерируются.
  Если меняется само [быстрое действие](agents-workspace.md#встроенные-быстрые-действия) «Обновить README и правила», его русский шаблон берётся из `code_actions.DEFAULTS`, английский — из [skills.py](../../app/skills.py). `skills.seed_defaults` заполняет библиотеку, не переписывая файлы проекта.
- В [оболочке](shell.md#статика-и-загрузка) версия и карта импортов создаются при запуске из `app/static/` (`auth.STATIC_VERSION`, `auth.MODULE_IMPORTS`). Для значков PWA в `app/static/icons/` правьте [make_icons.py](../../tools/make_icons.py) и запустите `.venv/Scripts/python tools/make_icons.py`. Значки кнопок живут в `js/icons.js`.
- [Руководство](../guide.ru.md) входит в поставку. `help.studio_text` отбрасывает вступление до первого `##` и убирает локальные ссылки. Темы справки лежат в `app/help-guide.ru.md` и `app/help-guide.en.md`. [Сценарий съёмки](../screenshots/README.md) готовит снимки README и фрагменты для [встроенных статей](mcp-contracts.md#руководство).
- Пример установки хранится в Git. [Профиль](../publication.md#профиль-собственной-установки) подставляет `deploy/render-profile.py` при упаковке. Источники установщиков и файлы из `HEAD:agent` перечислены в [описании сборки](deploy-docker.md#сборка-комплекта-моста).

## Версии выпусков

Версия самой Studio — `app/release.py::VERSION`, начинается с 0.1.0; версия моста Windows/macOS/Linux независима.
При выпуске изменений сервера или интерфейса повышать версию Studio: patch для исправлений,
minor для возможностей, major для несовместимых изменений. `/health` и `/api/me` сообщают версию
работающего процесса, версия видна в меню пользователя и в настройках под навигацией. При знакомстве канал передаёт
`welcome.studio_version`: мост показывает её только для текущего соединения, без записи в конфиг.

## Граница со шлюзом

- Выделен из `llm_routers` 2026-10-19: страница — бывший `srvllm/deploy/services/studio/` (служба
  `srvllm-studio-web` на srvllm, :8151), скрипты — `srvllm/client/`, тесты — `srvllm/tests/test_studio*.py`; история
  до выделения и спеки (`docs/superpowers/specs/2026-10-16-srvllm-studio-design.md`, `2026-10-19-images-api-lustify-design.md`,
  `2026-10-19-srvllm-studio-video-design.md`) — там же; вики — `local-config/wiki/projects/llm_routers/architecture-srvllm-studio.md`.
- 2026-10-20 страница `llm.example.com/studio/` (`app/server.py`, вход ключом шлюза, история в памяти) заменена
  приложением на `studio.example.com`; старая — в `git log`; перенаправление `/studio/` — vhost `llm_routers`.
- Studio использует шлюз как клиент. ComfyUI, переводчик `srvllm-lustify-api`, слот `comfy`, маршруты шлюза `/slot/images/*`,
  `/slot/videos`, `/pages/ocr`, `/pages/ocr-release` (слот `ocr`) и потребитель `owner-images` находятся в `llm_routers`.
  Изменения контракта API (поля, модели, размеры, пределы) вносите сначала там, затем в Studio. Имена моделей и размеры сверяют тесты скриптов.
- `app/image_upload.py` основан на коде переводчика от 2026-10-19. Разбор полей формы и расчёт размеров вынесены в ядро. Сохраняйте пределы переводчика. На системах без изоляции фильтров `warnings.catch_warnings` может оставить `error` на весь процесс. Защита при чтении в Studio стоит в `images._picture` и `code_files._image_bytes` ([проверки фото](media.md)). Оригинал исправляют в `llm_routers`.
- Пакетные клиенты `client/studio-batch` и `client/studio-video` обращаются к шлюзу напрямую (`STUDIO_GATEWAY_URL`, пример `http://10.77.1.15:4000/slot`, потребитель `owner-images`). Синхронно меняйте ключи параметров PowerShell и Python, например `-PromptsFile` и `--prompts-file`.

## Частые ошибки

- При отмене не обрывайте запрос к единственной карте. В разделе [о фото и видео](media.md#ловушки) описаны аренда 600 с, release другой модели, `release_after_cancel` с токеном учётки и ожидание `images.settle_user` перед её удалением. Для EN по умолчанию используется `/slot/images/descriptions` с отдельным release модели описания (например, gemma-abl).
- Список роликов шлюза общий. В `videos._adopt` допустим только seed, выданный Studio. Указанный пользователем seed оставляет `LOST_MANUAL`. `videos.WATCHING` ведётся по подключениям, общий клиент `state.make_http` не хранит cookie.
- `asr` и `tts-qwen` без release требуют `speech.free_card` и повтора при 503. Для слота `ocr` (6656 МиБ) нужен `ocr._settle` после документа. Перед чатом и переводом дождитесь `ocr.idle` ([OCR](ocr-translate.md#ловушки)).
- При изменении импортов [уведомлений](notifications.md) проверьте `import main` на Python 3.13. Ранний импорт `upstream` из `ntfy` замыкает цепочку `main → bridge → push → ntfy`. Имя `claude_code.py` оставляет свободным стандартный `code` для `pdb` и pytest.
- Для интерфейса проверьте [навигацию и меню](shell.md#навигация-тема-масштаб), [мобильную панель](agents-workspace.md#ловушки) и [проверки в браузерах](ui-layout.md#как-проверять-изменения). Для экспорта PDF дочернему Chromium задавайте временные `HOME` и `XDG_*` ([экспорт](sharing-export.md#экспорт)).
- Микрофон общий для Studio. На смене раздела, при открытии шторки и блокировке вызывайте `cancelRecording()` из `mic.js` с учётом [особого режима записи встречи](speech.md).
