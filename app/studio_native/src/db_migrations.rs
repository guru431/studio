//! Исторические шаги SQLite. У уже выпущенных шагов SQL зафиксирован целиком,
//! включая сгенерированные триггеры, имена групп и порядок заполнения индексов.
//! Новый шаг дописывается в конец STEPS и попадает также в схему новой базы.
use pyo3::prelude::*;
use pyo3::types::PyDict;

type Dict<'py> = Bound<'py, PyDict>;

const SECTION_TABLES: &str = r#"
CREATE TABLE section_links(user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE, section TEXT NOT NULL,
             connection_id INTEGER NOT NULL REFERENCES connections ON DELETE CASCADE, models TEXT NOT NULL,
             created REAL NOT NULL, PRIMARY KEY (user_id, section, connection_id));
CREATE TABLE section_defaults(user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE, section TEXT NOT NULL,
             connection_id INTEGER NOT NULL REFERENCES connections ON DELETE CASCADE, model TEXT NOT NULL,
             PRIMARY KEY (user_id, section));
"#;
const SPEECH_TABLES: &str = r#"
CREATE TABLE transcripts(id TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
            connection_id INTEGER, model TEXT NOT NULL, name TEXT NOT NULL, source_media_id TEXT NOT NULL,
            result_media_id TEXT, duration REAL, speakers INTEGER, state TEXT NOT NULL, detail TEXT NOT NULL,
            created REAL NOT NULL, finished REAL);
CREATE TABLE voices(id TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
       name TEXT NOT NULL, ref_text TEXT NOT NULL, media_id TEXT NOT NULL, duration REAL NOT NULL,
       created REAL NOT NULL);
CREATE TABLE speeches(id TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
         connection_id INTEGER, model TEXT NOT NULL, voice TEXT NOT NULL, text TEXT NOT NULL, media_id TEXT,
         duration REAL, state TEXT NOT NULL, detail TEXT NOT NULL, created REAL NOT NULL, finished REAL);
CREATE INDEX transcripts_user_created ON transcripts(user_id, created);
CREATE INDEX voices_user_created ON voices(user_id, created);
CREATE INDEX speeches_user_created ON speeches(user_id, created);
"#;
const PASSKEY_TABLES: &str = r#"
CREATE TABLE passkeys(id TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
         public_key BLOB NOT NULL, sign_count INTEGER NOT NULL, transports TEXT NOT NULL, name TEXT NOT NULL,
         created REAL NOT NULL, used REAL);
CREATE INDEX passkeys_user ON passkeys(user_id);
"#;
const PURGE_TABLES: &str = r#"
CREATE TABLE purge(media_id TEXT PRIMARY KEY, user_id INTEGER NOT NULL, rel_path TEXT NOT NULL,
      queued REAL NOT NULL, tries INTEGER NOT NULL DEFAULT 0);
CREATE INDEX purge_user ON purge(user_id);
"#;

const BASE: &str = r#"
CREATE TABLE users(id INTEGER PRIMARY KEY, login TEXT NOT NULL UNIQUE, name TEXT NOT NULL, pw_hash TEXT NOT NULL,
      is_admin INTEGER NOT NULL DEFAULT 0, disabled INTEGER NOT NULL DEFAULT 0,
      theme TEXT NOT NULL DEFAULT 'dark', default_connection_id INTEGER, default_model TEXT,
      created REAL NOT NULL, views TEXT NOT NULL DEFAULT '{}', screen_lock INTEGER NOT NULL DEFAULT 0);
CREATE TABLE sessions(digest TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
         csrf TEXT NOT NULL, expires REAL NOT NULL, renewed REAL NOT NULL, mobile INTEGER NOT NULL DEFAULT 0,
         seen REAL);
CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE connections(id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
            name TEXT NOT NULL, kind TEXT NOT NULL CHECK (kind IN ('openai','srvllm')),
            base_url TEXT NOT NULL, token_enc BLOB NOT NULL, sections TEXT NOT NULL, created REAL NOT NULL,
            server_only INTEGER NOT NULL DEFAULT 0);
CREATE TABLE media(id TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
      rel_path TEXT NOT NULL, mime TEXT NOT NULL, size INTEGER NOT NULL, has_thumb INTEGER NOT NULL,
      download_name TEXT NOT NULL, created REAL NOT NULL);
CREATE TABLE chats(id TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE, title TEXT,
      connection_id INTEGER, model TEXT, created REAL NOT NULL, updated REAL NOT NULL);
CREATE TABLE messages(id TEXT PRIMARY KEY, chat_id TEXT NOT NULL REFERENCES chats ON DELETE CASCADE,
         role TEXT NOT NULL CHECK (role IN ('user','assistant')), content TEXT NOT NULL,
         status TEXT NOT NULL CHECK (status IN ('done','streaming','stopped','error')),
         via TEXT NOT NULL CHECK (via IN ('server','browser')), model TEXT, created REAL NOT NULL,
         alive_at REAL);
CREATE TABLE attachments(id TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
            message_id TEXT REFERENCES messages ON DELETE CASCADE,
            kind TEXT NOT NULL CHECK (kind IN ('document','image')), name TEXT NOT NULL,
            media_id TEXT NOT NULL, text TEXT, chars INTEGER NOT NULL DEFAULT 0, created REAL NOT NULL);
CREATE TABLE images(id TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
       kind TEXT NOT NULL CHECK (kind IN ('generation','edit')), model TEXT NOT NULL, prompt TEXT NOT NULL,
       size TEXT NOT NULL, seed INTEGER NOT NULL, strength REAL, source_media_id TEXT, media_id TEXT,
       state TEXT NOT NULL, detail TEXT NOT NULL, created REAL NOT NULL, finished REAL, mask_media_id TEXT,
       chain TEXT);
CREATE TABLE videos(id TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
       connection_id INTEGER NOT NULL, gateway_id TEXT, source_media_id TEXT NOT NULL, media_id TEXT,
       prompt TEXT NOT NULL, prompt_source TEXT, seconds INTEGER NOT NULL, quality TEXT NOT NULL,
       smooth INTEGER NOT NULL, seed INTEGER, state TEXT NOT NULL, progress INTEGER NOT NULL DEFAULT 0,
       detail TEXT NOT NULL, created REAL NOT NULL, finished REAL, chain TEXT);
CREATE INDEX images_user_created ON images(user_id, created);
CREATE INDEX videos_user_created ON videos(user_id, created);
CREATE INDEX chats_user_updated ON chats(user_id, updated);
CREATE INDEX messages_chat_created ON messages(chat_id, created);
INSERT INTO settings(key, value) VALUES ('allowlist', '[]');
"#;

// Версия и фрагменты SQL. Непустые имена доступны также как константы модуля db.
type Step = (u32, &'static [(&'static str, &'static str)]);

#[rustfmt::skip]
const STEPS: &[Step] = &[
    // маска правки кистью (повтор правки идёт с ней); признак жизни ответа, который читает браузер
    (2, &[("", r#"ALTER TABLE images ADD COLUMN mask_media_id TEXT;
ALTER TABLE messages ADD COLUMN alive_at REAL;"#)]),
    // цепочка промптов — снимок шагов JSON (chains.py); у старых строк NULL — собирается по ссылкам
    (3, &[("", r#"ALTER TABLE images ADD COLUMN chain TEXT;
ALTER TABLE videos ADD COLUMN chain TEXT;"#)]),
    // разделы: srvllm — во всех шести с встроенным перечнем (чат — с моделью пользователя, если это его
    // подключение по умолчанию), openai — в чате; умолчание — первая отмеченная модель подключения
    // пользователя по умолчанию (чат) или наименьшего id. Прежние столбцы остаются для отката.
    // разделы пользователя (sections.py): подключения раздела с отмеченными моделями (JSON) и умолчание
    (4, &[("SECTION_TABLES", SECTION_TABLES),
        ("", r#"
INSERT INTO section_links(user_id, section, connection_id, models, created)
SELECT c.user_id, s.section, c.id,
       CASE WHEN s.section = 'chat'
            THEN json_array(COALESCE(CASE WHEN u.default_connection_id = c.id THEN u.default_model END, 'local-gemma-abl'))
            ELSE s.models END, c.created
  FROM connections c JOIN users u ON u.id = c.user_id
  JOIN (SELECT 'chat' AS section, NULL AS models UNION ALL SELECT 'photo', '["lustify","flux"]'
        UNION ALL SELECT 'video', '["wan"]' UNION ALL SELECT 'transcribe', '["whisperx"]'
        UNION ALL SELECT 'speech', '["qwen3-tts"]' UNION ALL SELECT 'dictation', '["gigaam","whisperx"]') s
 WHERE c.kind = 'srvllm';
INSERT INTO section_links(user_id, section, connection_id, models, created)
SELECT c.user_id, 'chat', c.id,
       CASE WHEN u.default_connection_id = c.id AND u.default_model IS NOT NULL THEN json_array(u.default_model)
            ELSE '[]' END, c.created
  FROM connections c JOIN users u ON u.id = c.user_id
 WHERE c.kind = 'openai' AND EXISTS (SELECT 1 FROM json_each(c.sections) WHERE value = 'chat');
INSERT INTO section_defaults(user_id, section, connection_id, model)
SELECT l.user_id, l.section, l.connection_id, json_extract(l.models, '$[0]') FROM section_links l
 WHERE json_array_length(l.models) > 0
   AND l.connection_id = COALESCE(
       (SELECT u.default_connection_id FROM users u WHERE u.id = l.user_id AND l.section = 'chat'
           AND EXISTS (SELECT 1 FROM section_links d WHERE d.user_id = u.id AND d.section = 'chat'
                          AND d.connection_id = u.default_connection_id AND json_array_length(d.models) > 0)),
       (SELECT MIN(x.connection_id) FROM section_links x WHERE x.user_id = l.user_id AND x.section = l.section
           AND json_array_length(x.models) > 0));"#)]),
    // речь: расшифровки записей, образцы голосов и озвучки
    // речь (transcripts.py, voices.py, speeches.py): расшифровки, образцы голосов, озвучки
    (5, &[("SPEECH_TABLES", SPEECH_TABLES)]),
    // вид ленты разделов (account_profile.py) — в учётке: JSON {раздел: вид}
    (6, &[("", r#"ALTER TABLE users ADD COLUMN views TEXT NOT NULL DEFAULT '{}';"#)]),
    // блокировка на телефоне: включена ли у учётки, мобильна ли сессия, последняя отметка «на экране»
    // блокировка на телефоне (screenlock.py): ключи passkey учётки; id — credential id (base64url)
    (7, &[("", r#"ALTER TABLE users ADD COLUMN screen_lock INTEGER NOT NULL DEFAULT 0;
ALTER TABLE sessions ADD COLUMN mobile INTEGER NOT NULL DEFAULT 0;
ALTER TABLE sessions ADD COLUMN seen REAL;"#),
        ("PASSKEY_TABLES", PASSKEY_TABLES)]),
    // очередь удаления файлов: не удалившийся или недописанный файл не теряет свой путь
    // очередь удаления файлов (media.py): путь media, чьей строки уже (удаление) или ещё (запись) нет.
    // user_id — без ссылки на users: удаление учётки путь не уносит, файл доудалится, когда шара вернётся
    (8, &[("PURGE_TABLES", PURGE_TABLES)]),
    // индексы: файлы по учётке, идущие ответы
    // файлы учётки — по user_id: «Хранилище», стирание истории и каскад удаления учётки шли полным
    // просмотром media; идущие ответы — частичным индексом: предел chat.USER_STREAMS считает их на
    // каждом ходу и без него читал бы всю переписку пользователя
    (9, &[("INDEXES_9", r#"CREATE INDEX media_user ON media(user_id);
CREATE INDEX messages_streaming ON messages(chat_id) WHERE status = 'streaming';
"#)]),
    // паспорт подключения: проверка адреса, ключа и возможностей моделей
    // паспорт подключения (checks.py): итог «Проверить» JSON; смена адреса, вида или токена его обнуляет
    (10, &[("PASSPORT_10", r#"ALTER TABLE connections ADD COLUMN passport TEXT;
"#)]),
    // правки расшифровки; вложение чата из расшифровки
    // правки расшифровки (JSON поверх файла итога, transcripts.py) и расшифровка, из которой сделано
    // вложение чата (без ссылки на transcripts: запись удаляют, вложение остаётся в диалоге)
    (11, &[("EDITS_11", r#"ALTER TABLE transcripts ADD COLUMN edits TEXT;
ALTER TABLE attachments ADD COLUMN source_transcript_id TEXT;
"#)]),
    // фото: пресеты учётки, индекс картинок по исходнику
    // фото (presets.py, images.py): пресеты учётки — настройки, а не история (стирание истории их не
    // трогает, удаление учётки — каскадом); картинки по исходнику — «Варианты» просмотра
    (12, &[("PHOTO_12", r#"CREATE TABLE presets(id TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
        section TEXT NOT NULL, name TEXT NOT NULL, params TEXT NOT NULL, created REAL NOT NULL);
CREATE INDEX presets_user ON presets(user_id, section);
CREATE INDEX images_user_source ON images(user_id, source_media_id);
"#)]),
    // поиск по истории: документы, FTS5 и триггеры; текст расшифровок
    // поиск по истории (search.py): документ — промпт, название диалога, сообщение, отправленный документ,
    // расшифровка (имя и текст), озвучка; part — '' у записей разделов, у чата — 'title', id сообщения или
    // вложения. Индекс держат триггеры таблиц истории — верен и при прежнем коде (откат install.sh).
    // FTS5 — с внешним содержимым: удаление и фильтры идут по индексам search_docs, а не просмотром FTS.
    // prefix='1 2 3' — индексы начал слов: без них snippet() по «к»* сливает списки позиций всех слов на «к»
    // на каждую строку выдачи (150 000 разных слов — 1,4 с в цикле событий).
    // transcripts.text — реплики с правками одной строкой (transcripts.py; старым — фон backfill_text)
    (13, &[("SEARCH_13", r#"ALTER TABLE transcripts ADD COLUMN text TEXT;
CREATE TABLE search_docs(id INTEGER PRIMARY KEY, section TEXT NOT NULL, item TEXT NOT NULL, part TEXT NOT NULL,
            user_id INTEGER NOT NULL, model TEXT, created REAL NOT NULL, body TEXT NOT NULL);
CREATE UNIQUE INDEX search_docs_key ON search_docs(section, item, part);
CREATE INDEX search_docs_user ON search_docs(user_id, created);
CREATE INDEX search_docs_part ON search_docs(part);
CREATE VIRTUAL TABLE search USING fts5(body, content='search_docs', content_rowid='id',
            tokenize='unicode61 remove_diacritics 2', prefix='1 2 3');
CREATE TRIGGER search_docs_ai AFTER INSERT ON search_docs BEGIN
  INSERT INTO search(rowid, body) VALUES (new.id, replace(replace(new.body, 'ё', 'е'), 'Ё', 'Е')); END;
CREATE TRIGGER search_docs_ad AFTER DELETE ON search_docs BEGIN
  INSERT INTO search(search, rowid, body) VALUES ('delete', old.id, replace(replace(old.body, 'ё', 'е'), 'Ё', 'Е')); END;
INSERT INTO search_docs(section, item, part, user_id, model, created, body)
SELECT 'photo', id, '', user_id, model, created, prompt FROM images
UNION ALL SELECT 'video', id, '', user_id, 'wan', created, prompt FROM videos
UNION ALL SELECT 'chat', id, 'title', user_id, model, created, title FROM chats WHERE title IS NOT NULL
UNION ALL SELECT 'chat', m.chat_id, m.id, c.user_id, m.model, m.created, m.content
            FROM messages m JOIN chats c ON c.id = m.chat_id WHERE m.status != 'streaming'
UNION ALL SELECT 'chat', m.chat_id, a.id, a.user_id, m.model, m.created, a.name || ' ' || substr(a.text, 1, 200000)
            FROM attachments a JOIN messages m ON m.id = a.message_id WHERE a.kind = 'document' AND a.text IS NOT NULL
UNION ALL SELECT 'transcribe', id, '', user_id, model, created, name || ' ' || substr(COALESCE(text, ''), 1, 200000)
            FROM transcripts
UNION ALL SELECT 'speech', id, '', user_id, model, created, text FROM speeches;
CREATE TRIGGER search_images_ai AFTER INSERT ON images BEGIN
  INSERT INTO search_docs(section, item, part, user_id, model, created, body) VALUES ('photo', new.id, '', new.user_id, new.model, new.created, new.prompt); END;
CREATE TRIGGER search_images_ad AFTER DELETE ON images BEGIN
  DELETE FROM search_docs WHERE section = 'photo' AND item = old.id; END;
CREATE TRIGGER search_videos_ai AFTER INSERT ON videos BEGIN
  INSERT INTO search_docs(section, item, part, user_id, model, created, body) VALUES ('video', new.id, '', new.user_id, 'wan', new.created, new.prompt); END;
CREATE TRIGGER search_videos_au AFTER UPDATE OF prompt ON videos WHEN old.prompt IS NOT new.prompt BEGIN
  DELETE FROM search_docs WHERE section = 'video' AND item = old.id;
  INSERT INTO search_docs(section, item, part, user_id, model, created, body) VALUES ('video', new.id, '', new.user_id, 'wan', new.created, new.prompt); END;
CREATE TRIGGER search_videos_ad AFTER DELETE ON videos BEGIN
  DELETE FROM search_docs WHERE section = 'video' AND item = old.id; END;
CREATE TRIGGER search_chats_ai AFTER INSERT ON chats WHEN new.title IS NOT NULL BEGIN
  INSERT INTO search_docs(section, item, part, user_id, model, created, body) VALUES ('chat', new.id, 'title', new.user_id, new.model, new.created, new.title); END;
CREATE TRIGGER search_chats_au AFTER UPDATE OF title, model ON chats
  WHEN old.title IS NOT new.title OR old.model IS NOT new.model BEGIN
  DELETE FROM search_docs WHERE section = 'chat' AND item = old.id AND part = 'title';
  INSERT INTO search_docs(section, item, part, user_id, model, created, body)
  SELECT 'chat', new.id, 'title', new.user_id, new.model, new.created, new.title WHERE new.title IS NOT NULL; END;
CREATE TRIGGER search_chats_ad AFTER DELETE ON chats BEGIN
  DELETE FROM search_docs WHERE section = 'chat' AND item = old.id; END;
CREATE TRIGGER search_messages_ai AFTER INSERT ON messages WHEN new.status != 'streaming' BEGIN
  INSERT INTO search_docs(section, item, part, user_id, model, created, body) SELECT 'chat', new.chat_id, new.id, c.user_id, new.model, new.created, new.content FROM chats c WHERE c.id = new.chat_id; END;
CREATE TRIGGER search_messages_au AFTER UPDATE OF content, status ON messages
  WHEN old.status != 'streaming' OR new.status != 'streaming' BEGIN
  DELETE FROM search_docs WHERE section = 'chat' AND item = old.chat_id AND part = old.id;
  INSERT INTO search_docs(section, item, part, user_id, model, created, body) SELECT 'chat', new.chat_id, new.id, c.user_id, new.model, new.created, new.content FROM chats c WHERE c.id = new.chat_id AND new.status != 'streaming'; END;
CREATE TRIGGER search_messages_ad AFTER DELETE ON messages BEGIN
  DELETE FROM search_docs WHERE section = 'chat' AND item = old.chat_id AND part = old.id; END;
CREATE TRIGGER search_attachments_ai AFTER INSERT ON attachments
  WHEN new.message_id IS NOT NULL AND new.kind = 'document' AND new.text IS NOT NULL BEGIN
  INSERT INTO search_docs(section, item, part, user_id, model, created, body) SELECT 'chat', m.chat_id, new.id, new.user_id, m.model, m.created, new.name || ' ' || substr(new.text, 1, 200000) FROM messages m WHERE m.id = new.message_id; END;
CREATE TRIGGER search_attachments_au AFTER UPDATE OF message_id ON attachments
  WHEN old.message_id IS NULL AND new.message_id IS NOT NULL AND new.kind = 'document' AND new.text IS NOT NULL BEGIN
  INSERT INTO search_docs(section, item, part, user_id, model, created, body) SELECT 'chat', m.chat_id, new.id, new.user_id, m.model, m.created, new.name || ' ' || substr(new.text, 1, 200000) FROM messages m WHERE m.id = new.message_id; END;
CREATE TRIGGER search_attachments_ad AFTER DELETE ON attachments WHEN old.message_id IS NOT NULL BEGIN
  DELETE FROM search_docs WHERE part = old.id AND section = 'chat'; END;
CREATE TRIGGER search_transcripts_ai AFTER INSERT ON transcripts BEGIN
  INSERT INTO search_docs(section, item, part, user_id, model, created, body) VALUES ('transcribe', new.id, '', new.user_id, new.model, new.created, new.name || ' ' || substr(COALESCE(new.text, ''), 1, 200000)); END;
CREATE TRIGGER search_transcripts_au AFTER UPDATE OF name, text ON transcripts
  WHEN old.name IS NOT new.name OR old.text IS NOT new.text BEGIN
  DELETE FROM search_docs WHERE section = 'transcribe' AND item = old.id;
  INSERT INTO search_docs(section, item, part, user_id, model, created, body) VALUES ('transcribe', new.id, '', new.user_id, new.model, new.created, new.name || ' ' || substr(COALESCE(new.text, ''), 1, 200000)); END;
CREATE TRIGGER search_transcripts_ad AFTER DELETE ON transcripts BEGIN
  DELETE FROM search_docs WHERE section = 'transcribe' AND item = old.id; END;
CREATE TRIGGER search_speeches_ai AFTER INSERT ON speeches BEGIN
  INSERT INTO search_docs(section, item, part, user_id, model, created, body) VALUES ('speech', new.id, '', new.user_id, new.model, new.created, new.text); END;
CREATE TRIGGER search_speeches_ad AFTER DELETE ON speeches BEGIN
  DELETE FROM search_docs WHERE section = 'speech' AND item = old.id; END;
CREATE TRIGGER search_users_ad AFTER DELETE ON users BEGIN
  DELETE FROM search_docs WHERE user_id = old.id; END;
"#)]),
    // интернет в чате: кнопка и подтверждение диалога, ключ Exa учётки, шаги инструментов ответа
    // интернет в чате (web.py, спека 2026-10-21-studio-chat-internet, 6.1): кнопка «Интернет» диалога, время
    // подтверждения «расшифровка и Exa» (NULL — не было), ключ Exa учётки шифром security.encrypt (NULL — нет;
    // настройка, а не история), шаги инструментов ответа ассистента JSON (NULL — без инструментов)
    (14, &[("INTERNET_14", r#"ALTER TABLE chats ADD COLUMN web INTEGER NOT NULL DEFAULT 0;
ALTER TABLE chats ADD COLUMN web_consent REAL;
ALTER TABLE users ADD COLUMN exa_key BLOB;
ALTER TABLE messages ADD COLUMN tools TEXT;
"#)]),
    // кнопка «Рассуждение» диалога, рассуждение ответа и его длительность
    // кнопка «Рассуждение» (chat.py, спека 2026-10-22-studio-chat-tools-badge-reasoning, 4.2): включена ли у диалога,
    // рассуждение ответа ассистента текстом и его длительность в секундах (NULL — не было или не показывалось)
    (15, &[("THINKING_15", r#"ALTER TABLE chats ADD COLUMN thinking INTEGER NOT NULL DEFAULT 0;
ALTER TABLE messages ADD COLUMN reasoning TEXT;
ALTER TABLE messages ADD COLUMN reasoning_sec REAL;
"#)]),
    // распознавание: документы и страницы, поиск по ним; srvllm — в разделе ocr
    // распознавание (ocr.py, спека 2026-10-27-studio-ocr-design, 6.3 и 6.7): документ — `scans` (state — queued,
    // working, cancelling, done, error, cancelled; origin — раздел или вложение чата, attachment_id без ссылки на
    // attachments: вложение удаляют, документ остаётся; text — весь текст по готовности, для поиска), страницы —
    // `scan_pages`, n — номер страницы исходника с 1 (PDF диапазоном — с первой выбранной; свой user_id —
    // media.referenced). Поиск — триггерами, как у расшифровки; текст скана,
    // который раннер дописал во вложение уже после хода, — в поиск чата `search_attachments_text` (строка — заново:
    // у прямого подключения ход уходит с готовым текстом, и строка уже есть). Каждое
    // подключение srvllm — в разделе ocr с hunyuan-ocr, умолчание — наименьшее (как шаг 4): скан в чате работает
    // сразу после выкладки. У новой базы (SCHEMA) подключений нет — вставки пусты
    (16, &[("OCR_16", r#"CREATE TABLE scans(id TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
      connection_id INTEGER, model TEXT NOT NULL, name TEXT NOT NULL, source_media_id TEXT,
      origin TEXT NOT NULL CHECK (origin IN ('section','chat')), attachment_id TEXT,
      pages INTEGER NOT NULL, done_pages INTEGER NOT NULL DEFAULT 0, state TEXT NOT NULL, detail TEXT NOT NULL,
      text TEXT, created REAL NOT NULL, finished REAL);
CREATE TABLE scan_pages(scan_id TEXT NOT NULL REFERENCES scans ON DELETE CASCADE,
      user_id INTEGER NOT NULL, n INTEGER NOT NULL, media_id TEXT,
      state TEXT NOT NULL CHECK (state IN ('waiting','done','failed','layer','blank')),
      text TEXT, detail TEXT, PRIMARY KEY (scan_id, n));
CREATE INDEX scans_user_created ON scans(user_id, created);
CREATE INDEX scans_attachment ON scans(attachment_id);
CREATE INDEX scans_state ON scans(state);
CREATE TRIGGER search_scans_ai AFTER INSERT ON scans BEGIN
  INSERT INTO search_docs(section, item, part, user_id, model, created, body) VALUES ('ocr', new.id, '', new.user_id, new.model, new.created, new.name || ' ' || substr(COALESCE(new.text, ''), 1, 200000)); END;
CREATE TRIGGER search_scans_au AFTER UPDATE OF name, text ON scans
  WHEN old.name IS NOT new.name OR old.text IS NOT new.text BEGIN
  DELETE FROM search_docs WHERE section = 'ocr' AND item = old.id;
  INSERT INTO search_docs(section, item, part, user_id, model, created, body) VALUES ('ocr', new.id, '', new.user_id, new.model, new.created, new.name || ' ' || substr(COALESCE(new.text, ''), 1, 200000)); END;
CREATE TRIGGER search_scans_ad AFTER DELETE ON scans BEGIN
  DELETE FROM search_docs WHERE section = 'ocr' AND item = old.id; END;
CREATE TRIGGER search_attachments_text AFTER UPDATE OF text ON attachments
  WHEN new.message_id IS NOT NULL AND new.kind = 'document' AND old.text IS NOT new.text BEGIN
  DELETE FROM search_docs WHERE part = old.id AND section = 'chat';
  INSERT INTO search_docs(section, item, part, user_id, model, created, body) SELECT 'chat', m.chat_id, new.id, new.user_id, m.model, m.created, new.name || ' ' || substr(new.text, 1, 200000) FROM messages m WHERE m.id = new.message_id AND new.text IS NOT NULL; END;
INSERT INTO section_links(user_id, section, connection_id, models, created)
SELECT user_id, 'ocr', id, '["hunyuan-ocr"]', created FROM connections WHERE kind = 'srvllm';
INSERT INTO section_defaults(user_id, section, connection_id, model)
SELECT user_id, 'ocr', MIN(connection_id), 'hunyuan-ocr' FROM section_links WHERE section = 'ocr' GROUP BY user_id;
"#)]),
    // PIN блокировки на телефоне: хеш PIN учётки и счёт неверных
    // PIN блокировки на телефоне (screenlock.py, спека 2026-10-28-studio-lock-pin, 6.1): хеш PIN учётки
    // (security.hash_password; NULL — не задан) и неверные PIN подряд во всех её сессиях
    (17, &[("PIN_17", r#"ALTER TABLE users ADD COLUMN pin_hash TEXT;
ALTER TABLE users ADD COLUMN pin_fails INTEGER NOT NULL DEFAULT 0;
"#)]),
    // перевод: записи и куски, поиск по ним (связи раздела translate — sections.adopt при старте)
    // перевод (translate.py, спека 2026-10-28-studio-translator-design, 6.7 и 6.8): запись — `translations` (kind —
    // текст, файл, снимок; name — у текста начало первой строки исходника, у файла и снимка — имя файла; scan_id —
    // документ «Сканов» без ссылки; source — NULL, пока исходник не известен; text — склейка готовых кусков, пишется
    // в конце задания), куски — `translation_parts` с n от 1 (у снимка — блок, box — JSON [x1, y1, x2, y2] в долях
    // 0…1000). Поиск — триггерами: имя, исходник и перевод (каждый — первые INDEX_CHARS). Связи раздела translate
    // ставит код при старте (sections.adopt): список разрешённых адресов в SQL не виден
    (18, &[("TRANSLATE_18", r#"CREATE TABLE translations(id TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
      kind TEXT NOT NULL CHECK (kind IN ('text','file','photo')), connection_id INTEGER, model TEXT NOT NULL,
      source_lang TEXT NOT NULL, target_lang TEXT NOT NULL, detected_lang TEXT, result_lang TEXT,
      name TEXT NOT NULL, source_media_id TEXT, scan_id TEXT, source TEXT, text TEXT,
      parts INTEGER NOT NULL DEFAULT 0, done_parts INTEGER NOT NULL DEFAULT 0,
      state TEXT NOT NULL, detail TEXT NOT NULL, created REAL NOT NULL, finished REAL);
CREATE TABLE translation_parts(translation_id TEXT NOT NULL REFERENCES translations ON DELETE CASCADE,
      n INTEGER NOT NULL, source TEXT NOT NULL, sep TEXT NOT NULL DEFAULT '', box TEXT, text TEXT,
      state TEXT NOT NULL CHECK (state IN ('waiting','done','failed')), detail TEXT, PRIMARY KEY (translation_id, n));
CREATE INDEX translations_user_created ON translations(user_id, created);
CREATE INDEX translations_state ON translations(state);
CREATE TRIGGER search_translations_ai AFTER INSERT ON translations BEGIN
  INSERT INTO search_docs(section, item, part, user_id, model, created, body) VALUES ('translate', new.id, '', new.user_id, new.model, new.created, new.name || ' ' || substr(COALESCE(new.source, ''), 1, 200000) || ' ' || substr(COALESCE(new.text, ''), 1, 200000)); END;
CREATE TRIGGER search_translations_au AFTER UPDATE OF name, source, text ON translations
  WHEN old.name IS NOT new.name OR old.source IS NOT new.source OR old.text IS NOT new.text BEGIN
  DELETE FROM search_docs WHERE section = 'translate' AND item = old.id;
  INSERT INTO search_docs(section, item, part, user_id, model, created, body) VALUES ('translate', new.id, '', new.user_id, new.model, new.created, new.name || ' ' || substr(COALESCE(new.source, ''), 1, 200000) || ' ' || substr(COALESCE(new.text, ''), 1, 200000)); END;
CREATE TRIGGER search_translations_ad AFTER DELETE ON translations BEGIN
  DELETE FROM search_docs WHERE section = 'translate' AND item = old.id; END;
"#)]),
    // Claude Code: компьютеры с мостом, история подключений, чаты студии, подписки push
    // Claude Code (agents.py, bridge.py, claude_code.py, push.py; спека 2026-10-28-studio-claude-code-design, 6.1 и 6.8):
    // агент — компьютер с мостом (key_hash — security.digest ключа устройства, сам ключ не хранится; has_pin,
    // projects_root, cc_version — что сказал мост при входе). События подключений — только добавляются (agent_id и
    // agent_name без ссылки: компьютер отзывают, история остаётся), «Удалить всю историю» их не трогает. code_chats —
    // слой студии поверх сессий машины (сессия — на компьютере, здесь только отметка и состояние). Подписка push живёт,
    // пока жива сессия студии, что её завела. id компьютера — AUTOINCREMENT: id отозванного не достаётся новому
    // (им ключуются agent_events без ссылки, память службы и адреса push `code/<id>/…`)
    (19, &[("CODE_19", r#"CREATE TABLE agents(id INTEGER PRIMARY KEY AUTOINCREMENT,
       user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE, name TEXT NOT NULL, key_hash TEXT NOT NULL UNIQUE,
       has_pin INTEGER NOT NULL DEFAULT 0, projects_root TEXT, cc_version TEXT, created REAL NOT NULL, last_seen REAL);
CREATE INDEX agents_user ON agents(user_id);
CREATE TABLE agent_events(id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
       agent_id INTEGER NOT NULL, agent_name TEXT NOT NULL, created REAL NOT NULL,
       kind TEXT NOT NULL CHECK (kind IN ('enroll','revoke','online','offline','open','pin_ok','pin_fail','session_start')),
       device TEXT, ip TEXT);
CREATE INDEX agent_events_user ON agent_events(user_id, id);
CREATE TABLE code_chats(id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
       agent_id INTEGER NOT NULL REFERENCES agents ON DELETE CASCADE, project TEXT NOT NULL, session_id TEXT NOT NULL,
       state TEXT NOT NULL CHECK (state IN ('open','closed')), created REAL NOT NULL, updated REAL NOT NULL,
       UNIQUE (agent_id, session_id));
CREATE INDEX code_chats_user ON code_chats(user_id, created);
CREATE TABLE push_subs(endpoint TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
       digest TEXT NOT NULL REFERENCES sessions ON DELETE CASCADE, p256dh TEXT NOT NULL, auth TEXT NOT NULL,
       created REAL NOT NULL);
CREATE INDEX push_subs_user ON push_subs(user_id);
CREATE INDEX push_subs_digest ON push_subs(digest);
"#)]),
    // Claude Code: рабочее место учётки — вкладки проектов, компьютер панели, открытый проект и вид
    // рабочее место раздела Claude Code (workspace.py; спека 2026-10-29-studio-code-workspace-design, 6.8): вкладки
    // каждого проекта (tabs — JSON-список UUID сессий по порядку, active — одна из них; touched — когда проект открывали:
    // сверх предела уходит самый давний) и место учётки (компьютер панели, открытый проект и вид). Только id — ни имён
    // компьютеров и проектов, ни названий сессий. Отзыв компьютера уносит его вкладки, а место и панель с ним пустеют
    (20, &[("CODE_20", r#"CREATE TABLE code_tabs(user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
       agent_id INTEGER NOT NULL REFERENCES agents ON DELETE CASCADE, project TEXT NOT NULL,
       tabs TEXT NOT NULL DEFAULT '[]', active TEXT, touched REAL NOT NULL, PRIMARY KEY (agent_id, project));
CREATE INDEX code_tabs_user ON code_tabs(user_id, touched);
CREATE TABLE code_place(user_id INTEGER PRIMARY KEY REFERENCES users ON DELETE CASCADE,
       panel_id INTEGER REFERENCES agents ON DELETE SET NULL, agent_id INTEGER REFERENCES agents ON DELETE SET NULL,
       project TEXT, view TEXT NOT NULL DEFAULT 'chat' CHECK (view IN ('chat','files','git')));
"#)]),
    (21, &[("CODE_21", r#"ALTER TABLE code_chats ADD COLUMN engine TEXT NOT NULL DEFAULT 'claude'
CHECK (engine IN ('claude', 'codex'));
"#)]),
    (22, &[("CODE_22", r#"ALTER TABLE users ADD COLUMN code_defaults TEXT NOT NULL DEFAULT '{}';"#)]),
    // Расширение CHECK помощников. На code_chats нет входящих FK; идентификаторы, отметки, индекс и
    // каскад удаления сохраняются. Старый код продолжает читать прежние столбцы после отката.
    (23, &[("CODE_23", r#"CREATE TABLE code_chats_23(id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
       agent_id INTEGER NOT NULL REFERENCES agents ON DELETE CASCADE, project TEXT NOT NULL, session_id TEXT NOT NULL,
       state TEXT NOT NULL CHECK (state IN ('open','closed')), created REAL NOT NULL, updated REAL NOT NULL,
       engine TEXT NOT NULL DEFAULT 'claude' CHECK (engine IN ('claude', 'codex', 'opencode')),
       UNIQUE (agent_id, session_id));
INSERT INTO code_chats_23 SELECT id, user_id, agent_id, project, session_id, state, created, updated, engine FROM code_chats;
DROP TABLE code_chats;
ALTER TABLE code_chats_23 RENAME TO code_chats;
CREATE INDEX code_chats_user ON code_chats(user_id, created);
"#)]),
    (24, &[("LOCK_24", r#"ALTER TABLE users ADD COLUMN screen_lock_sections TEXT NOT NULL DEFAULT '["*"]';
ALTER TABLE users ADD COLUMN screen_lock_timeout INTEGER NOT NULL DEFAULT 60;
ALTER TABLE users ADD COLUMN computer_pin_timeout INTEGER NOT NULL DEFAULT 10800;
"#)]),
    (25, &[("CODE_25", r#"ALTER TABLE users ADD COLUMN code_quick_actions TEXT;"#)]),
    // Cleaner contexts survive restarts. Deletion queues retain only an encrypted credential snapshot
    // bound to the original address, so deleting a user or connection cannot strand remote originals.
    (26, &[("CLEANER_26", r#"
ALTER TABLE connections ADD COLUMN cleaner INTEGER NOT NULL DEFAULT 0;
ALTER TABLE messages ADD COLUMN cleaner_raw TEXT;
CREATE TABLE cleaner_contexts(id TEXT PRIMARY KEY, user_id INTEGER NOT NULL, resource TEXT NOT NULL,
       item_id TEXT NOT NULL, connection_id INTEGER NOT NULL, remote_id TEXT NOT NULL,
       base_url TEXT NOT NULL, token_enc BLOB NOT NULL, created REAL NOT NULL,
       UNIQUE(resource, item_id, connection_id));
CREATE TABLE cleaner_deletions(id TEXT PRIMARY KEY, user_id INTEGER NOT NULL, remote_id TEXT NOT NULL,
       base_url TEXT NOT NULL, token_enc BLOB NOT NULL, queued REAL NOT NULL, retry_at REAL NOT NULL DEFAULT 0);
CREATE TRIGGER cleaner_context_delete BEFORE DELETE ON cleaner_contexts BEGIN
  INSERT OR IGNORE INTO cleaner_deletions(id, user_id, remote_id, base_url, token_enc, queued)
     VALUES(old.id, old.user_id, old.remote_id, old.base_url, old.token_enc, old.created);
END;
CREATE TRIGGER cleaner_chat_delete AFTER DELETE ON chats BEGIN
  DELETE FROM cleaner_contexts WHERE resource = 'chat' AND item_id = old.id;
END;
CREATE TRIGGER cleaner_translation_delete AFTER DELETE ON translations BEGIN
  DELETE FROM cleaner_contexts WHERE resource = 'translate' AND item_id = old.id;
END;
CREATE TRIGGER cleaner_user_delete AFTER DELETE ON users BEGIN
  DELETE FROM cleaner_contexts WHERE user_id = old.id;
END;
CREATE TRIGGER cleaner_connection_delete AFTER DELETE ON connections BEGIN
  DELETE FROM cleaner_contexts WHERE connection_id = old.id;
END;
"#)]),
    (27, &[("TIMEZONE_27", r#"ALTER TABLE users ADD COLUMN timezone TEXT NOT NULL DEFAULT 'Europe/Moscow';"#)]),
    (28, &[("CODE_28", r#"CREATE TABLE code_attention(
       agent_id INTEGER NOT NULL REFERENCES agents ON DELETE CASCADE,
       project TEXT NOT NULL, chat TEXT NOT NULL, revision TEXT NOT NULL, finished REAL NOT NULL,
       seen INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(agent_id, chat));"#)]),
    (29, &[("NTFY_29", r#"CREATE TABLE ntfy_settings(
       user_id INTEGER PRIMARY KEY REFERENCES users ON DELETE CASCADE,
       server TEXT NOT NULL, topic TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 0, token_enc BLOB);"#)]),
    (30, &[("NTFY_30", r#"CREATE TABLE ntfy_devices(
       digest TEXT PRIMARY KEY REFERENCES sessions ON DELETE CASCADE,
       user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
       server TEXT NOT NULL, topic TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 0, token_enc BLOB);
CREATE INDEX ntfy_devices_user ON ntfy_devices(user_id);
INSERT INTO ntfy_devices(digest, user_id, server, topic, enabled, token_enc)
SELECT s.digest, s.user_id, n.server, substr(n.topic, 1, 31) || '-' || lower(hex(randomblob(16))), 0, n.token_enc
FROM sessions s JOIN ntfy_settings n ON n.user_id = s.user_id;
UPDATE ntfy_settings SET enabled = 0;"#)]),
    // Message ids deliberately remain as tombstones after regeneration removes an answer.
    // The owning chat (including history cleanup) removes the acknowledgement itself.
    (31, &[("CHAT_31", r#"CREATE TABLE chat_turn_requests(
       chat_id TEXT NOT NULL REFERENCES chats ON DELETE CASCADE, request_id TEXT NOT NULL,
       fingerprint TEXT NOT NULL, user_message_id TEXT NOT NULL, assistant_message_id TEXT NOT NULL,
       PRIMARY KEY(chat_id, request_id));"#)]),
    (32, &[("S06_32", r#"ALTER TABLE connections ADD COLUMN s06 INTEGER NOT NULL DEFAULT 0;"#)]),
    (33, &[("SHARES_33", r#"CREATE TABLE chat_shares(
       id TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
       chat_id TEXT REFERENCES chats ON DELETE CASCADE,
       agent_id INTEGER REFERENCES agents ON DELETE CASCADE, project TEXT, session_id TEXT, engine TEXT,
       token_hash TEXT NOT NULL UNIQUE, token_enc BLOB NOT NULL, pin_hash TEXT NOT NULL,
       snapshot TEXT NOT NULL, created REAL NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
       attempt_until REAL NOT NULL DEFAULT 0);
CREATE UNIQUE INDEX chat_shares_chat ON chat_shares(chat_id);
CREATE UNIQUE INDEX chat_shares_agent ON chat_shares(agent_id, project, session_id, engine);
CREATE TABLE chat_share_visitors(
       digest TEXT PRIMARY KEY, share_id TEXT NOT NULL REFERENCES chat_shares ON DELETE CASCADE,
       expires REAL NOT NULL);
CREATE INDEX chat_share_visitors_share ON chat_share_visitors(share_id);
CREATE TABLE chat_share_files(
       share_id TEXT NOT NULL REFERENCES chat_shares ON DELETE CASCADE,
       media_id TEXT NOT NULL REFERENCES media ON DELETE CASCADE,
       PRIMARY KEY(share_id, media_id));
CREATE TABLE chat_share_attempts(ip_hash TEXT PRIMARY KEY, attempts INTEGER NOT NULL, until REAL NOT NULL);
"#)]),
    // сессии учётки (создана, вид устройства, активность) и журнал безопасности
    // сессии учётки и журнал безопасности (account.py, security_log.py): у сессии — когда создана, грубый вид
    // устройства по User-Agent при входе ('phone' | 'computer', строку UA не храним) и последняя отметка
    // активности (seen обнуляет запирание, а список сессий показывает и запертые). Прежний код этих столбцов не
    // пишет — у его сессий NULL. Журнал только добавляется (security_log.record), без текстов; kind без CHECK:
    // новый вид события не требует шага схемы. Уходит с учёткой; «Удалить всю историю» его не трогает
    (34, &[("SECURITY_34", r#"ALTER TABLE sessions ADD COLUMN created REAL;
ALTER TABLE sessions ADD COLUMN device TEXT;
ALTER TABLE sessions ADD COLUMN active REAL;
CREATE TABLE security_events(id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
       created REAL NOT NULL, kind TEXT NOT NULL, detail TEXT, device TEXT, session TEXT, ip TEXT);
CREATE INDEX security_events_user ON security_events(user_id, id);
"#)]),
    // причина отказа ответа чата
    // причина отказа ответа чата словами (chat._finish): после перечитывания видно, почему ответа нет; прежний код
    // столбец не читает (выбирает по именам или `*` со словарём строк)
    (35, &[("CHAT_35", r#"ALTER TABLE messages ADD COLUMN error TEXT;"#)]),
    // ссылки «Поделиться»: снимок шифром, срок, счётчики; свёрнутые неудачи журнала; сброс пароля администратором
    // ссылки «Поделиться» и хвосты безопасности учётки (chat_shares.py, security_log.py, account.py):
    // - `chat_shares.sealed` — снимок шифром STUDIO_DATA_KEY (security.encrypt). В прежнем столбце `snapshot` новый код
    // держит заглушку `chat_shares.PLACEHOLDER` (JSON без переписки): прежний код (откат) покажет её вместо снимка.
    // Снимки, записанные открытым текстом (до шага или прежним кодом после отката), шифрует `chat_shares.seal()` при
    // старте службы. `expires` — срок ссылки (NULL — бессрочно), `views`/`viewed` — открытия по верному PIN,
    // `fails` — все неверные PIN ссылки (без окна): `chat_shares.FAILS_MAX` отзывает ссылку;
    // - `security_events.count`/`first` — свёрнутые повторы неудач (security_log.NOISY): одна строка на вид, адрес и
    // подробность с числом и временем первой; прежний код пишет строки без них (count = 1);
    // - `users.password_reset` — когда пароль сбросил администратор: студия предлагает владельцу аварийный выход.
    (36, &[("SHARES_36", r#"ALTER TABLE chat_shares ADD COLUMN sealed BLOB;
ALTER TABLE chat_shares ADD COLUMN expires REAL;
ALTER TABLE chat_shares ADD COLUMN views INTEGER NOT NULL DEFAULT 0;
ALTER TABLE chat_shares ADD COLUMN viewed REAL;
ALTER TABLE chat_shares ADD COLUMN fails INTEGER NOT NULL DEFAULT 0;
ALTER TABLE security_events ADD COLUMN count INTEGER NOT NULL DEFAULT 1;
ALTER TABLE security_events ADD COLUMN first REAL;
ALTER TABLE users ADD COLUMN password_reset REAL;
"#)]),
    // Краткие сведения сессии без исходного User-Agent; имя задаёт владелец, ip — последний адрес клиента.
    (37, &[("DEVICES_37", r#"ALTER TABLE sessions ADD COLUMN browser TEXT;
ALTER TABLE sessions ADD COLUMN os TEXT;
ALTER TABLE sessions ADD COLUMN model TEXT;
ALTER TABLE sessions ADD COLUMN label TEXT;
ALTER TABLE sessions ADD COLUMN ip TEXT;
"#)]),
    (38, &[("PROJECTS_38", r#"CREATE TABLE project_members(
       agent_id INTEGER NOT NULL REFERENCES agents ON DELETE CASCADE, project TEXT NOT NULL,
       user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE, created REAL NOT NULL,
       PRIMARY KEY(agent_id, project, user_id));
CREATE INDEX project_members_user ON project_members(user_id, agent_id);
CREATE TABLE code_member_tabs(user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
       agent_id INTEGER NOT NULL REFERENCES agents ON DELETE CASCADE, project TEXT NOT NULL,
       tabs TEXT NOT NULL DEFAULT '[]', active TEXT, touched REAL NOT NULL,
       PRIMARY KEY(user_id, agent_id, project));
"#)]),
    // история подключений: выдача и отзыв доступа к проекту
    // выдача и отзыв доступа к проекту — в истории подключений компьютера (project_access): CHECK видов шире, как
    // CODE_23 у code_chats. Входящих FK у agent_events нет; id, строки и индекс сохраняются. Прежний код пишет свои
    // виды, а новые показывает как есть (`member_add`, `member_remove`)
    (39, &[("AGENT_EVENTS_39", r#"CREATE TABLE agent_events_39(id INTEGER PRIMARY KEY,
       user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
       agent_id INTEGER NOT NULL, agent_name TEXT NOT NULL, created REAL NOT NULL,
       kind TEXT NOT NULL CHECK (kind IN ('enroll','revoke','online','offline','open','pin_ok','pin_fail','session_start',
                                          'member_add','member_remove')),
       device TEXT, ip TEXT);
INSERT INTO agent_events_39 SELECT id, user_id, agent_id, agent_name, created, kind, device, ip FROM agent_events;
DROP TABLE agent_events;
ALTER TABLE agent_events_39 RENAME TO agent_events;
CREATE INDEX agent_events_user ON agent_events(user_id, id);
"#)]),
    // NULL — только у прежних учёток до обязательного подтверждения почты.
    (40, &[("EMAIL_40", r#"ALTER TABLE users ADD COLUMN email TEXT COLLATE NOCASE;
ALTER TABLE users ADD COLUMN email_codes INTEGER NOT NULL DEFAULT 0;
CREATE UNIQUE INDEX users_email ON users(email) WHERE email IS NOT NULL;
CREATE TABLE invitations(id TEXT PRIMARY KEY, email TEXT NOT NULL COLLATE NOCASE UNIQUE,
       comment TEXT NOT NULL DEFAULT '', is_admin INTEGER NOT NULL DEFAULT 0,
       invited_by INTEGER REFERENCES users ON DELETE SET NULL, created REAL NOT NULL,
       expires REAL NOT NULL, token_hash TEXT UNIQUE, accepted REAL, revoked REAL,
       user_id INTEGER REFERENCES users ON DELETE SET NULL, sent INTEGER NOT NULL DEFAULT 0);
CREATE TABLE email_tokens(digest TEXT PRIMARY KEY, kind TEXT NOT NULL,
       user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE, email TEXT NOT NULL,
       password_stamp TEXT NOT NULL, secret_hash TEXT, next TEXT NOT NULL DEFAULT '',
       created REAL NOT NULL, expires REAL NOT NULL, attempts INTEGER NOT NULL DEFAULT 0);
CREATE INDEX email_tokens_user ON email_tokens(user_id, kind);
CREATE TABLE email_limits(key TEXT PRIMARY KEY, started REAL NOT NULL, count INTEGER NOT NULL);
"#)]),
    // Происхождение нового чата известно до первой метки моста. Прежние строки используют метку сессии.
    (41, &[("CODE_41", r#"ALTER TABLE code_chats ADD COLUMN origin TEXT NOT NULL DEFAULT 'other'
    CHECK (origin IN ('studio', 'other'));
"#)]),
    // Each voice keeps its selected reference in the old columns for rollback compatibility.
    (42, &[("VOICE_42", r#"CREATE TABLE voice_samples(id TEXT PRIMARY KEY,
       voice_id TEXT NOT NULL REFERENCES voices ON DELETE CASCADE,
       user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
       ref_text TEXT NOT NULL, media_id TEXT NOT NULL, duration REAL NOT NULL, created REAL NOT NULL);
CREATE INDEX voice_samples_voice ON voice_samples(voice_id, created, id);
CREATE INDEX voice_samples_user ON voice_samples(user_id);
INSERT INTO voice_samples SELECT id, id, user_id, ref_text, media_id, duration, created FROM voices;
CREATE TRIGGER voices_sample_ai AFTER INSERT ON voices BEGIN
  INSERT INTO voice_samples VALUES(NEW.id, NEW.id, NEW.user_id, NEW.ref_text, NEW.media_id, NEW.duration, NEW.created);
END;
"#)]),
    (43, &[("MCP_43", r#"CREATE TABLE mcp_servers(id INTEGER PRIMARY KEY AUTOINCREMENT,
       user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
       name TEXT NOT NULL, url TEXT NOT NULL, secret_enc TEXT NOT NULL,
       enabled INTEGER NOT NULL DEFAULT 1);
CREATE INDEX mcp_servers_user ON mcp_servers(user_id);
ALTER TABLE chats ADD COLUMN mcp_ids TEXT NOT NULL DEFAULT '[]';
"#)]),
    (44, &[("MEDIA_44", r#"ALTER TABLE videos ADD COLUMN model TEXT NOT NULL DEFAULT 'wan';"#)]),
    // Старые озвучки — отдельные чаты; время начала копируется в продолжения и переживает удаление первой записи.
    (45, &[("SPEECH_45", r#"
ALTER TABLE speeches ADD COLUMN chat_id TEXT;
ALTER TABLE speeches ADD COLUMN chat_created REAL;
ALTER TABLE speeches ADD COLUMN voice_name TEXT NOT NULL DEFAULT '';
UPDATE speeches SET chat_id = id, chat_created = created,
  voice_name = COALESCE((SELECT name FROM voices WHERE voices.id = speeches.voice
                        AND voices.user_id = speeches.user_id), voice);
CREATE INDEX speeches_user_chat ON speeches(user_id, chat_id, created, id);
CREATE INDEX speeches_user_chat_created ON speeches(user_id, chat_created, chat_id);
CREATE TRIGGER speeches_chat_ai AFTER INSERT ON speeches WHEN new.chat_id IS NULL BEGIN
  UPDATE speeches SET chat_id = new.id, chat_created = new.created,
    voice_name = COALESCE((SELECT name FROM voices WHERE id = new.voice AND user_id = new.user_id), new.voice)
    WHERE id = new.id;
END;
CREATE TRIGGER search_speeches_au AFTER UPDATE OF text ON speeches WHEN old.text IS NOT new.text BEGIN
  DELETE FROM search_docs WHERE section = 'speech' AND item = old.id;
  INSERT INTO search_docs(section, item, part, user_id, model, created, body) VALUES ('speech', new.id, '', new.user_id, new.model, new.created, new.text);
END;
"#)]),
    (46, &[("AGENT_PLATFORM_46", r#"ALTER TABLE agents ADD COLUMN platform TEXT CHECK (platform IN ('win32','darwin','linux'));
"#)]),
    (47, &[("F5_TTS_47", r#"
UPDATE section_links SET models = json_insert(models, '$[#]', 'f5-tts')
WHERE section = 'speech'
  AND connection_id IN (SELECT id FROM connections WHERE kind = 'srvllm')
  AND EXISTS (SELECT 1 FROM json_each(models) WHERE value = 'qwen3-tts')
  AND NOT EXISTS (SELECT 1 FROM json_each(models) WHERE value = 'f5-tts');
"#)]),
    (48, &[("PROJECT_MIRRORS_48", r#"CREATE TABLE project_mirrors(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source INTEGER NOT NULL REFERENCES agents ON DELETE CASCADE,
    project TEXT NOT NULL,
    destination INTEGER NOT NULL REFERENCES agents ON DELETE CASCADE,
    root TEXT NOT NULL,
    name_key TEXT NOT NULL,
    location BLOB NOT NULL,
    baseline BLOB,
    synced REAL,
    UNIQUE(destination, root, name_key)
);
CREATE INDEX project_mirrors_source ON project_mirrors(source, project);
"#)]),
    // id подключения не переходит к новому после удаления
    // id подключения — AUTOINCREMENT, как у `agents`: id удалённого не достаётся новому, и `connection_id` истории
    // (без FK) не начинает указывать на чужой адрес. Пересборка: DROP при foreign_keys=ON каскадом удаляет
    // `section_links`/`section_defaults` — их строки переживают шаг во временных копиях; триггер Cleaner — заново.
    (49, &[("CONNECTIONS_49", r#"CREATE TABLE connections_49(id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
            name TEXT NOT NULL, kind TEXT NOT NULL CHECK (kind IN ('openai','srvllm')),
            base_url TEXT NOT NULL, token_enc BLOB NOT NULL, sections TEXT NOT NULL, created REAL NOT NULL,
            server_only INTEGER NOT NULL DEFAULT 0, passport TEXT, cleaner INTEGER NOT NULL DEFAULT 0,
            s06 INTEGER NOT NULL DEFAULT 0);
INSERT INTO connections_49(id, user_id, name, kind, base_url, token_enc, sections, created, server_only, passport,
                           cleaner, s06)
SELECT id, user_id, name, kind, base_url, token_enc, sections, created, server_only, passport, cleaner, s06
  FROM connections;
CREATE TEMP TABLE links_49 AS SELECT * FROM section_links;
CREATE TEMP TABLE defaults_49 AS SELECT * FROM section_defaults;
DROP TABLE connections;
ALTER TABLE connections_49 RENAME TO connections;
INSERT INTO section_links SELECT * FROM temp.links_49;
INSERT INTO section_defaults SELECT * FROM temp.defaults_49;
DROP TABLE temp.links_49;
DROP TABLE temp.defaults_49;
CREATE TRIGGER cleaner_connection_delete AFTER DELETE ON connections BEGIN
  DELETE FROM cleaner_contexts WHERE connection_id = old.id;
END;
"#)]),
    // модель ролика в поиске — из videos.model
    // модель ролика в поиске — из `videos.model` (шаг 44 добавил столбец, а триггеры шага 13 писали литерал 'wan')
    (50, &[("SEARCH_VIDEOS_50", r#"DROP TRIGGER search_videos_ai;
DROP TRIGGER search_videos_au;
CREATE TRIGGER search_videos_ai AFTER INSERT ON videos BEGIN
  INSERT INTO search_docs(section, item, part, user_id, model, created, body) VALUES ('video', new.id, '', new.user_id, new.model, new.created, new.prompt); END;
CREATE TRIGGER search_videos_au AFTER UPDATE OF prompt, model ON videos
  WHEN old.prompt IS NOT new.prompt OR old.model IS NOT new.model BEGIN
  DELETE FROM search_docs WHERE section = 'video' AND item = old.id;
  INSERT INTO search_docs(section, item, part, user_id, model, created, body) VALUES ('video', new.id, '', new.user_id, new.model, new.created, new.prompt); END;
UPDATE search_docs SET model = (SELECT v.model FROM videos v WHERE v.id = search_docs.item)
 WHERE section = 'video' AND EXISTS (SELECT 1 FROM videos v WHERE v.id = search_docs.item);
"#)]),
    // язык уведомлений push и ntfy устройства
    // язык уведомлений устройства — язык интерфейса его страницы (push.py, ntfy.py): прежний код вставляет без столбца,
    // строки до шага и его вставки — 'ru'
    (51, &[("NOTIFY_LANG_51", r#"ALTER TABLE push_subs ADD COLUMN lang TEXT NOT NULL DEFAULT 'ru' CHECK (lang IN ('ru', 'en'));
ALTER TABLE ntfy_devices ADD COLUMN lang TEXT NOT NULL DEFAULT 'ru' CHECK (lang IN ('ru', 'en'));
"#)]),
    // озвучка: время постановки в очередь, прежний звук на время повторной озвучки, модель в поиске
    // озвучка (speeches.py): время постановки в очередь — очередь и «В работе» по нему, место в чате — по `created`;
    // прежние поля и звук записи на время повторной озвучки — отказ и отмена их возвращают; поиск видит смену модели
    (52, &[("SPEECH_52", r#"ALTER TABLE speeches ADD COLUMN queued REAL;
ALTER TABLE speeches ADD COLUMN previous TEXT;
ALTER TABLE speeches ADD COLUMN previous_media_id TEXT;
DROP TRIGGER search_speeches_au;
CREATE TRIGGER search_speeches_au AFTER UPDATE OF text, model ON speeches
  WHEN old.text IS NOT new.text OR old.model IS NOT new.model BEGIN
  DELETE FROM search_docs WHERE section = 'speech' AND item = old.id;
  INSERT INTO search_docs(section, item, part, user_id, model, created, body) VALUES ('speech', new.id, '', new.user_id, new.model, new.created, new.text); END;
UPDATE search_docs SET model = (SELECT s.model FROM speeches s WHERE s.id = search_docs.item)
 WHERE section = 'speech' AND EXISTS (SELECT 1 FROM speeches s WHERE s.id = search_docs.item);
"#)]),
    // название чата «Агентов» у ссылки «Поделиться» (шифром)
    // название чата «Агентов» у ссылки «Поделиться» — шифром STUDIO_DATA_KEY, для списка «Доступы и ссылки» владельца
    // (account.access): название обычного чата берётся из `chats`, а чат «Агентов» в базе студии не хранится.
    // Прежний код столбец не читает и не пишет; ссылки до шага — без названия
    (53, &[("SHARES_53", r#"ALTER TABLE chat_shares ADD COLUMN label BLOB;
"#)]),
    // «непрочитано» «Агентов» — у каждой учётки своё
    // «непрочитано» «Агентов» — у каждой учётки своё (code_attention.py): просмотренная ревизия завершения по
    // пользователю; общий `code_attention.seen` переходит владельцу и участникам проекта и дальше пишется для отката
    (54, &[("CODE_54", r#"CREATE TABLE code_attention_seen(
       agent_id INTEGER NOT NULL, chat TEXT NOT NULL,
       user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
       revision TEXT NOT NULL, PRIMARY KEY(agent_id, chat, user_id),
       FOREIGN KEY(agent_id, chat) REFERENCES code_attention(agent_id, chat) ON DELETE CASCADE);
INSERT INTO code_attention_seen(agent_id, chat, user_id, revision)
SELECT c.agent_id, c.chat, a.user_id, c.revision FROM code_attention c JOIN agents a ON a.id = c.agent_id
 WHERE c.seen = 1
UNION SELECT c.agent_id, c.chat, m.user_id, c.revision FROM code_attention c
  JOIN project_members m ON m.agent_id = c.agent_id AND m.project = c.project WHERE c.seen = 1;
"#)]),
    // NULL owner denotes a Studio-wide integration. Keep ids and their high-water marks across the rebuild.
    (55, &[("SHARED_55", r#"CREATE TEMP TABLE integration_sequences_55 AS
  SELECT name, seq FROM sqlite_sequence WHERE name IN ('connections', 'mcp_servers');
CREATE TABLE connections_55(id INTEGER PRIMARY KEY AUTOINCREMENT,
       user_id INTEGER REFERENCES users ON DELETE CASCADE,
       name TEXT NOT NULL, kind TEXT NOT NULL CHECK (kind IN ('openai','srvllm')),
       base_url TEXT NOT NULL, token_enc BLOB NOT NULL, sections TEXT NOT NULL, created REAL NOT NULL,
       server_only INTEGER NOT NULL DEFAULT 0, passport TEXT, cleaner INTEGER NOT NULL DEFAULT 0,
       s06 INTEGER NOT NULL DEFAULT 0, CHECK (user_id IS NOT NULL OR server_only = 1));
INSERT INTO connections_55 SELECT * FROM connections;
CREATE TABLE section_links_55(user_id INTEGER REFERENCES users ON DELETE CASCADE, section TEXT NOT NULL,
       connection_id INTEGER NOT NULL REFERENCES connections_55 ON DELETE CASCADE, models TEXT NOT NULL,
       created REAL NOT NULL, PRIMARY KEY (user_id, section, connection_id));
INSERT INTO section_links_55 SELECT * FROM section_links ORDER BY rowid;
CREATE TEMP TABLE defaults_55 AS SELECT * FROM section_defaults;
DROP TABLE section_links;
DROP TABLE connections;
ALTER TABLE connections_55 RENAME TO connections;
ALTER TABLE section_links_55 RENAME TO section_links;
CREATE UNIQUE INDEX section_links_shared ON section_links(section, connection_id) WHERE user_id IS NULL;
INSERT INTO section_defaults SELECT * FROM temp.defaults_55;
DROP TABLE temp.defaults_55;
CREATE TRIGGER cleaner_connection_delete AFTER DELETE ON connections BEGIN
  DELETE FROM cleaner_contexts WHERE connection_id = old.id;
END;
CREATE TABLE mcp_servers_55(id INTEGER PRIMARY KEY AUTOINCREMENT,
       user_id INTEGER REFERENCES users ON DELETE CASCADE,
       name TEXT NOT NULL, url TEXT NOT NULL, secret_enc TEXT NOT NULL,
       enabled INTEGER NOT NULL DEFAULT 1);
INSERT INTO mcp_servers_55 SELECT * FROM mcp_servers;
DROP TABLE mcp_servers;
ALTER TABLE mcp_servers_55 RENAME TO mcp_servers;
CREATE INDEX mcp_servers_user ON mcp_servers(user_id);
DELETE FROM sqlite_sequence WHERE name IN ('connections', 'mcp_servers');
INSERT INTO sqlite_sequence SELECT * FROM temp.integration_sequences_55;
DROP TABLE temp.integration_sequences_55;
"#)]),
    // группы доступа к общим API моделей, MCP и инструментам MCP
    // группы доступа к общему (access.py): правило на общее подключение или MCP (`tool = ''`) и на инструмент MCP;
    // правило без групп — только администраторам. Правила уходят вместе с подключением или сервером (id не повторяются).
    // Прежний код таблицы не читает: закрытое становится общим для всех — перед откатом `access.ROLLBACK_56` прячет
    // закрытое в `access_rollback` (в обычной работе пуста), после возврата вперёд `access.FORWARD_56` возвращает
    // `name_key` — `name.strip().casefold()`: NOCASE SQLite складывает только латиницу, «Медиа» и «медиа» — нет.
    (56, &[("ACCESS_56", r#"CREATE TABLE access_groups(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL,
       name_key TEXT NOT NULL UNIQUE, created REAL NOT NULL);
CREATE TABLE access_group_members(group_id INTEGER NOT NULL REFERENCES access_groups ON DELETE CASCADE,
       user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE, PRIMARY KEY (group_id, user_id));
CREATE INDEX access_group_members_user ON access_group_members(user_id);
CREATE TABLE access_rules(id INTEGER PRIMARY KEY AUTOINCREMENT,
       kind TEXT NOT NULL CHECK (kind IN ('connection', 'mcp')), item_id INTEGER NOT NULL,
       tool TEXT NOT NULL DEFAULT '', CHECK (kind = 'mcp' OR tool = ''), UNIQUE (kind, item_id, tool));
CREATE TABLE access_rule_groups(rule_id INTEGER NOT NULL REFERENCES access_rules ON DELETE CASCADE,
       group_id INTEGER NOT NULL REFERENCES access_groups ON DELETE CASCADE, PRIMARY KEY (rule_id, group_id));
CREATE TRIGGER access_rules_connection_delete AFTER DELETE ON connections BEGIN
  DELETE FROM access_rules WHERE kind = 'connection' AND item_id = old.id;
END;
CREATE TRIGGER access_rules_mcp_delete AFTER DELETE ON mcp_servers BEGIN
  DELETE FROM access_rules WHERE kind = 'mcp' AND item_id = old.id;
END;
CREATE TABLE access_rollback(kind TEXT NOT NULL CHECK (kind IN ('connection', 'mcp')), item_id INTEGER NOT NULL,
       token_enc BLOB, enabled INTEGER, PRIMARY KEY (kind, item_id));
"#)]),
    // профили подключений, роли диалога, состояние MCP диалога, загрузки вложений на MCP
    // возможности источников: профиль подключения (системный текст, параметры, подсказки), роли диалога (умолчания
    // администратора и библиотека учётки), состояние MCP диалога (выключенные общие и инструменты, согласие на передачу
    // файлов `{sid: stamp}`), загрузки вложений и медиа диалога (`chat_media`: звук и видео) на MCP (`stamp` —
    // `security.digest(secret_enc)`), политика инструментов общего MCP (`open_world`, `confirm`; NULL — как у
    // сервера). К `connections` и `mcp_servers` — только триггеры: таблицы
    // пересобирались на шаге 55. Прежний код новые таблицы и столбцы не читает; его вставки получают умолчания.
    (57, &[("CAPABILITIES_57", r#"CREATE TABLE connection_profiles(connection_id INTEGER PRIMARY KEY,
       system_text TEXT NOT NULL DEFAULT '', params TEXT NOT NULL DEFAULT '{}',
       suggestions TEXT NOT NULL DEFAULT '[]', updated REAL NOT NULL);
CREATE TRIGGER connection_profiles_delete AFTER DELETE ON connections BEGIN
  DELETE FROM connection_profiles WHERE connection_id = old.id;
END;
CREATE TABLE role_defaults(id INTEGER PRIMARY KEY AUTOINCREMENT,
       lang TEXT NOT NULL DEFAULT 'ru' CHECK (lang IN ('ru','en')), name TEXT NOT NULL, text TEXT NOT NULL,
       position INTEGER NOT NULL, builtin TEXT, created REAL, updated REAL);
CREATE TABLE chat_roles(id TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
       name TEXT NOT NULL, text TEXT NOT NULL, position INTEGER NOT NULL, origin INTEGER, created REAL, updated REAL);
CREATE INDEX chat_roles_user ON chat_roles(user_id, position);
ALTER TABLE users ADD COLUMN roles_seeded REAL;
ALTER TABLE chats ADD COLUMN role_id TEXT;
ALTER TABLE chats ADD COLUMN mcp_off TEXT NOT NULL DEFAULT '[]';
ALTER TABLE chats ADD COLUMN mcp_tools_off TEXT NOT NULL DEFAULT '{}';
CREATE TRIGGER chat_roles_delete AFTER DELETE ON chat_roles BEGIN
  UPDATE chats SET role_id = NULL WHERE role_id = old.id;
END;
CREATE TABLE mcp_uploads(attachment_id TEXT NOT NULL REFERENCES attachments ON DELETE CASCADE,
       server_id INTEGER NOT NULL, artifact_id TEXT NOT NULL, path TEXT NOT NULL, stamp TEXT NOT NULL,
       created REAL NOT NULL, PRIMARY KEY (attachment_id, server_id));
CREATE TRIGGER mcp_uploads_server_delete AFTER DELETE ON mcp_servers BEGIN
  DELETE FROM mcp_uploads WHERE server_id = old.id;
END;
ALTER TABLE chats ADD COLUMN mcp_file_consent TEXT NOT NULL DEFAULT '{}';
CREATE TABLE mcp_tool_policy(server_id INTEGER NOT NULL, tool TEXT NOT NULL,
       open_world INTEGER CHECK (open_world IN (0,1)), confirm TEXT, PRIMARY KEY (server_id, tool));
CREATE TRIGGER mcp_tool_policy_server_delete AFTER DELETE ON mcp_servers BEGIN
  DELETE FROM mcp_tool_policy WHERE server_id = old.id;
END;
CREATE TABLE chat_media(id TEXT PRIMARY KEY, chat_id TEXT NOT NULL REFERENCES chats ON DELETE CASCADE,
       user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE, name TEXT NOT NULL, mime TEXT NOT NULL,
       size INTEGER NOT NULL, media_id TEXT NOT NULL, created REAL NOT NULL);
CREATE INDEX chat_media_chat ON chat_media(chat_id);
CREATE TABLE mcp_media_uploads(chat_media_id TEXT NOT NULL REFERENCES chat_media ON DELETE CASCADE,
       server_id INTEGER NOT NULL, artifact_id TEXT NOT NULL, path TEXT NOT NULL, stamp TEXT NOT NULL,
       created REAL NOT NULL, PRIMARY KEY (chat_media_id, server_id));
CREATE TRIGGER mcp_media_uploads_server_delete AFTER DELETE ON mcp_servers BEGIN
  DELETE FROM mcp_media_uploads WHERE server_id = old.id;
END;
"#)]),
    // ждущие ответы и список дел, корзина, ссылки на файлы, защищённые MCP, память, базы знаний, язык речи
    // таблицы с корзиной (`deleted` — время переноса, NULL — запись на месте); список — `trash.TABLES`
    // раздел поиска записи корзины: запись в корзине уходит из поиска (у чата — с сообщениями и вложениями: их `item` —
    // id чата)
    // ждущий ответ хода (`chat_pending`: подтверждение инструмента или вопрос модели; `view` — вид карточки отдельным
    // шифром, выдача сообщений не расшифровывает payload) и список дел ответа
    // (`messages.todo`, JSON); память учётки (`user_memory.text_enc` — шифром) и её выключатель; корзина;
    // личные ссылки на файлы MCP (`file_links`: хеш токена, путь и имя — шифром, `stamp` — подпись секрета сервера,
    // размер и mtime файла при создании — ссылка ведёт к файлу, а не к пути);
    // «защищённый источник» MCP и отметка диалога о его срабатывании; базы знаний (`user_id NULL` — общая, закрытая
    // группами `kb_rules`), документы базы или большого вложения диалога, куски с FTS5 и вектором; язык расшифровки и
    // озвучки (NULL — авто, как раньше). FTS кусков — с внешним содержимым и заменой «ё» на «е», как индекс поиска
    // (`YO`): запрос к `kb_fts` сворачивается так же. К `mcp_servers` — только столбец: таблица пересобиралась на шаге 55.
    // Прежний код новые таблицы и столбцы не читает, его вставки получают умолчания; записи корзины он показывает как
    // обычные — перед откатом `trash.ROLLBACK_58`.
    (58, &[("REMAINING_58", r#"CREATE TABLE chat_pending(id TEXT PRIMARY KEY,
       chat_id TEXT NOT NULL REFERENCES chats ON DELETE CASCADE,
       message_id TEXT NOT NULL REFERENCES messages ON DELETE CASCADE,
       kind TEXT NOT NULL CHECK (kind IN ('confirm','ask')), payload TEXT NOT NULL, view TEXT NOT NULL DEFAULT '',
       created REAL NOT NULL,
       resolved REAL, outcome TEXT CHECK (outcome IN ('run','refuse','answer','superseded','expired')));
CREATE INDEX chat_pending_open ON chat_pending(chat_id) WHERE resolved IS NULL;
ALTER TABLE messages ADD COLUMN todo TEXT;
ALTER TABLE users ADD COLUMN memory_on INTEGER NOT NULL DEFAULT 0;
CREATE TABLE user_memory(id TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
       text_enc TEXT NOT NULL, created REAL NOT NULL);
CREATE INDEX user_memory_user ON user_memory(user_id);
CREATE TABLE file_links(id TEXT PRIMARY KEY, token_hash TEXT NOT NULL UNIQUE,
       user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
       server_id INTEGER NOT NULL REFERENCES mcp_servers ON DELETE CASCADE, stamp TEXT NOT NULL,
       path_enc TEXT NOT NULL, name_enc TEXT NOT NULL, size INTEGER, mtime REAL, created REAL NOT NULL,
       expires REAL NOT NULL, revoked REAL);
CREATE INDEX file_links_user ON file_links(user_id);
ALTER TABLE mcp_servers ADD COLUMN protected INTEGER NOT NULL DEFAULT 0;
ALTER TABLE chats ADD COLUMN protected_used INTEGER NOT NULL DEFAULT 0;
CREATE TABLE knowledge_bases(id TEXT PRIMARY KEY, user_id INTEGER REFERENCES users ON DELETE CASCADE,
       name TEXT NOT NULL, created REAL NOT NULL, deleted REAL);
CREATE TABLE kb_documents(id TEXT PRIMARY KEY, kb_id TEXT REFERENCES knowledge_bases ON DELETE CASCADE,
       attachment_id TEXT REFERENCES attachments ON DELETE CASCADE,
       user_id INTEGER REFERENCES users ON DELETE CASCADE, name TEXT NOT NULL, chars INTEGER NOT NULL DEFAULT 0,
       state TEXT NOT NULL CHECK (state IN ('queued','ready','error')), created REAL NOT NULL, deleted REAL,
       CHECK ((kb_id IS NULL) <> (attachment_id IS NULL)));
CREATE INDEX kb_documents_kb ON kb_documents(kb_id);
CREATE INDEX kb_documents_attachment ON kb_documents(attachment_id);
CREATE TABLE kb_chunks(id INTEGER PRIMARY KEY, doc_id TEXT NOT NULL REFERENCES kb_documents ON DELETE CASCADE,
       n INTEGER NOT NULL, text TEXT NOT NULL, vector BLOB);
CREATE INDEX kb_chunks_doc ON kb_chunks(doc_id, n);
CREATE VIRTUAL TABLE kb_fts USING fts5(text, content='kb_chunks', content_rowid='id',
       tokenize='unicode61 remove_diacritics 2');
CREATE TRIGGER kb_chunks_ai AFTER INSERT ON kb_chunks BEGIN
  INSERT INTO kb_fts(rowid, text) VALUES (new.id, replace(replace(new.text, 'ё', 'е'), 'Ё', 'Е')); END;
CREATE TRIGGER kb_chunks_ad AFTER DELETE ON kb_chunks BEGIN
  INSERT INTO kb_fts(kb_fts, rowid, text) VALUES ('delete', old.id, replace(replace(old.text, 'ё', 'е'), 'Ё', 'Е')); END;
CREATE TABLE kb_rules(kb_id TEXT NOT NULL REFERENCES knowledge_bases ON DELETE CASCADE,
       group_id INTEGER NOT NULL REFERENCES access_groups ON DELETE CASCADE, PRIMARY KEY (kb_id, group_id));
CREATE TABLE chat_kbs(chat_id TEXT NOT NULL REFERENCES chats ON DELETE CASCADE,
       kb_id TEXT NOT NULL REFERENCES knowledge_bases ON DELETE CASCADE, PRIMARY KEY (chat_id, kb_id));
ALTER TABLE transcripts ADD COLUMN language TEXT;
ALTER TABLE speeches ADD COLUMN language TEXT;
ALTER TABLE chats ADD COLUMN deleted REAL;
CREATE INDEX chats_trash ON chats(user_id, deleted) WHERE deleted IS NOT NULL;
ALTER TABLE images ADD COLUMN deleted REAL;
CREATE INDEX images_trash ON images(user_id, deleted) WHERE deleted IS NOT NULL;
ALTER TABLE videos ADD COLUMN deleted REAL;
CREATE INDEX videos_trash ON videos(user_id, deleted) WHERE deleted IS NOT NULL;
ALTER TABLE speeches ADD COLUMN deleted REAL;
CREATE INDEX speeches_trash ON speeches(user_id, deleted) WHERE deleted IS NOT NULL;
ALTER TABLE transcripts ADD COLUMN deleted REAL;
CREATE INDEX transcripts_trash ON transcripts(user_id, deleted) WHERE deleted IS NOT NULL;
ALTER TABLE scans ADD COLUMN deleted REAL;
CREATE INDEX scans_trash ON scans(user_id, deleted) WHERE deleted IS NOT NULL;
ALTER TABLE translations ADD COLUMN deleted REAL;
CREATE INDEX translations_trash ON translations(user_id, deleted) WHERE deleted IS NOT NULL;
ALTER TABLE voices ADD COLUMN deleted REAL;
CREATE INDEX voices_trash ON voices(user_id, deleted) WHERE deleted IS NOT NULL;
ALTER TABLE chat_media ADD COLUMN deleted REAL;
CREATE INDEX chat_media_trash ON chat_media(user_id, deleted) WHERE deleted IS NOT NULL;
CREATE INDEX knowledge_bases_trash ON knowledge_bases(user_id, deleted) WHERE deleted IS NOT NULL;
CREATE INDEX kb_documents_trash ON kb_documents(user_id, deleted) WHERE deleted IS NOT NULL;
CREATE TRIGGER search_chats_hide AFTER UPDATE OF deleted ON chats WHEN NEW.deleted IS NOT NULL BEGIN
  DELETE FROM search_docs WHERE section = 'chat' AND item = old.id; END;
CREATE TRIGGER search_images_hide AFTER UPDATE OF deleted ON images WHEN NEW.deleted IS NOT NULL BEGIN
  DELETE FROM search_docs WHERE section = 'photo' AND item = old.id; END;
CREATE TRIGGER search_videos_hide AFTER UPDATE OF deleted ON videos WHEN NEW.deleted IS NOT NULL BEGIN
  DELETE FROM search_docs WHERE section = 'video' AND item = old.id; END;
CREATE TRIGGER search_speeches_hide AFTER UPDATE OF deleted ON speeches WHEN NEW.deleted IS NOT NULL BEGIN
  DELETE FROM search_docs WHERE section = 'speech' AND item = old.id; END;
CREATE TRIGGER search_transcripts_hide AFTER UPDATE OF deleted ON transcripts WHEN NEW.deleted IS NOT NULL BEGIN
  DELETE FROM search_docs WHERE section = 'transcribe' AND item = old.id; END;
CREATE TRIGGER search_scans_hide AFTER UPDATE OF deleted ON scans WHEN NEW.deleted IS NOT NULL BEGIN
  DELETE FROM search_docs WHERE section = 'ocr' AND item = old.id; END;
CREATE TRIGGER search_translations_hide AFTER UPDATE OF deleted ON translations WHEN NEW.deleted IS NOT NULL BEGIN
  DELETE FROM search_docs WHERE section = 'translate' AND item = old.id; END;
"#)]),
    (59, &[("CODE_PINS_59", r#"ALTER TABLE code_place ADD COLUMN pinned_projects TEXT NOT NULL DEFAULT '[]';"#)]),
    (60, &[("TRANSCRIPT_PLAYBACK_60", r#"ALTER TABLE transcripts ADD COLUMN listen_media_id TEXT;"#)]),
    // корзина отдельных образцов голоса
    // корзина отдельных образцов голоса (trash.py): отметка — своей таблицей, не столбцом `voice_samples`: прежний код
    // вставляет образец без списка столбцов, и лишний столбец уронил бы его вставку. Вид `voice_sample_items` — образец
    // с `deleted`, как строка таблицы корзины; «Вернуть» (UPDATE вида `deleted = NULL`) снимает отметку триггером.
    // Образец, удалённый прежним кодом, уносит отметку каскадом; прежний код отметок не читает — перед откатом
    // `trash.ROLLBACK_61`.
    (61, &[("VOICE_TRASH_61", r#"CREATE TABLE voice_sample_trash(id TEXT PRIMARY KEY REFERENCES voice_samples ON DELETE CASCADE,
       deleted REAL NOT NULL);
CREATE INDEX voice_sample_trash_deleted ON voice_sample_trash(deleted);
CREATE VIEW voice_sample_items AS SELECT s.id, s.voice_id, s.user_id, s.ref_text, s.media_id, s.duration, s.created,
       t.deleted FROM voice_samples s LEFT JOIN voice_sample_trash t ON t.id = s.id;
CREATE TRIGGER voice_sample_items_restore INSTEAD OF UPDATE OF deleted ON voice_sample_items
       WHEN NEW.deleted IS NULL BEGIN
  DELETE FROM voice_sample_trash WHERE id = OLD.id;
END;
"#)]),
    // общий MCP: в диалоге по умолчанию или только вручную
    // общий MCP «В диалоге по умолчанию» (mcp_sources.dialog_servers): 0 — в диалог только вручную; прежний код столбец
    // не читает — такие серверы снова действуют во всех диалогах
    (62, &[("MCP_DEFAULT_62", r#"ALTER TABLE mcp_servers ADD COLUMN dialog_default INTEGER NOT NULL DEFAULT 1;"#)]),
    // зеркала группой копий: группы, копии, пары, перенесённые строки project_mirrors
    // зеркала группой равноправных копий (mirror_groups.py): группа — исключения шифром, копия — папка компьютера
    // (`project` — id проекта, `root` + `name_key` + `location` шифром — адрес; неизвестное — NULL; `held` шифром —
    // накопленные записи копии на её синхронизациях), пара — состояния двух копий на их последнюю синхронизацию
    // (шифром). Строки `project_mirrors` переносит `mirror_groups.adopt` при
    // старте, перенесённые — в `mirror_legacy`; сам `project_mirrors` не меняется. Прежний код новые таблицы не читает:
    // видит свои односторонние зеркала с прежними базами, его новые строки `adopt` перенесёт после возврата вперёд
    (63, &[("MIRROR_GROUPS_63", r#"CREATE TABLE mirror_groups(id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE, exclude BLOB);
CREATE TABLE mirror_copies(id INTEGER PRIMARY KEY AUTOINCREMENT,
    grp INTEGER NOT NULL REFERENCES mirror_groups ON DELETE CASCADE,
    agent INTEGER NOT NULL REFERENCES agents ON DELETE CASCADE,
    project TEXT, root TEXT, name_key TEXT, location BLOB, held BLOB, UNIQUE(agent, root, name_key));
CREATE INDEX mirror_copies_project ON mirror_copies(agent, project);
CREATE INDEX mirror_copies_grp ON mirror_copies(grp);
CREATE TABLE mirror_pairs(a INTEGER NOT NULL REFERENCES mirror_copies ON DELETE CASCADE,
    b INTEGER NOT NULL REFERENCES mirror_copies ON DELETE CASCADE,
    state_a BLOB, state_b BLOB, synced REAL, PRIMARY KEY(a, b), CHECK(a < b));
CREATE INDEX mirror_pairs_b ON mirror_pairs(b);
CREATE TABLE mirror_legacy(id INTEGER PRIMARY KEY);
"#)]),
    // четвёртый помощник «Агентов» — DeepSeek Harness
    // четвёртый помощник — DeepSeek Harness: CHECK `engine` шире, как CODE_23. На code_chats нет входящих FK, триггеров
    // и видов; id, все столбцы (и `origin` шага 41), индекс и каскады сохраняются. Прежний код пишет свои движки
    (64, &[("CODE_64", r#"CREATE TABLE code_chats_64(id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
       agent_id INTEGER NOT NULL REFERENCES agents ON DELETE CASCADE, project TEXT NOT NULL, session_id TEXT NOT NULL,
       state TEXT NOT NULL CHECK (state IN ('open','closed')), created REAL NOT NULL, updated REAL NOT NULL,
       engine TEXT NOT NULL DEFAULT 'claude' CHECK (engine IN ('claude', 'codex', 'opencode', 'deepseek')),
       origin TEXT NOT NULL DEFAULT 'other' CHECK (origin IN ('studio', 'other')),
       UNIQUE (agent_id, session_id));
INSERT INTO code_chats_64(id, user_id, agent_id, project, session_id, state, created, updated, engine, origin)
SELECT id, user_id, agent_id, project, session_id, state, created, updated, engine, origin FROM code_chats;
DROP TABLE code_chats;
ALTER TABLE code_chats_64 RENAME TO code_chats;
CREATE INDEX code_chats_user ON code_chats(user_id, created);
"#)]),
    // учётки Open WebUI
    // учётки Open WebUI внутри учётки Студии (owui.py): кто подключён (`who_enc`) и постоянная сессия (`secret_enc`) —
    // шифром `STUDIO_DATA_KEY`; пароль не хранится нигде. Прежний код таблицу не читает; учётка уходит с пользователем
    (65, &[("OWUI_65", r#"CREATE TABLE owui_accounts(id INTEGER PRIMARY KEY AUTOINCREMENT,
       user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
       label TEXT NOT NULL, base_url TEXT NOT NULL, who_enc BLOB NOT NULL, secret_enc BLOB NOT NULL, cert_pem TEXT,
       state TEXT NOT NULL DEFAULT 'ok' CHECK (state IN ('ok', 'relogin')), version TEXT,
       created REAL NOT NULL, used REAL);
CREATE INDEX owui_accounts_user ON owui_accounts(user_id);
"#)]),
    // внешние модели через шлюз Cleaner
    // внешние модели через шлюз Cleaner (cleaner_route.py): `connections.via_cleaner` — переключатель «Через Cleaner»,
    // `messages.cleaner_request` — «<id чата Cleaner>/<id запроса>» последнего запроса хода («Что получила модель»).
    // Прежний код столбцов не знает и отправил бы ход такого подключения провайдеру напрямую — перед откатом
    // `cleaner_route.ROLLBACK_66` прячет ключи этих подключений в `cleaner_rollback` (в обычной работе пуста), после
    // возврата вперёд `cleaner_route.FORWARD_66` возвращает.
    // Контекст нового вида (чат Cleaner диалога через шлюз, служебный ключ — заголовком `X-Cleaner-Key`) отмечен строкой
    // `cleaner_route_contexts` — своей таблицей: прежний код вставляет в `cleaner_contexts` без списка столбцов.
    // Триггер удаления переносит отметку в `cleaner_deletions.route`, по ней очередь шлёт ключ нужным заголовком.
    (66, &[("CLEANER_ROUTE_66", r#"ALTER TABLE connections ADD COLUMN via_cleaner INTEGER NOT NULL DEFAULT 0;
ALTER TABLE messages ADD COLUMN cleaner_request TEXT;
CREATE TABLE cleaner_rollback(connection_id INTEGER PRIMARY KEY, token_enc BLOB NOT NULL);
CREATE TABLE cleaner_route_contexts(id TEXT PRIMARY KEY);
ALTER TABLE cleaner_deletions ADD COLUMN route INTEGER NOT NULL DEFAULT 0;
DROP TRIGGER IF EXISTS cleaner_context_delete;
CREATE TRIGGER cleaner_context_delete BEFORE DELETE ON cleaner_contexts BEGIN
  INSERT OR IGNORE INTO cleaner_deletions(id, user_id, remote_id, base_url, token_enc, queued, route)
     VALUES(old.id, old.user_id, old.remote_id, old.base_url, old.token_enc, old.created,
            EXISTS(SELECT 1 FROM cleaner_route_contexts WHERE id = old.id));
  DELETE FROM cleaner_route_contexts WHERE id = old.id;
END;
"#)]),
    // Признак сохраняется вместе с переводом, даже если контекст Cleaner или подключение удалят.
    (67, &[("TRANSLATE_CLEANER_67", r#"ALTER TABLE translations ADD COLUMN cleaner_used INTEGER;
UPDATE translations SET cleaner_used = 1 WHERE EXISTS (
    SELECT 1 FROM cleaner_contexts c WHERE c.resource = 'translate' AND c.item_id = translations.id
    AND c.user_id = translations.user_id);
"#)]),
    // Загруженные Студией файлы до отправки. Обычные файлы и вложения отправленного сообщения удалить через Студию нельзя.
    (68, &[("OWUI_DRAFTS_68", r#"CREATE TABLE owui_file_drafts(
    account_id INTEGER NOT NULL REFERENCES owui_accounts(id) ON DELETE CASCADE,
    file_id TEXT NOT NULL, PRIMARY KEY(account_id, file_id));
"#)]),
    // ссылка «Поделиться» на расшифровку, перевод, скан, картинку и ролик
    // ссылка «Поделиться» на запись другого раздела (chat_shares.ITEMS): таблица и id записи. Окончательное удаление
    // записи уносит ссылку триггером (и прежним кодом); корзину и защиту учитывает `chat_shares.LIVE`. Снимок такой
    // ссылки несёт `messages` заглушки `chat_shares.PLACEHOLDER`: прежний код (откат) покажет её вместо записи
    (69, &[("SHARES_69", r#"ALTER TABLE chat_shares ADD COLUMN item_kind TEXT;
ALTER TABLE chat_shares ADD COLUMN item_id TEXT;
CREATE UNIQUE INDEX chat_shares_item ON chat_shares(item_kind, item_id);
CREATE TRIGGER chat_shares_transcripts_gone AFTER DELETE ON transcripts BEGIN
  DELETE FROM chat_shares WHERE item_kind = 'transcripts' AND item_id = old.id; END;
CREATE TRIGGER chat_shares_translations_gone AFTER DELETE ON translations BEGIN
  DELETE FROM chat_shares WHERE item_kind = 'translations' AND item_id = old.id; END;
CREATE TRIGGER chat_shares_scans_gone AFTER DELETE ON scans BEGIN
  DELETE FROM chat_shares WHERE item_kind = 'scans' AND item_id = old.id; END;
CREATE TRIGGER chat_shares_images_gone AFTER DELETE ON images BEGIN
  DELETE FROM chat_shares WHERE item_kind = 'images' AND item_id = old.id; END;
CREATE TRIGGER chat_shares_videos_gone AFTER DELETE ON videos BEGIN
  DELETE FROM chat_shares WHERE item_kind = 'videos' AND item_id = old.id; END;
"#)]),
    // приложение-аутентификатор и резервные коды; письмо о входе с нового устройства
    // второй фактор приложением-аутентификатором (totp.py): секрет — шифром `STUDIO_DATA_KEY`, `totp_step` — последний
    // принятый шаг 30 с (тот же код второй раз не принимается), резервные коды — sha256, каждый одноразовый;
    // `users.login_notice` — письмо о входе с нового устройства (auth.finish_login). Прежний код столбцов и таблицы не
    // читает: вход без второго фактора приложения (коды из письма — как были), письма о новом входе нет
    (70, &[("TOTP_70", r#"ALTER TABLE users ADD COLUMN totp_secret BLOB;
ALTER TABLE users ADD COLUMN totp_step INTEGER NOT NULL DEFAULT 0;
ALTER TABLE users ADD COLUMN login_notice INTEGER NOT NULL DEFAULT 1;
CREATE TABLE totp_backup(user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE, digest TEXT NOT NULL,
       PRIMARY KEY(user_id, digest));
"#)]),
    // варианты ответа чата: невыбранный вариант последнего ответа
    // Варианты ответа чата: «Ответить заново» не удаляет прежний ответ — он остаётся невыбранным (`unchosen` = 1);
    // варианты — ответы ассистента после одного сообщения пользователя, выбран один. Невыбранные бывают только у
    // последнего ответа диалога: новый ход их удаляет (chat.py). Прежний код столбца не знает и видит их подряд.
    (71, &[("VARIANTS_71", r#"ALTER TABLE messages ADD COLUMN unchosen INTEGER NOT NULL DEFAULT 0;
CREATE INDEX messages_unchosen ON messages(chat_id) WHERE unchosen = 1;
"#)]),
    // правленый текст страницы скана и распознанный рядом
    // правка распознанного текста страницы «Сканов» (ocr.edit_page): `text` — правленый (его берут выгрузки, «В чат»,
    // перевод, ссылка «Поделиться» и поиск), `recognized` — распознанный до первой правки, NULL — страницу не правили.
    // Прежний код столбец не читает: правленый текст для него — распознанный
    (72, &[("SCAN_EDITS_72", r#"ALTER TABLE scan_pages ADD COLUMN recognized TEXT;
"#)]),
    // глоссарий и тон перевода учётки
    // глоссарий и тон перевода учётки (translate.preferences): пары «термин → перевод» по порядку `n`, тон — ключ
    // `translate_text.TONES` или пусто. Прежний код их не читает: перевод без глоссария и тона
    (73, &[("GLOSSARY_73", r#"CREATE TABLE translate_glossary(user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
       n INTEGER NOT NULL, term TEXT NOT NULL, translation TEXT NOT NULL, PRIMARY KEY(user_id, n));
ALTER TABLE users ADD COLUMN translate_tone TEXT NOT NULL DEFAULT '';
"#)]),
    // рамки строк страниц скана для «PDF со слоем»
    // «PDF со слоем» скана (ocr.find_lines, ocr_pdf): `scan_pages.boxes` — строки страницы с рамками по ответу
    // `translate_spot.PROMPT` (JSON `[[текст, x1, y1, x2, y2], …]`, доли 0…1000 картинки страницы; `[]` — строк с
    // координатами нет), NULL — не искали; `scans.layer_prior` — документ снова в очереди ради рамок строк, JSON его
    // прежнего итога `{state, detail, finished}` (вернётся после поиска); NULL — обычный документ. Прежний код столбцы
    // не читает: ждущий поиск строк для него — распознавание, которому нечего распознавать, идущий — «прервано»
    (74, &[("SCAN_LAYER_74", r#"ALTER TABLE scan_pages ADD COLUMN boxes TEXT;
ALTER TABLE scans ADD COLUMN layer_prior TEXT;
"#)]),
    // о чём уведомлять устройство: виды, тихие часы, напоминание о ждущей карточке
    // о чём уведомлять устройство (push.muted, push.reminders): у сессии — снятые виды (`off`, JSON-список из
    // `push.KINDS`), тихие часы (минуты от полуночи по поясу учётки, оба NULL — без них) и интервал напоминания о ждущей
    // карточке «Агентов», мин (0 — не напоминать). Одна строка на оба канала (push и ntfy) этой сессии; прежний код
    // таблицу не читает — шлёт все виды и в любое время, строки уходят каскадом с сессией
    (75, &[("NOTIFY_PREFS_75", r#"CREATE TABLE notify_prefs(
       digest TEXT PRIMARY KEY REFERENCES sessions ON DELETE CASCADE,
       user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
       off TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(off)),
       quiet_from INTEGER CHECK (quiet_from BETWEEN 0 AND 1439), quiet_to INTEGER CHECK (quiet_to BETWEEN 0 AND 1439),
       remind INTEGER NOT NULL DEFAULT 30);
CREATE INDEX notify_prefs_user ON notify_prefs(user_id);
"#)]),
    // роль «Наблюдатель» и срок выдачи доступа к проекту
    // роль и срок выдачи доступа к проекту (project_access): `viewer` — только читающие просьбы, `expires` — время
    // истечения или NULL (бессрочно). Прежний код столбцов не читает: наблюдатель — снова соавтор, срок не действует
    (76, &[("PROJECT_ROLES_76", r#"ALTER TABLE project_members ADD COLUMN role TEXT NOT NULL DEFAULT 'editor'
       CHECK(role IN ('editor', 'viewer'));
ALTER TABLE project_members ADD COLUMN expires REAL;
"#)]),
    // «синхронизировать после хода» у копии зеркала
    // «Синхронизировать после хода» копии зеркала (project_mirrors.after_turn): после успешного хода в проекте этой
    // копии сервер сам сравнивает её с остальными копиями группы и отправляет изменения без конфликтов и удалений.
    // Прежний код столбец не читает: после ходов не синхронизирует, флажок сохраняется до возврата вперёд
    (77, &[("MIRROR_AUTO_77", r#"ALTER TABLE mirror_copies ADD COLUMN auto INTEGER NOT NULL DEFAULT 0;
"#)]),
    // ссылка приглашения, показанная администратором
    // ссылку приглашения показал администратор (email_accounts.show_link), а не отправило письмо: принятие пишет в
    // журнал новой учётки «почту вписал администратор». Прежний код столбец не читает: ссылка действует, отметки нет
    (78, &[("INVITE_LINK_78", r#"ALTER TABLE invitations ADD COLUMN manual INTEGER NOT NULL DEFAULT 0;
"#)]),
    // Вложение использовали в диалоге через Cleaner: внешний индекс и распознавание не получают его после смены модели.
    (79, &[("CLEANER_ATTACHMENTS_79", r#"ALTER TABLE attachments ADD COLUMN cleaner_used INTEGER NOT NULL DEFAULT 0;
UPDATE attachments SET cleaner_used = 1 WHERE message_id IN (
  SELECT id FROM messages WHERE chat_id IN (
    SELECT c.item_id FROM cleaner_contexts c JOIN cleaner_route_contexts r USING (id) WHERE c.resource = 'chat'
    UNION SELECT chat_id FROM messages WHERE cleaner_request IS NOT NULL
  )
);
"#)]),
    (80, &[("MCP_HISTORY_80", r#"ALTER TABLE chats ADD COLUMN mcp_model_sid INTEGER;
CREATE TABLE mcp_section_jobs (
    id TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
    section TEXT NOT NULL, server_id INTEGER NOT NULL, server TEXT NOT NULL,
    tool TEXT NOT NULL, model TEXT NOT NULL, prompt TEXT NOT NULL, created REAL NOT NULL,
    stamp TEXT NOT NULL, remote_id TEXT, status TEXT NOT NULL, result TEXT, error TEXT NOT NULL DEFAULT ''
);
CREATE INDEX mcp_section_history ON mcp_section_jobs(user_id, section, created DESC, id DESC);
CREATE INDEX mcp_section_pending ON mcp_section_jobs(created) WHERE remote_id IS NOT NULL;
CREATE TABLE mcp_section_files (
    job_id TEXT NOT NULL REFERENCES mcp_section_jobs ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
    media_id TEXT NOT NULL REFERENCES media ON DELETE CASCADE,
    PRIMARY KEY (job_id, media_id)
);
CREATE INDEX mcp_section_file_media ON mcp_section_files(user_id, media_id);
"#)]),
    (81, &[("LDAP_81", r#"ALTER TABLE users ADD COLUMN ldap_guid TEXT;
CREATE UNIQUE INDEX users_ldap_guid ON users(ldap_guid) WHERE ldap_guid IS NOT NULL;
"#)]),
    // навыки, токены и время ответа, пересказ, закрепление, параметры на модель, ссылки озвучки чата и Open WebUI
    // навыки (skills.py): умолчания администратора и библиотека учётки (образец — роли, шаг 57), отметка навыка, токены и
    // время ответа, пересказ, закрепление, «прочитано», уровень рассуждения диалога; параметры на модель и сведения о
    // модели подключения (без внешнего ключа: строки уносит триггер — после пересборки шага 55 к `connections` таблицы
    // привязаны триггером); ссылки «Поделиться» видов `speech_chats` и `owui` уходят с последней озвучкой чата и с учёткой
    (82, &[("SKILLS_82", r#"CREATE TABLE skill_defaults(id INTEGER PRIMARY KEY AUTOINCREMENT, builtin TEXT,
       lang TEXT NOT NULL CHECK (lang IN ('ru','en')), name TEXT NOT NULL, description TEXT NOT NULL DEFAULT '',
       text TEXT NOT NULL, scope TEXT NOT NULL CHECK (scope IN ('chat','agents','both')),
       quick INTEGER NOT NULL DEFAULT 0, parts INTEGER NOT NULL DEFAULT 0, position INTEGER NOT NULL);
CREATE TABLE skills(id TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
       origin TEXT, name TEXT NOT NULL, description TEXT NOT NULL DEFAULT '', text TEXT NOT NULL,
       scope TEXT NOT NULL CHECK (scope IN ('chat','agents','both')), quick INTEGER NOT NULL DEFAULT 0,
       parts INTEGER NOT NULL DEFAULT 0, position INTEGER NOT NULL, updated REAL NOT NULL);
CREATE INDEX skills_user ON skills(user_id, position);
ALTER TABLE users ADD COLUMN skills_seeded REAL;
ALTER TABLE messages ADD COLUMN skill TEXT;
ALTER TABLE messages ADD COLUMN usage TEXT;
ALTER TABLE messages ADD COLUMN gen_ms INTEGER;
ALTER TABLE messages ADD COLUMN total_ms INTEGER;
ALTER TABLE chats ADD COLUMN summary TEXT;
ALTER TABLE chats ADD COLUMN summary_upto TEXT;
ALTER TABLE chats ADD COLUMN summary_at REAL;
ALTER TABLE chats ADD COLUMN pinned INTEGER NOT NULL DEFAULT 0;
ALTER TABLE chats ADD COLUMN seen REAL;
UPDATE chats SET seen = updated;
ALTER TABLE chats ADD COLUMN effort TEXT CHECK (effort IN ('low','medium','high'));
ALTER TABLE connection_profiles ADD COLUMN model_params TEXT NOT NULL DEFAULT '{}';
CREATE TABLE model_facts(connection_id INTEGER NOT NULL, model TEXT NOT NULL, ratio REAL, window INTEGER,
       updated REAL NOT NULL, PRIMARY KEY (connection_id, model));
CREATE TRIGGER model_facts_connection_delete AFTER DELETE ON connections BEGIN
  DELETE FROM model_facts WHERE connection_id = old.id; END;
CREATE TRIGGER chat_shares_speech_chats_gone AFTER DELETE ON speeches
  WHEN NOT EXISTS (SELECT 1 FROM speeches WHERE chat_id = old.chat_id) BEGIN
  DELETE FROM chat_shares WHERE item_kind = 'speech_chats' AND item_id = old.chat_id; END;
CREATE TRIGGER chat_shares_owui_gone AFTER DELETE ON owui_accounts BEGIN
  DELETE FROM chat_shares WHERE item_kind = 'owui' AND item_id LIKE old.id || ':%'; END;
"#)]),
    (83, &[("TRANSCRIPT_CONSENT_83", r#"ALTER TABLE messages ADD COLUMN transcript_consent TEXT;"#)]),
    (84, &[("CHAT_PROJECTS_84", r#"
CREATE TABLE chat_projects(
    id TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
    name TEXT NOT NULL, description TEXT NOT NULL DEFAULT '', context TEXT NOT NULL DEFAULT '',
    memory_on INTEGER NOT NULL DEFAULT 1, inbox INTEGER NOT NULL DEFAULT 0, created REAL NOT NULL
);
CREATE UNIQUE INDEX chat_projects_inbox ON chat_projects(user_id) WHERE inbox = 1;
INSERT INTO chat_projects(id, user_id, name, inbox, created)
    SELECT 'inbox-' || id, id, 'Без проекта', 1, 0 FROM users;
CREATE TRIGGER chat_projects_new_user AFTER INSERT ON users BEGIN
    INSERT INTO chat_projects(id, user_id, name, inbox, created)
        VALUES ('inbox-' || new.id, new.id, 'Без проекта', 1, 0);
END;
ALTER TABLE chats ADD COLUMN project_id TEXT REFERENCES chat_projects ON DELETE SET NULL;
UPDATE chats SET project_id = 'inbox-' || user_id;
CREATE INDEX chats_project ON chats(user_id, project_id, updated);
CREATE TRIGGER chats_project_default AFTER INSERT ON chats WHEN new.project_id IS NULL BEGIN
    UPDATE chats SET project_id = 'inbox-' || new.user_id WHERE id = new.id;
END;
CREATE TABLE chat_project_memory(
    id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES chat_projects ON DELETE CASCADE,
    text_enc BLOB NOT NULL, created REAL NOT NULL
);
CREATE INDEX chat_project_memory_project ON chat_project_memory(project_id, created);
CREATE TABLE chat_project_files(
    id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES chat_projects ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
    parent_id TEXT REFERENCES chat_project_files ON DELETE CASCADE,
    name TEXT NOT NULL, name_key TEXT NOT NULL, created REAL NOT NULL,
    media_id TEXT REFERENCES media ON DELETE CASCADE, source_section TEXT
);
CREATE UNIQUE INDEX chat_project_files_name ON chat_project_files(project_id, coalesce(parent_id, ''), name_key);
CREATE INDEX chat_project_files_parent ON chat_project_files(project_id, parent_id);
CREATE INDEX chat_project_files_media ON chat_project_files(user_id, media_id);
"#)]),
    (85, &[("CHAT_PROJECT_MEMBERS_85", r#"
CREATE TABLE chat_project_members(
    project_id TEXT NOT NULL REFERENCES chat_projects ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
    role TEXT NOT NULL CHECK (role IN ('viewer', 'editor')),
    PRIMARY KEY (project_id, user_id)
);
CREATE INDEX chat_project_members_user ON chat_project_members(user_id, project_id);
CREATE INDEX chats_project_updated ON chats(project_id, updated);
CREATE INDEX attachments_project_media ON attachments(media_id, user_id);
CREATE INDEX chat_media_project_media ON chat_media(media_id, user_id);
CREATE TRIGGER chat_project_member_removed AFTER DELETE ON chat_project_members BEGIN
    UPDATE chats SET project_id = (SELECT id FROM chat_projects WHERE user_id = old.user_id AND inbox = 1)
     WHERE user_id = old.user_id AND project_id = old.project_id;
END;
"#)]),
    (86, &[("MCP_MEDIA_86", r#"
ALTER TABLE transcripts ADD COLUMN mcp_source TEXT;
ALTER TABLE scans ADD COLUMN mcp_source TEXT;
ALTER TABLE speeches ADD COLUMN mcp_source TEXT;
ALTER TABLE translations ADD COLUMN mcp_source TEXT;
CREATE TABLE transcript_files (
    transcript_id TEXT NOT NULL REFERENCES transcripts ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
    media_id TEXT NOT NULL,
    PRIMARY KEY (transcript_id, media_id)
);
CREATE INDEX transcript_files_media ON transcript_files(user_id, media_id);
CREATE TABLE mcp_gallery_trash (
    id TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
    mcp_job_id TEXT NOT NULL REFERENCES mcp_section_jobs ON DELETE CASCADE,
    section TEXT NOT NULL CHECK (section IN ('photo','video')),
    media_id TEXT,
    source_media_id TEXT,
    prompt TEXT,
    created REAL NOT NULL,
    deleted REAL NOT NULL
);
CREATE INDEX mcp_gallery_trash_user ON mcp_gallery_trash(user_id, deleted);
CREATE VIEW mcp_photo_trash AS SELECT * FROM mcp_gallery_trash WHERE section = 'photo';
CREATE VIEW mcp_video_trash AS SELECT * FROM mcp_gallery_trash WHERE section = 'video';
CREATE TRIGGER mcp_photo_trash_restore INSTEAD OF UPDATE OF deleted ON mcp_photo_trash
WHEN new.deleted IS NULL BEGIN DELETE FROM mcp_gallery_trash WHERE id = old.id; END;
CREATE TRIGGER mcp_video_trash_restore INSTEAD OF UPDATE OF deleted ON mcp_video_trash
WHEN new.deleted IS NULL BEGIN DELETE FROM mcp_gallery_trash WHERE id = old.id; END;
"#)]),
    (87, &[("PROJECT_FILE_DATES_87", r#"ALTER TABLE chat_project_files ADD COLUMN mtime REAL;"#)]),
    (88, &[("USER_ACTIVITY_88", r#"ALTER TABLE users ADD COLUMN last_activity REAL;
ALTER TABLE sessions ADD COLUMN present REAL;
CREATE INDEX sessions_user ON sessions(user_id);
UPDATE users SET last_activity = (SELECT MAX(active) FROM sessions WHERE user_id = users.id);"#)]),
    (89, &[("CLEANER_OIDC_89", r#"CREATE TABLE cleaner_oidc_subjects(
    user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    subject TEXT NOT NULL UNIQUE CHECK(length(subject) = 32));
INSERT INTO cleaner_oidc_subjects(user_id, subject) SELECT id, lower(hex(randomblob(16))) FROM users;
CREATE TRIGGER cleaner_oidc_new_subject AFTER INSERT ON users BEGIN
    INSERT INTO cleaner_oidc_subjects(user_id, subject) VALUES (NEW.id, lower(hex(randomblob(16))));
END;
CREATE TABLE cleaner_oidc_codes(
    digest TEXT PRIMARY KEY,
    session_digest TEXT NOT NULL REFERENCES sessions(digest) ON DELETE CASCADE,
    client_binding TEXT NOT NULL,
    challenge TEXT NOT NULL,
    nonce TEXT NOT NULL,
    expires REAL NOT NULL);
CREATE INDEX cleaner_oidc_codes_expiry ON cleaner_oidc_codes(expires);
CREATE INDEX cleaner_oidc_codes_session ON cleaner_oidc_codes(session_digest);
CREATE TABLE cleaner_oidc_tokens(
    digest TEXT PRIMARY KEY,
    session_digest TEXT NOT NULL REFERENCES sessions(digest) ON DELETE CASCADE,
    client_binding TEXT NOT NULL,
    expires REAL NOT NULL);
CREATE INDEX cleaner_oidc_tokens_expiry ON cleaner_oidc_tokens(expires);
CREATE INDEX cleaner_oidc_tokens_session ON cleaner_oidc_tokens(session_digest);"#)]),
    // Personal credentials for manual Cleaner dialogs. Their context rows use the negative connection ID
    // so that the existing deletion queue can serve them independently of model connections.
    (90, &[("CLEANER_MANUAL_90", r#"
CREATE TABLE cleaner_manual_access (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    base_url TEXT NOT NULL,
    remote_owner TEXT NOT NULL,
    token_enc BLOB NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    UNIQUE(user_id, base_url, remote_owner)
);
CREATE UNIQUE INDEX cleaner_manual_active ON cleaner_manual_access(user_id) WHERE active = 1;
"#)]),
    // Итог старой расшифровки MCP, уже сохранённый в SQLite. Исходник у старого клиента не сохранялся.
    (91, &[("TRANSCRIPT_HISTORY_91", r#"ALTER TABLE transcripts ADD COLUMN legacy_result TEXT;
"#)]),
    (92, &[("CHAT_SAMPLING_92", r#"ALTER TABLE chats ADD COLUMN sampling TEXT;
"#)]),
    (93, &[("MODEL_OPTIONS_93", r#"ALTER TABLE connections ADD COLUMN model_options TEXT NOT NULL DEFAULT '{}';
ALTER TABLE connections ADD COLUMN local_models INTEGER NOT NULL DEFAULT 0;
"#)]),
    (94, &[("MCP_SECTION_MODELS_94", r#"CREATE TABLE mcp_section_models(
       server_id INTEGER NOT NULL REFERENCES mcp_servers ON DELETE CASCADE,
       section TEXT NOT NULL, models TEXT NOT NULL, PRIMARY KEY(server_id, section));
"#)]),
    // Preserve explicit chat choices. Earlier versions enabled all new shared MCP sources by default.
    (95, &[("MCP_MANUAL_95", r#"UPDATE mcp_servers SET dialog_default = 0 WHERE user_id IS NULL;"#),
        ("CHAT_PROJECT_PINS_95", r#"CREATE TABLE chat_project_pins(
    project_id TEXT NOT NULL REFERENCES chat_projects ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
    PRIMARY KEY (user_id, project_id)
);"#)]),
    (96, &[("THINKING_DEFAULT_96", r#"UPDATE chats SET thinking = 1 WHERE thinking = 0 AND NOT EXISTS (
 SELECT 1 FROM connections c WHERE c.id = chats.connection_id AND COALESCE(
 (SELECT json_extract(m.value, '$.local') FROM json_each(c.model_options, '$.chat') m WHERE m.key = chats.model),
 c.local_models) = 1);"#),
        ("ARTIFACT_NAMES_96", r#"ALTER TABLE attachments ADD COLUMN artifact_name TEXT;"#)]),
    (97, &[("ROUTE_AND_FILE_VERSION_97", r#"ALTER TABLE images ADD COLUMN route TEXT;
ALTER TABLE file_links ADD COLUMN content_digest TEXT;
ALTER TABLE code_chats ADD COLUMN new_draft INTEGER NOT NULL DEFAULT 0;
UPDATE file_links SET revoked = created WHERE revoked IS NULL AND content_digest IS NULL;"#)]),
    (98, &[("CHAT_PROJECT_ACCESS_98", r#"
ALTER TABLE chat_project_members ADD COLUMN expires REAL;
CREATE INDEX chat_project_members_expires ON chat_project_members(expires) WHERE expires IS NOT NULL;
CREATE TRIGGER chat_project_member_unpin AFTER DELETE ON chat_project_members BEGIN
    DELETE FROM chat_project_pins WHERE project_id = old.project_id AND user_id = old.user_id;
END;
CREATE TABLE chat_project_mcp_sources(
    file_id TEXT NOT NULL REFERENCES chat_project_files ON DELETE CASCADE,
    server_id INTEGER NOT NULL,
    PRIMARY KEY (file_id, server_id)
);
INSERT OR IGNORE INTO chat_project_mcp_sources(file_id, server_id)
    SELECT p.id, j.server_id FROM chat_project_files p JOIN mcp_section_files f
      ON f.user_id = p.user_id AND f.media_id = p.media_id
      JOIN mcp_section_jobs j ON j.id = f.job_id AND j.user_id = f.user_id;
CREATE TRIGGER chat_project_mcp_source_added AFTER INSERT ON chat_project_files WHEN new.media_id IS NOT NULL BEGIN
    INSERT OR IGNORE INTO chat_project_mcp_sources(file_id, server_id)
      SELECT new.id, j.server_id FROM mcp_section_files f JOIN mcp_section_jobs j
        ON j.id = f.job_id AND j.user_id = f.user_id
        WHERE f.user_id = new.user_id AND f.media_id = new.media_id;
END;
"#)]),
    (99, &[("GENERATION_ORIGIN_99", r#"ALTER TABLE messages ADD COLUMN generation_origin TEXT;
ALTER TABLE messages ADD COLUMN applied_parameters TEXT;
CREATE INDEX migration_fork_time ON messages(created, role);
UPDATE messages AS copy SET generation_origin = (
    SELECT CASE WHEN count(*) = 1 THEN min(original.id) END
    FROM messages original JOIN chats source ON source.id = original.chat_id
    JOIN chats branch ON branch.id = copy.chat_id AND branch.user_id = source.user_id
    WHERE original.created = copy.created AND original.role = 'assistant' AND original.chat_id <> copy.chat_id
      AND source.created <= original.created AND original.content = copy.content AND original.model IS copy.model
      AND original.status = copy.status AND original.usage IS copy.usage AND original.gen_ms IS copy.gen_ms
      AND original.total_ms IS copy.total_ms AND original.reasoning IS copy.reasoning AND original.tools IS copy.tools
) WHERE copy.role = 'assistant' AND copy.created < (SELECT created FROM chats WHERE id = copy.chat_id);
DROP INDEX migration_fork_time;
UPDATE kb_documents SET state = 'error' WHERE chars > 0 AND
    (SELECT count(*) FROM kb_chunks c WHERE c.doc_id = kb_documents.id)
      <> 1 + (max(0, chars - 1500) + 1299) / 1300;"#)]),
    (100, &[("MCP_CATALOG_REVIEW_100", r#"
ALTER TABLE mcp_servers ADD COLUMN default_new_tool_policy TEXT NOT NULL DEFAULT 'inherit'
    CHECK (default_new_tool_policy IN ('inherit', 'confirm', 'deny'));
CREATE TABLE mcp_catalog_reviews (
    server_id INTEGER PRIMARY KEY REFERENCES mcp_servers(id) ON DELETE CASCADE,
    approved TEXT NOT NULL DEFAULT '{}', observed TEXT NOT NULL DEFAULT '{}'
);
"#)]),
    (101, &[("PASSKEY_LOGIN_101", r#"ALTER TABLE passkeys ADD COLUMN login_rp_id TEXT;"#)]),
    (102, &[("MIRROR_REVIEW_102", r#"ALTER TABLE mirror_copies ADD COLUMN review_after_turn INTEGER NOT NULL DEFAULT 0 CHECK(review_after_turn IN (0,1));"#)]),
    (103, &[("PROJECT_FILE_SEARCH_103", r#"
ALTER TABLE chat_projects ADD COLUMN file_search INTEGER NOT NULL DEFAULT 0 CHECK(file_search IN (0,1));
ALTER TABLE users ADD COLUMN chat_token_budget INTEGER NOT NULL DEFAULT 0 CHECK(chat_token_budget >= 0);
ALTER TABLE mirror_copies ADD COLUMN file_revisions BLOB;
ALTER TABLE mirror_groups ADD COLUMN exclude_patterns BLOB;
CREATE VIRTUAL TABLE project_file_fts USING fts5(text, tokenize='unicode61 remove_diacritics 2');
CREATE TRIGGER project_file_fts_delete AFTER DELETE ON chat_project_files BEGIN
    DELETE FROM project_file_fts WHERE rowid = old.rowid;
END;
"#)]),
    (104, &[("YANDEX_DISK_104", r#"
CREATE TABLE yandex_disk_accounts(user_id INTEGER PRIMARY KEY REFERENCES users ON DELETE CASCADE,
                                  secret_enc BLOB NOT NULL);
INSERT INTO access_groups(name, name_key, created) VALUES ('Яндекс диск', 'яндекс диск', unixepoch())
  ON CONFLICT(name_key) DO NOTHING;
"#)]),
    (105, &[("CODE_105", r#"CREATE TABLE code_chats_105(id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
       agent_id INTEGER NOT NULL REFERENCES agents ON DELETE CASCADE, project TEXT NOT NULL, session_id TEXT NOT NULL,
       state TEXT NOT NULL CHECK (state IN ('open','closed')), created REAL NOT NULL, updated REAL NOT NULL,
       engine TEXT NOT NULL DEFAULT 'claude' CHECK (engine IN ('claude', 'codex', 'opencode', 'deepseek', 'antigravity', 'pi')),
       origin TEXT NOT NULL DEFAULT 'other' CHECK (origin IN ('studio', 'other')),
       new_draft INTEGER NOT NULL DEFAULT 0,
       UNIQUE (agent_id, session_id));
INSERT INTO code_chats_105(id, user_id, agent_id, project, session_id, state, created, updated, engine, origin, new_draft)
SELECT id, user_id, agent_id, project, session_id, state, created, updated, engine, origin, new_draft FROM code_chats;
DROP TABLE code_chats;
ALTER TABLE code_chats_105 RENAME TO code_chats;
CREATE INDEX code_chats_user ON code_chats(user_id, created);
"#)]),
    (106, &[("HISTORY_106", r#"
ALTER TABLE scans ADD COLUMN trashed_with_translation INTEGER NOT NULL DEFAULT 0;
ALTER TABLE mcp_section_jobs ADD COLUMN finished REAL;
UPDATE scans SET trashed_with_translation = 1 WHERE deleted IS NOT NULL AND EXISTS (
 SELECT 1 FROM translations x WHERE x.scan_id = scans.id AND x.source_media_id IS NOT NULL AND x.deleted = scans.deleted);
CREATE TABLE chat_daily_usage(user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
  origin TEXT NOT NULL, created REAL NOT NULL, tokens INTEGER NOT NULL, PRIMARY KEY(user_id, origin));
CREATE INDEX chat_daily_usage_created ON chat_daily_usage(created);
INSERT OR IGNORE INTO chat_daily_usage
 SELECT c.user_id, coalesce(m.generation_origin, m.id), m.created,
  coalesce(json_extract(m.usage, '$.in'), 0) + coalesce(json_extract(m.usage, '$.out'), 0)
 FROM messages m JOIN chats c ON c.id = m.chat_id
 WHERE m.role = 'assistant' AND m.status <> 'streaming' AND json_valid(m.usage)
  AND (json_type(m.usage, '$.in') = 'integer' OR json_type(m.usage, '$.out') = 'integer')
  AND m.created >= (SELECT max(created) FROM messages) - 345600
 ORDER BY m.generation_origin IS NOT NULL, m.created;

CREATE TRIGGER chat_daily_usage_added AFTER INSERT ON messages
 WHEN NEW.role = 'assistant' AND NEW.generation_origin IS NULL AND NEW.status <> 'streaming'
  AND json_valid(NEW.usage) AND (json_type(NEW.usage, '$.in') = 'integer' OR json_type(NEW.usage, '$.out') = 'integer')
 BEGIN
  INSERT INTO chat_daily_usage(user_id, origin, created, tokens)
   SELECT user_id, NEW.id, NEW.created,
    coalesce(json_extract(NEW.usage, '$.in'), 0) + coalesce(json_extract(NEW.usage, '$.out'), 0)
   FROM chats WHERE id = NEW.chat_id
   ON CONFLICT(user_id, origin) DO UPDATE SET tokens = excluded.tokens;
 END;

CREATE TRIGGER chat_daily_usage_finished AFTER UPDATE OF usage, status ON messages
 WHEN NEW.role = 'assistant' AND NEW.generation_origin IS NULL AND NEW.status <> 'streaming'
  AND json_valid(NEW.usage) AND (json_type(NEW.usage, '$.in') = 'integer' OR json_type(NEW.usage, '$.out') = 'integer')
 BEGIN
  INSERT INTO chat_daily_usage(user_id, origin, created, tokens)
   SELECT user_id, NEW.id, NEW.created,
    coalesce(json_extract(NEW.usage, '$.in'), 0) + coalesce(json_extract(NEW.usage, '$.out'), 0)
   FROM chats WHERE id = NEW.chat_id
   ON CONFLICT(user_id, origin) DO UPDATE SET tokens = excluded.tokens;
 END;
"#)]),
    (107, &[("DOCUMENTS_107", r#"
CREATE TABLE kb_originals(
    doc_id TEXT PRIMARY KEY REFERENCES kb_documents ON DELETE CASCADE,
    original BLOB NOT NULL, secrets BLOB, size INTEGER NOT NULL);
CREATE TABLE kb_completed(
    user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
    doc_id TEXT NOT NULL REFERENCES kb_documents ON DELETE CASCADE,
    item TEXT NOT NULL, PRIMARY KEY(user_id, doc_id, item));
CREATE TABLE project_links(
    id TEXT PRIMARY KEY, token_hash TEXT UNIQUE NOT NULL, token_enc BLOB NOT NULL,
    user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
    item_id TEXT NOT NULL REFERENCES chat_project_files ON DELETE CASCADE,
    audience TEXT NOT NULL, recipients TEXT NOT NULL, password_hash TEXT,
    remaining INTEGER, created REAL NOT NULL, expires REAL NOT NULL);
CREATE INDEX project_links_user ON project_links(user_id);
"#)]),
    (108, &[("YANDEX_CONNECTIONS_108", r#"
CREATE TABLE yandex_disk_connections(id INTEGER PRIMARY KEY AUTOINCREMENT,
                                    user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
                                    secret_enc BLOB NOT NULL);
CREATE INDEX yandex_disk_connections_user ON yandex_disk_connections(user_id);
INSERT INTO yandex_disk_connections(user_id, secret_enc) SELECT user_id, secret_enc FROM yandex_disk_accounts;
DELETE FROM yandex_disk_accounts;
"#)]),
    (109, &[("MEDIA_PROXY_109", r#"ALTER TABLE users ADD COLUMN media_download_proxy_enc BLOB;"#)]),
    (110, &[("PROJECT_TRASH_110", r#"
CREATE TABLE project_file_trash(
    id TEXT PRIMARY KEY, root_id TEXT NOT NULL, deleted REAL NOT NULL, actor INTEGER REFERENCES users ON DELETE SET NULL,
    project_id TEXT NOT NULL REFERENCES chat_projects ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE, parent_id TEXT, name TEXT NOT NULL,
    created REAL NOT NULL, mtime REAL, media_id TEXT REFERENCES media ON DELETE CASCADE, source_section TEXT,
    sources TEXT NOT NULL
);
CREATE INDEX project_file_trash_list ON project_file_trash(project_id, root_id);
CREATE INDEX project_file_trash_media ON project_file_trash(user_id, media_id);
"#)]),
    (111, &[("INDEX_FAILURES_111", r#"
CREATE TABLE project_index_failures(
    file_id TEXT PRIMARY KEY REFERENCES chat_project_files ON DELETE CASCADE,
    media_id TEXT NOT NULL REFERENCES media ON DELETE CASCADE, tried_at REAL NOT NULL
);
"#)]),
    // Как на шаге 105, расширяем CHECK существующих чатов. Удаление группы оставляет доступ администраторам.
    (112, &[("STUDIO_CLI_112", r#"CREATE TABLE code_chats_112(id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
       agent_id INTEGER NOT NULL REFERENCES agents ON DELETE CASCADE, project TEXT NOT NULL, session_id TEXT NOT NULL,
       state TEXT NOT NULL CHECK (state IN ('open','closed')), created REAL NOT NULL, updated REAL NOT NULL,
       engine TEXT NOT NULL DEFAULT 'claude' CHECK (engine IN ('claude', 'codex', 'opencode', 'deepseek', 'antigravity', 'pi', 'studio')),
       origin TEXT NOT NULL DEFAULT 'other' CHECK (origin IN ('studio', 'other')),
       new_draft INTEGER NOT NULL DEFAULT 0,
       UNIQUE (agent_id, session_id));
INSERT INTO code_chats_112(id, user_id, agent_id, project, session_id, state, created, updated, engine, origin, new_draft)
SELECT id, user_id, agent_id, project, session_id, state, created, updated, engine, origin, new_draft FROM code_chats;
DROP TABLE code_chats;
ALTER TABLE code_chats_112 RENAME TO code_chats;
CREATE INDEX code_chats_user ON code_chats(user_id, created);

CREATE TABLE studio_cli(
    id INTEGER PRIMARY KEY CHECK(id=1), enabled INTEGER NOT NULL,
    group_id INTEGER REFERENCES access_groups ON DELETE SET NULL, settings TEXT NOT NULL, token_enc BLOB
);
CREATE TABLE studio_cli_turns(
    agent_id INTEGER NOT NULL REFERENCES agents ON DELETE CASCADE,
    turn TEXT NOT NULL, user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
    project TEXT NOT NULL, chat TEXT NOT NULL, created REAL NOT NULL, PRIMARY KEY(agent_id,turn)
);
"#)]),
    // Чужая одноимённая группа не выдаёт доступ. Встроенная получает участников только из прежней настройки CLI.
    (113, &[("STUDIO_CLI_GROUP_113", r#"
ALTER TABLE access_groups ADD COLUMN system_key TEXT;
CREATE UNIQUE INDEX access_groups_system_key ON access_groups(system_key) WHERE system_key IS NOT NULL;
WITH RECURSIVE names(number, name) AS (
    VALUES (2, 'Studio CLI')
    UNION ALL
    SELECT number + 1, 'Studio CLI (' || number || ')' FROM names
    WHERE EXISTS (SELECT 1 FROM access_groups WHERE name_key = lower(names.name))
)
INSERT INTO access_groups(name, name_key, created, system_key)
    SELECT name, lower(name), unixepoch(), 'studio_cli' FROM names
    WHERE NOT EXISTS (SELECT 1 FROM access_groups WHERE name_key = lower(names.name));
INSERT INTO access_group_members(group_id, user_id)
    SELECT g.id, m.user_id FROM studio_cli c JOIN access_group_members m ON m.group_id = c.group_id
    JOIN access_groups g ON g.system_key = 'studio_cli';
UPDATE studio_cli SET group_id = (SELECT id FROM access_groups WHERE system_key = 'studio_cli');
"#)]),
    // Файл черновика и его копии сохраняют защиту после удаления исходного диалога.
    (114, &[("PROTECTED_FILES_114", r#"
CREATE TABLE protected_chat_media(
    user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
    media_id TEXT NOT NULL, PRIMARY KEY(user_id, media_id)
);
INSERT OR IGNORE INTO protected_chat_media(user_id, media_id)
    SELECT a.user_id, a.media_id FROM attachments a JOIN messages m ON m.id=a.message_id
    JOIN chats c ON c.id=m.chat_id WHERE c.protected_used
    UNION ALL SELECT cm.user_id, cm.media_id FROM chat_media cm JOIN chats c ON c.id=cm.chat_id WHERE c.protected_used;
CREATE TRIGGER protect_chat_files AFTER UPDATE OF protected_used ON chats
WHEN NEW.protected_used AND NOT OLD.protected_used BEGIN
    INSERT OR IGNORE INTO protected_chat_media(user_id,media_id)
        SELECT NEW.user_id,a.media_id FROM attachments a JOIN messages m ON m.id=a.message_id WHERE m.chat_id=NEW.id
        UNION ALL SELECT NEW.user_id,media_id FROM chat_media WHERE chat_id=NEW.id;
END;
CREATE TRIGGER protect_chat_media_insert AFTER INSERT ON chat_media
WHEN (SELECT protected_used FROM chats WHERE id=NEW.chat_id) BEGIN
    INSERT OR IGNORE INTO protected_chat_media(user_id,media_id) VALUES(NEW.user_id,NEW.media_id);
END;

CREATE TRIGGER protect_attachment_insert AFTER INSERT ON attachments
WHEN (SELECT c.protected_used FROM messages m JOIN chats c ON c.id=m.chat_id WHERE m.id=NEW.message_id) BEGIN
    INSERT OR IGNORE INTO protected_chat_media(user_id,media_id) VALUES(NEW.user_id,NEW.media_id);
END;

CREATE TRIGGER protect_attachment_update AFTER UPDATE OF message_id, media_id ON attachments
WHEN (SELECT c.protected_used FROM messages m JOIN chats c ON c.id=m.chat_id WHERE m.id=NEW.message_id) BEGIN
    INSERT OR IGNORE INTO protected_chat_media(user_id,media_id) VALUES(NEW.user_id,NEW.media_id);
END;
"#)]),
    (115, &[("ACCESS_LIMITS_115", r#"
CREATE TABLE auth_attempts(id INTEGER PRIMARY KEY AUTOINCREMENT, bucket TEXT NOT NULL, actor TEXT NOT NULL, created REAL NOT NULL);
CREATE INDEX auth_attempts_bucket ON auth_attempts(bucket);
CREATE INDEX auth_attempts_actor ON auth_attempts(actor);
CREATE INDEX auth_attempts_created ON auth_attempts(created);
CREATE TABLE project_link_failures(link_id TEXT PRIMARY KEY REFERENCES project_links ON DELETE CASCADE,
                                  failures INTEGER NOT NULL);
"#)]),
    // Источник медиа переживает удаление записи раздела при добавлении файла в проект.
    (116, &[("PROJECT_FILES_116", r#"
ALTER TABLE chat_project_files ADD COLUMN seq INTEGER;
UPDATE chat_project_files SET seq=rowid;
CREATE UNIQUE INDEX chat_project_files_seq ON chat_project_files(seq);
CREATE TRIGGER project_file_seq AFTER INSERT ON chat_project_files WHEN new.seq IS NULL BEGIN
    UPDATE chat_project_files SET seq=(SELECT coalesce(max(seq),0)+1 FROM chat_project_files) WHERE id=new.id;
END;
DROP TRIGGER project_file_fts_delete;
CREATE TRIGGER project_file_fts_delete AFTER DELETE ON chat_project_files BEGIN
    DELETE FROM project_file_fts WHERE rowid=old.seq;
END;
INSERT OR IGNORE INTO access_groups(name,name_key,created) VALUES('Яндекс диск','яндекс диск',unixepoch());
UPDATE access_groups SET system_key='yandex_disk' WHERE name_key='яндекс диск';

CREATE VIEW project_section_sources AS SELECT media_id,user_id,
    CASE WHEN json_valid(mcp_source) THEN coalesce(json_extract(mcp_source,'$.server_id'),0) ELSE 0 END AS sid
    FROM (SELECT source_media_id AS media_id,user_id,mcp_source FROM transcripts UNION ALL SELECT listen_media_id AS media_id,user_id,mcp_source FROM transcripts UNION ALL SELECT result_media_id AS media_id,user_id,mcp_source FROM transcripts UNION ALL SELECT source_media_id AS media_id,user_id,mcp_source FROM scans UNION ALL SELECT media_id AS media_id,user_id,mcp_source FROM speeches UNION ALL SELECT previous_media_id AS media_id,user_id,mcp_source FROM speeches UNION ALL SELECT source_media_id AS media_id,user_id,mcp_source FROM translations UNION ALL SELECT p.media_id,s.user_id,s.mcp_source FROM scan_pages p JOIN scans s ON s.id=p.scan_id UNION ALL SELECT f.media_id,t.user_id,t.mcp_source FROM transcript_files f JOIN transcripts t ON t.id=f.transcript_id UNION ALL SELECT t.source_media_id,t.user_id,s.mcp_source FROM translations t JOIN scans s ON s.id=t.scan_id) WHERE mcp_source IS NOT NULL AND media_id IS NOT NULL;
INSERT OR IGNORE INTO chat_project_mcp_sources(file_id,server_id)
    SELECT f.id,s.sid FROM chat_project_files f JOIN project_section_sources s
    ON s.media_id=f.media_id AND s.user_id=f.user_id;
CREATE TRIGGER project_section_source AFTER INSERT ON chat_project_files
WHEN new.media_id IS NOT NULL AND new.source_section IS NOT NULL BEGIN
    INSERT OR IGNORE INTO chat_project_mcp_sources(file_id,server_id)
    SELECT new.id,sid FROM project_section_sources WHERE media_id=new.media_id AND user_id=new.user_id;
END;

CREATE TABLE chat_result_media(chat_id TEXT NOT NULL REFERENCES chats ON DELETE CASCADE,
                              media_id TEXT NOT NULL, PRIMARY KEY(chat_id, media_id));
CREATE INDEX chat_result_media_id ON chat_result_media(media_id);
INSERT OR IGNORE INTO chat_result_media(chat_id,media_id)
    SELECT m.chat_id,f.value->>'local_media' FROM messages m
      JOIN json_each(CASE WHEN json_valid(m.tools) THEN m.tools ELSE '[]' END) j
      JOIN json_each(CASE WHEN j.type='object' THEN j.value END,'$.files') f
    WHERE f.type='object' AND typeof(f.value->>'local_media')='text';
INSERT OR IGNORE INTO protected_chat_media(user_id,media_id)
    SELECT c.user_id,r.media_id FROM chat_result_media r JOIN chats c ON c.id=r.chat_id WHERE c.protected_used;
CREATE TRIGGER protect_result_media AFTER UPDATE OF protected_used ON chats
WHEN new.protected_used AND NOT old.protected_used BEGIN
    INSERT OR IGNORE INTO protected_chat_media(user_id,media_id)
        SELECT new.user_id,media_id FROM chat_result_media WHERE chat_id=new.id;
END;
CREATE TRIGGER protect_result_insert AFTER INSERT ON chat_result_media BEGIN
    INSERT OR IGNORE INTO protected_chat_media(user_id,media_id)
        SELECT user_id,new.media_id FROM chats WHERE id=new.chat_id AND protected_used;
END;
CREATE VIEW chat_media_ids AS SELECT m.chat_id,a.media_id FROM attachments a JOIN messages m ON m.id=a.message_id
    UNION ALL SELECT chat_id,media_id FROM chat_media UNION ALL SELECT chat_id,media_id FROM chat_result_media;
CREATE TRIGGER protect_existing_copies AFTER INSERT ON protected_chat_media BEGIN
    UPDATE chats SET protected_used=1,web=0 WHERE user_id=new.user_id AND NOT protected_used
       AND id IN (SELECT chat_id FROM chat_media_ids WHERE media_id=new.media_id);
END;
UPDATE chats SET protected_used=1,web=0 WHERE NOT protected_used AND EXISTS
    (SELECT 1 FROM chat_media_ids a JOIN protected_chat_media p ON p.media_id=a.media_id
     WHERE p.user_id=chats.user_id AND a.chat_id=chats.id);
WITH steps AS (SELECT m.id,m.chat_id,c.user_id,c.protected_used,j.value AS step FROM messages m
    JOIN chats c ON c.id=m.chat_id JOIN json_each(CASE WHEN json_valid(m.tools) THEN m.tools ELSE '[]' END) j
    WHERE j.type='object' AND j.value->>'kind'='mcp'),
sources AS (
    SELECT s.user_id,f.value->>'local_media' AS media_id,coalesce(s.step->>'sid',0) AS sid
    FROM steps s JOIN json_each(s.step,'$.files') f WHERE f.type='object'
    UNION ALL SELECT s.user_id,a.media_id,coalesce(s.step->>'sid',0)
    FROM steps s JOIN attachments a ON a.message_id=s.id AND a.kind='image' WHERE s.step->>'pictures'>0)
INSERT OR IGNORE INTO chat_project_mcp_sources(file_id,server_id)
    SELECT f.id,s.sid FROM chat_project_files f JOIN sources s ON s.media_id=f.media_id AND s.user_id=f.user_id;
"#)]),
    // Ограничение относится к одному столбцу. Не пересоздаём родителя с ON DELETE CASCADE.
    (117, &[("ANDROID_117", r#"
ALTER TABLE agents ADD COLUMN new_platform TEXT CHECK (new_platform IN ('win32','darwin','linux','android'));
UPDATE agents SET new_platform = platform;
ALTER TABLE agents DROP COLUMN platform;
ALTER TABLE agents RENAME COLUMN new_platform TO platform;
CREATE TABLE studio_android(id INTEGER PRIMARY KEY CHECK(id=1), vision_model TEXT);
CREATE TABLE studio_android_checks(kind TEXT PRIMARY KEY, checked REAL NOT NULL, ok INTEGER NOT NULL);
"#)]),
    (118, &[("VIDEO_SEQUENCE_118", r#"
ALTER TABLE videos ADD COLUMN sequence_seconds INTEGER;
ALTER TABLE videos ADD COLUMN assembled_seconds INTEGER NOT NULL DEFAULT 0;
"#)]),
    (119, &[("FILE_RETENTION_119", r#"
ALTER TABLE chat_project_files ADD COLUMN ttl_days INTEGER;
ALTER TABLE chat_project_files ADD COLUMN expires_at REAL;
ALTER TABLE project_file_trash ADD COLUMN ttl_days INTEGER;
CREATE INDEX project_files_expiring ON chat_project_files(expires_at) WHERE expires_at IS NOT NULL;
"#)]),
    (120, &[("WORK_120", r#"
ALTER TABLE scans ADD COLUMN handwriting INTEGER NOT NULL DEFAULT 0;
CREATE TABLE work_items(
    id TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
    project_id TEXT REFERENCES chat_projects ON DELETE SET NULL, shared INTEGER NOT NULL DEFAULT 0,
    kind TEXT NOT NULL, revision INTEGER NOT NULL, changed REAL NOT NULL, active INTEGER NOT NULL,
    event_key TEXT, reminder TEXT, notified TEXT, next_run REAL,
    UNIQUE(user_id, event_key)
);
CREATE INDEX work_items_owner ON work_items(user_id, changed);
CREATE INDEX work_items_project ON work_items(project_id) WHERE shared=1;
CREATE INDEX work_items_schedule ON work_items(next_run) WHERE next_run IS NOT NULL;
CREATE TABLE work_versions(
    item_id TEXT NOT NULL REFERENCES work_items ON DELETE CASCADE, revision INTEGER NOT NULL,
    created REAL NOT NULL, body_enc BLOB NOT NULL, PRIMARY KEY(item_id, revision)
);
CREATE TABLE work_digests(
    item_id TEXT NOT NULL REFERENCES work_items ON DELETE CASCADE, day TEXT NOT NULL,
    created REAL NOT NULL, body_enc BLOB NOT NULL, PRIMARY KEY(item_id, day)
);
"#)]),
];

#[pyfunction]
pub(super) fn database_schema<'py>(py: Python<'py>) -> PyResult<(String, Dict<'py>, Dict<'py>)> {
    let steps = PyDict::new(py);
    let named = PyDict::new(py);
    // В исходном определении таблиц уже учтены изменения до версии 8.
    let mut schema = [
        SECTION_TABLES,
        SPEECH_TABLES,
        PASSKEY_TABLES,
        PURGE_TABLES,
        BASE,
    ]
    .concat();
    for &(version, parts) in STEPS {
        let mut sql = String::new();
        for &(name, fragment) in parts {
            sql.push_str(fragment);
            if !name.is_empty() {
                named.set_item(name, fragment)?;
            }
        }
        if version >= 9 {
            schema.push_str(&sql);
        }
        // Обновление прежних подключений не применяется к пустой базе.
        if version == 93 {
            let backfill = crate::model_backfill::backfill();
            sql.push_str(&backfill);
            named.set_item("MODEL_OPTIONS_BACKFILL", backfill)?;
        }
        steps.set_item(version, sql)?;
    }
    Ok((schema, steps, named))
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::HashSet;

    #[test]
    fn history_is_contiguous_and_names_are_unique() {
        let mut names = HashSet::new();
        for (number, &(version, parts)) in (2..).zip(STEPS) {
            assert_eq!(number, version);
            assert!(!parts.is_empty());
            for &(name, fragment) in parts {
                assert!(!fragment.is_empty());
                assert!(name.is_empty() || names.insert(name), "{name}");
            }
        }
    }
}
