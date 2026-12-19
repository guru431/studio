"""Основа студии: конфиг, схема базы, пароли, шифрование токенов."""
import dataclasses
import json
import sqlite3
from contextlib import closing
from threading import Barrier

import pytest
from cryptography.fernet import Fernet, InvalidToken

import clock  # noqa: F401  — модуль времени есть и импортируется
import config
import db
import security
import state
import upstream
from historical_schema import install_schema

#: номер последнего шага схемы — точная проверка `db.VERSION`; перенумерация шага при слиянии меняет только его
SCHEMA_VERSION = 116


@pytest.fixture
def migration_db():
    """Single-connection SQL migration and constraint checks can run in memory."""
    with closing(db.connect(":memory:")) as conn:
        yield conn


@pytest.fixture(scope="module")
def fresh_schema():
    """Снимок новой базы без учёток, начальных настроек сервиса и файлового WAL."""
    with closing(db.connect(":memory:")) as conn:
        db.migrate(conn)
        return conn.serialize()


def test_config_names_missing_variables_without_values(monkeypatch):
    for k in config.REQUIRED: monkeypatch.delenv(k, raising=False)
    with pytest.raises(RuntimeError) as e: config.load()
    assert all(k in str(e.value) for k in config.REQUIRED)


def test_config_refuses_a_bad_data_key_without_showing_it(env, monkeypatch):
    """Неверный ключ — отказ при старте, а не 500 на первом токене; значение в текст не попадает."""
    for bad in ["not-a-fernet-key-but-a-secret", Fernet.generate_key().decode()[:-4]]:
        monkeypatch.setenv("STUDIO_DATA_KEY", bad)
        with pytest.raises(RuntimeError) as e:
            config.load()
        assert "STUDIO_DATA_KEY" in str(e.value) and bad not in str(e.value)
        assert e.value.__cause__ is None and e.value.__suppress_context__


def test_migrate_creates_schema_once_with_an_empty_allowlist(env):
    with closing(db.connect(env.db_path)) as conn:
        db.migrate(conn)
        db.migrate(conn)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == db.VERSION == SCHEMA_VERSION
        assert json.loads(conn.execute("SELECT value FROM settings WHERE key='allowlist'").fetchone()[0]) == []
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"


def test_failed_migration_rolls_back_so_the_same_connection_can_retry(migration_db, monkeypatch):
    previous = db.VERSION - 1
    install_schema(migration_db, previous)
    original = db.STEPS[db.VERSION]
    monkeypatch.setitem(db.STEPS, db.VERSION, original + "\nINSERT INTO missing_table VALUES (1);")
    with pytest.raises(sqlite3.OperationalError, match="missing_table"):
        db.migrate(migration_db)
    assert not migration_db.in_transaction
    assert migration_db.execute("PRAGMA user_version").fetchone()[0] == previous
    monkeypatch.setitem(db.STEPS, db.VERSION, original)
    db.migrate(migration_db)
    assert migration_db.execute("PRAGMA user_version").fetchone()[0] == db.VERSION


def test_step_92_preserves_existing_chats_and_the_previous_writer(env):
    from contextlib import closing

    with closing(db.connect(env.db_path)) as conn:
        install_schema(conn, 91)
        conn.execute("INSERT INTO users(id,login,name,pw_hash,created) VALUES(1,'owner','Owner','hash',0)")
        old_insert = "INSERT INTO chats(id,user_id,created,updated) VALUES(?,1,0,0)"
        conn.execute(old_insert, ("before",))
        db.migrate(conn)
        conn.execute(old_insert, ("after",))
        assert [tuple(row) for row in conn.execute("SELECT id,sampling FROM chats ORDER BY id")] == [
            ("after", None), ("before", None),
        ]


def test_allowlist_reads_from_test_thread_and_app_loop(studio):
    expected = upstream.allowlist()
    start = Barrier(2, timeout=5)

    def read():
        start.wait()
        for _ in range(500):
            assert upstream.allowlist() == expected

    app_reads = studio.c.portal.start_task_soon(read)
    try:
        read()
    finally:
        app_reads.result(timeout=5)


def test_step_79_preserves_cleaner_attachment_routes_after_a_model_change():
    from contextlib import closing

    with closing(db.connect(":memory:")) as conn:
        install_schema(conn, 78)
        conn.execute("INSERT INTO users(id,login,name,pw_hash,created) VALUES(1,'owner','Owner','hash',0)")
        for chat_id in ("cleaner", "ordinary"):
            conn.execute("INSERT INTO chats(id,user_id,created,updated) VALUES(?,1,0,0)", (chat_id,))
            message_id = "message-" + chat_id
            conn.execute("INSERT INTO messages(id,chat_id,role,content,status,via,created)"
                         " VALUES(?,?,'user','','done','server',0)", (message_id, chat_id))
            conn.execute("INSERT INTO attachments(id,user_id,message_id,kind,name,media_id,created)"
                         " VALUES(?,1,?,'document','file.txt','file',0)", (chat_id, message_id))
        conn.execute("INSERT INTO messages(id,chat_id,role,content,status,via,created,cleaner_request)"
                     " VALUES('answer','cleaner','assistant','','done','server',1,'context/request')")
        db.migrate(conn)
        db.migrate(conn)
        assert [tuple(r) for r in conn.execute("SELECT id, cleaner_used FROM attachments ORDER BY id")] == [
            ("cleaner", 1), ("ordinary", 0)]
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_step_82_adds_skills_answer_stats_summary_and_previous_writer_works():
    """Шаг 82: навыки, токены и время ответа, пересказ, закрепление, «прочитано», уровень рассуждения, параметры на
    модель, сведения о модели и ссылки «Поделиться» озвучки чата и Open WebUI; прежний код пишет `chats`,
    `messages`, `connections` и `connection_profiles` своими списками столбцов; сведения уходят с подключением,
    ссылки — с последней озвучкой чата и с учёткой Open WebUI, навыки — с учёткой."""
    from contextlib import closing
    import sqlite3
    with closing(db.connect(":memory:")) as conn:
        install_schema(conn, 81)                                # списки столбцов — как у прежнего кода
        conn.execute("INSERT INTO users(id,login,name,pw_hash,created,code_quick_actions)"
                     " VALUES(1,'owner','Owner','hash',0,'[]')")
        chat = "INSERT INTO chats(id,user_id,title,created,updated) VALUES(?,1,'t',0,?)"
        message = ("INSERT INTO messages(id,chat_id,role,content,status,via,created)"
                   " VALUES(?,?,'user','hi','done','server',0)")
        connection = ("INSERT INTO connections(id,user_id,name,kind,base_url,token_enc,sections,created,server_only)"
                      " VALUES(?,1,'c','openai','https://x.test/v1',x'00','[]',0,1)")
        profile = ("INSERT INTO connection_profiles(connection_id,system_text,params,suggestions,updated)"
                   " VALUES(?,'s','{}','[]',0)")
        conn.execute(chat, ("before", 7))
        conn.execute(message, ("m1", "before"))
        conn.execute(connection, (5,))
        conn.execute(profile, (5,))
        db.migrate(conn)
        db.migrate(conn)

        def columns(table):
            return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}

        def count(table):
            return conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
        assert conn.execute("PRAGMA user_version").fetchone()[0] == db.VERSION == SCHEMA_VERSION
        assert conn.execute("SELECT transcript_consent FROM messages WHERE id = 'm1'").fetchone()[0] is None
        assert columns("skill_defaults") == {"id", "builtin", "lang", "name", "description", "text", "scope", "quick",
                                             "parts", "position"}
        assert columns("skills") == {"id", "user_id", "origin", "name", "description", "text", "scope", "quick",
                                     "parts", "position", "updated"}
        assert columns("model_facts") == {"connection_id", "model", "ratio", "window", "updated"}
        assert {"skill", "usage", "gen_ms", "total_ms"} <= columns("messages")
        assert {"summary", "summary_upto", "summary_at", "pinned", "seen", "effort"} <= columns("chats")
        # прежние диалоги получают seen = updated; прочее — пусто
        assert conn.execute("SELECT pinned, seen, effort, summary FROM chats WHERE id='before'").fetchone()[:] == (
            0, 7, None, None)
        assert conn.execute("SELECT skill, usage, gen_ms, total_ms FROM messages WHERE id='m1'").fetchone()[:] == (
            None, None, None, None)
        assert conn.execute("SELECT model_params FROM connection_profiles").fetchone()[0] == "{}"
        assert conn.execute("SELECT code_quick_actions, skills_seeded FROM users").fetchone()[:] == ("[]", None)
        names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type IN ('trigger', 'index')")}
        assert {"skills_user", "model_facts_connection_delete", "chat_shares_speech_chats_gone",
                "chat_shares_owui_gone"} <= names

        # прежний писатель после шага
        conn.execute(chat, ("previous", 9))
        conn.execute(message, ("m2", "previous"))
        conn.execute(connection, (6,))
        conn.execute(profile, (6,))
        assert conn.execute("SELECT pinned, seen FROM chats WHERE id='previous'").fetchone()[:] == (0, None)
        assert conn.execute("SELECT model_params FROM connection_profiles WHERE connection_id=6").fetchone()[0] == "{}"

        skill = "INSERT INTO skills(id,user_id,name,text,scope,position,updated) VALUES(?,1,'n','t',?,0,0)"
        default = "INSERT INTO skill_defaults(lang,name,text,scope,position) VALUES(?,'n','t','chat',0)"
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(skill, ("s0", "all"))
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(default, ("de",))
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE chats SET effort = 'max'")
        conn.execute("UPDATE chats SET effort = 'high' WHERE id = 'before'")
        conn.execute(skill, ("s1", "both"))
        conn.execute(default, ("ru",))
        assert conn.execute("SELECT description, quick, parts, origin FROM skills").fetchone()[:] == ("", 0, 0, None)

        conn.execute("INSERT INTO model_facts(connection_id,model,ratio,window,updated) VALUES(5,'m',3.2,131072,0)")
        assert conn.execute("SELECT window FROM model_facts").fetchone()[0] == 131072      # имя `window` без кавычек
        conn.execute("DELETE FROM connections WHERE id=5")
        assert count("model_facts") == 0

        # ссылки озвучки чата уходят с последней озвучкой чата, не с первой; ссылки Open WebUI — с учёткой
        speech = ("INSERT INTO speeches(id,user_id,model,voice,text,state,detail,created,chat_id)"
                  " VALUES(?,1,'m','v','t','done','',0,?)")
        share = ("INSERT INTO chat_shares(id,user_id,token_hash,token_enc,pin_hash,snapshot,created,item_kind,item_id)"
                 " VALUES(?,1,?,x'00','p','{}',0,?,?)")
        conn.execute(speech, ("sp1", "group"))
        conn.execute(speech, ("sp2", "group"))
        conn.execute(share, ("h1", "t1", "speech_chats", "group"))
        for account, label in ((2, "a"), (20, "b")):
            conn.execute("INSERT INTO owui_accounts(id,user_id,label,base_url,who_enc,secret_enc,created)"
                         " VALUES(?,1,?,'https://o.test',x'00',x'00',0)", (account, label))
        conn.execute(share, ("h2", "t2", "owui", "2:abc"))
        conn.execute(share, ("h3", "t3", "owui", "20:abc"))
        conn.execute("DELETE FROM speeches WHERE id = 'sp1'")
        assert [r[0] for r in conn.execute("SELECT id FROM chat_shares WHERE item_kind = 'speech_chats'")] == ["h1"]
        conn.execute("DELETE FROM speeches WHERE id = 'sp2'")
        conn.execute("DELETE FROM owui_accounts WHERE id = 2")
        assert [r[0] for r in conn.execute("SELECT item_id FROM chat_shares")] == ["20:abc"]

        conn.execute("DELETE FROM users WHERE id=1")
        assert count("skills") == 0 and count("skill_defaults") == 1
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_shared_integration_migration_preserves_personal_rows_and_sequences():
    from contextlib import closing

    with closing(db.connect(":memory:")) as conn:
        install_schema(conn, 54)
        conn.execute("INSERT INTO users(id,login,name,pw_hash,created) VALUES(1,'owner','Owner','hash',0)")
        model = ("INSERT INTO connections(id,user_id,name,kind,base_url,token_enc,sections,created,server_only)"
                 " VALUES(?,?,'models','openai','https://x.test/v1',x'00','[]',0,1)")
        mcp = "INSERT INTO mcp_servers(id,user_id,name,url,secret_enc) VALUES(?,?,'tools','https://x.test/mcp',x'00')"
        conn.executemany(model, [(1, 1), (7, 1)])
        conn.executemany(mcp, [(1, 1), (9, 1)])
        conn.execute("INSERT INTO section_links VALUES(1,'chat',1,'[\"m\"]',0)")
        conn.execute("INSERT INTO section_defaults VALUES(1,'chat',1,'m')")
        conn.execute("DELETE FROM connections WHERE id=7")
        conn.execute("DELETE FROM mcp_servers WHERE id=9")

        db.migrate(conn)

        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert tuple(conn.execute("SELECT * FROM section_links").fetchone()) == (1, 'chat', 1, '["m"]', 0)
        assert tuple(conn.execute("SELECT * FROM section_defaults").fetchone()) == (1, 'chat', 1, 'm')
        assert conn.execute(model, (None, None)).lastrowid == 8
        assert conn.execute(mcp, (None, None)).lastrowid == 10
        conn.execute("DELETE FROM users WHERE id=1")
        assert [tuple(row) for row in conn.execute("SELECT id,user_id FROM connections")] == [(8, None)]
        assert [tuple(row) for row in conn.execute("SELECT id,user_id FROM mcp_servers")] == [(10, None)]


def test_step_57_adds_profiles_roles_dialog_mcp_state_and_previous_writer_works():
    """Шаг 57: профили подключений, роли, состояние MCP диалога (и согласие на передачу файлов), политика
    инструментов, медиа диалога, загрузки на MCP; прежний код пишет `chats` своим списком столбцов; профиль уходит
    с подключением, роль — из диалога, политика и загрузки — с сервером, загрузки — с вложением или медиа, медиа —
    с диалогом и учёткой."""
    from contextlib import closing
    import sqlite3
    with closing(db.connect(":memory:")) as conn:
        install_schema(conn, 56)
        conn.execute("INSERT INTO users(id,login,name,pw_hash,created) VALUES(1,'owner','Owner','hash',0)")
        conn.execute("INSERT INTO chats(id,user_id,title,created,updated) VALUES('before',1,'Keep',0,0)")
        db.migrate(conn)
        db.migrate(conn)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == db.VERSION == SCHEMA_VERSION

        def columns(table):
            return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        assert columns("connection_profiles") == {                         # параметры на модель — шаг 82
            "connection_id", "system_text", "params", "suggestions", "updated", "model_params"}
        assert columns("role_defaults") == {"id", "lang", "name", "text", "position", "builtin", "created", "updated"}
        assert columns("chat_roles") == {"id", "user_id", "name", "text", "position", "origin", "created", "updated"}
        assert columns("mcp_uploads") == {"attachment_id", "server_id", "artifact_id", "path", "stamp", "created"}
        assert {"role_id", "mcp_off", "mcp_tools_off"} <= columns("chats") and "roles_seeded" in columns("users")
        names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type IN ('trigger', 'index')")}
        assert {"connection_profiles_delete", "chat_roles_delete", "mcp_uploads_server_delete",
                "chat_roles_user"} <= names
        assert conn.execute("SELECT role_id, mcp_off, mcp_tools_off FROM chats").fetchone()[:] == (None, "[]", "{}")
        # прежний код: вставка диалога своим списком столбцов
        conn.execute("INSERT INTO chats(id,user_id,title,created,updated) VALUES('previous',1,'Old',0,0)")
        assert conn.execute("SELECT mcp_off, mcp_tools_off FROM chats WHERE id='previous'").fetchone()[:] == ("[]", "{}")

        cid = conn.execute("INSERT INTO connections(user_id,name,kind,base_url,token_enc,sections,created)"
                           " VALUES(1,'m','openai','https://x.test/v1',x'00','[]',0)").lastrowid
        conn.execute("INSERT INTO connection_profiles(connection_id, system_text, updated) VALUES(?, 'p', 1)", (cid,))
        assert conn.execute("SELECT params, suggestions FROM connection_profiles").fetchone()[:] == ("{}", "[]")
        conn.execute("DELETE FROM connections WHERE id = ?", (cid,))
        assert conn.execute("SELECT count(*) FROM connection_profiles").fetchone()[0] == 0

        conn.execute("INSERT INTO chat_roles(id,user_id,name,text,position) VALUES('r1',1,'Юрист','t',0)")
        conn.execute("UPDATE chats SET role_id = 'r1'")
        conn.execute("DELETE FROM chat_roles WHERE id = 'r1'")
        assert {r[0] for r in conn.execute("SELECT role_id FROM chats")} == {None}
        conn.execute("INSERT INTO role_defaults(name, text, position) VALUES('Юрист', 't', 0)")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO role_defaults(lang, name, text, position) VALUES('de', 'x', 't', 1)")

        sid = conn.execute("INSERT INTO mcp_servers(user_id,name,url,secret_enc)"
                           " VALUES(NULL,'tools','https://x.test/mcp','s')").lastrowid
        conn.execute("INSERT INTO media(id,user_id,rel_path,mime,size,has_thumb,download_name,created)"
                     " VALUES('m1',1,'u1/a','text/plain',1,0,'a',0)")
        upload = "INSERT INTO mcp_uploads VALUES(?, ?, 'art_1', '/in/a', 'stamp', 1)"
        for aid in ("a1", "a2"):
            conn.execute("INSERT INTO attachments(id,user_id,kind,name,media_id,created)"
                         " VALUES(?,1,'document','a','m1',0)", (aid,))
            conn.execute(upload, (aid, sid))
        conn.execute("DELETE FROM attachments WHERE id = 'a1'")
        assert [r[0] for r in conn.execute("SELECT attachment_id FROM mcp_uploads")] == ["a2"]
        conn.execute("DELETE FROM mcp_servers WHERE id = ?", (sid,))
        assert conn.execute("SELECT count(*) FROM mcp_uploads").fetchone()[0] == 0

        # согласие на передачу файлов, политика инструментов, медиа диалога и их загрузки на MCP
        assert columns("mcp_tool_policy") == {"server_id", "tool", "open_world", "confirm"}
        assert columns("chat_media") - {"deleted"} == {"id", "chat_id", "user_id", "name", "mime", "size", "media_id",
                                                       "created"}                     # корзина — шаг 58
        assert columns("mcp_media_uploads") == {"chat_media_id", "server_id", "artifact_id", "path", "stamp", "created"}
        names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type IN ('trigger', 'index')")}
        assert {"mcp_tool_policy_server_delete", "mcp_media_uploads_server_delete", "chat_media_chat"} <= names
        assert {r[0] for r in conn.execute("SELECT mcp_file_consent FROM chats")} == {"{}"}   # прежние и прежний код
        sid, other = (conn.execute("INSERT INTO mcp_servers(user_id,name,url,secret_enc)"
                                   " VALUES(NULL,'tools','https://x.test/mcp','s')").lastrowid for _ in range(2))
        policy = "INSERT INTO mcp_tool_policy VALUES(?, ?, ?, ?)"
        conn.execute(policy, (sid, "search", 1, "always"))
        conn.execute(policy, (sid, "read", None, None))
        conn.execute(policy, (other, "search", 0, "never"))
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(policy, (sid, "bad", 2, None))
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(policy, (sid, "search", 0, None))
        media = ("INSERT INTO chat_media(id, chat_id, user_id, name, mime, size, media_id, created)"
                 " VALUES(?, ?, 1, 'a.mp4', 'video/mp4', 1, 'm1', 0)")
        for mid, chat in (("cm1", "before"), ("cm2", "before"), ("cm3", "previous")):
            conn.execute(media, (mid, chat))
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(media, ("cm4", "missing"))
        assert "chat_media_chat" in " ".join(
            r[-1] for r in conn.execute("EXPLAIN QUERY PLAN SELECT * FROM chat_media WHERE chat_id = 'before'"))
        media_upload = "INSERT INTO mcp_media_uploads VALUES(?, ?, 'art_1', '/in/a.mp4', 'stamp', 1)"
        for mid in ("cm1", "cm2", "cm3"):
            conn.execute(media_upload, (mid, sid))
            conn.execute(media_upload, (mid, other))
        conn.execute("DELETE FROM chat_media WHERE id = 'cm1'")                 # загрузки — с медиа
        assert {r[0] for r in conn.execute("SELECT chat_media_id FROM mcp_media_uploads")} == {"cm2", "cm3"}
        conn.execute("DELETE FROM mcp_servers WHERE id = ?", (sid,))           # политика и загрузки — с сервером
        assert [tuple(r) for r in conn.execute("SELECT server_id, tool FROM mcp_tool_policy")] == [(other, "search")]
        assert {r[0] for r in conn.execute("SELECT server_id FROM mcp_media_uploads")} == {other}
        conn.execute("DELETE FROM chats WHERE id = 'previous'")                 # медиа — с диалогом, загрузки — с медиа
        assert [r[0] for r in conn.execute("SELECT id FROM chat_media")] == ["cm2"]
        assert [r[0] for r in conn.execute("SELECT chat_media_id FROM mcp_media_uploads")] == ["cm2"]
        conn.execute("DELETE FROM mcp_servers WHERE id = ?", (other,))
        assert conn.execute("SELECT count(*) FROM mcp_tool_policy").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM mcp_media_uploads").fetchone()[0] == 0
        conn.execute(media_upload, ("cm2", other))                              # загрузка уходит с учёткой

        conn.execute("INSERT INTO chat_roles(id,user_id,name,text,position) VALUES('r2',1,'x','t',0)")
        conn.execute("INSERT INTO chats(id,user_id,title,created,updated) VALUES('third',1,'T',0,0)")
        conn.execute(media, ("cm5", "third"))
        conn.execute("DELETE FROM users WHERE id = 1")
        assert conn.execute("SELECT count(*) FROM chat_roles").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM chat_media").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM mcp_media_uploads").fetchone()[0] == 0
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_step_58_adds_pause_trash_links_knowledge_and_previous_writer_works():
    """Шаг 58: ждущие ответы, корзина (`deleted`) с уходом записи из поиска, ссылки на файлы, защищённые MCP, память,
    базы знаний с FTS, язык речи. Прежний код (0.40.1) пишет своим списком столбцов — `deleted` остаётся NULL;
    `trash.ROLLBACK_58` защищает старый выпуск от доступа к защищённым данным."""
    from contextlib import closing
    import sqlite3
    import trash
    with closing(db.connect(":memory:")) as conn:
        install_schema(conn, 57)
        conn.execute("INSERT INTO users(id,login,name,pw_hash,created) VALUES(1,'owner','Owner','hash',0)")
        conn.execute("INSERT INTO chats(id,user_id,title,created,updated) VALUES('before',1,'Keep',0,0)")
        db.migrate(conn)
        db.migrate(conn)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == db.VERSION == SCHEMA_VERSION

        def columns(table):
            return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type IN ('trigger', 'index')")}
        for t in trash.TABLES:
            assert "deleted" in columns(t) and f"{t}_trash" in names
        assert {"chat_pending", "file_links", "user_memory", "knowledge_bases", "kb_documents",
                "kb_chunks", "kb_rules", "chat_kbs"} <= tables
        assert "kb_fts" in tables and {"kb_chunks_ai", "kb_chunks_ad", "chat_pending_open"} <= names
        assert {f"search_{t}_hide" for t in ("chats", "images", "videos", "speeches", "transcripts", "scans",
                                             "translations")} <= names
        assert "todo" in columns("messages") and "memory_on" in columns("users")
        assert "protected" in columns("mcp_servers") and "protected_used" in columns("chats")
        assert "language" in columns("transcripts") and "language" in columns("speeches")
        assert columns("file_links") == {"id", "token_hash", "user_id", "server_id", "stamp", "path_enc", "name_enc",
                                         "size", "mtime", "created", "expires", "revoked", "content_digest"}
        assert conn.execute("SELECT deleted, protected_used FROM chats").fetchone()[:] == (None, 0)

        # прежний код: вставки своим списком столбцов
        conn.execute("INSERT INTO chats(id,user_id,title,created,updated) VALUES('previous',1,'Old',0,0)")
        image = ("INSERT INTO images(id, user_id, kind, model, prompt, size, seed, media_id, state, detail, created)"
                 " VALUES(?, 1, 'generation', 'flux', ?, '1024x1024', 1, NULL, 'done', '', 0)")
        conn.execute(image, ("img1", "кот на крыше"))
        conn.execute(image, ("img2", "собака в парке"))
        assert {r[0] for r in conn.execute("SELECT deleted FROM chats UNION ALL SELECT deleted FROM images")} == {None}
        conn.execute("INSERT INTO messages(id,chat_id,role,content,status,via,created)"
                     " VALUES('m1','previous','user','привет','done','server',0)")

        def docs(section, item):
            return conn.execute("SELECT count(*) FROM search_docs WHERE section = ? AND item = ?",
                                (section, item)).fetchone()[0]
        assert docs("photo", "img1") == 1 and docs("chat", "previous") == 2
        conn.execute("UPDATE images SET deleted = 1 WHERE id = 'img1'")
        conn.execute("UPDATE chats SET deleted = 1 WHERE id = 'previous'")
        assert docs("photo", "img1") == 0 and docs("photo", "img2") == 1
        assert docs("chat", "previous") == 0 and docs("chat", "before") == 1

        # ждущий ответ: вид и исход — из перечня
        conn.execute("INSERT INTO chat_pending(id,chat_id,message_id,kind,payload,created)"
                     " VALUES('p1','previous','m1','confirm','{}',0)")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO chat_pending(id,chat_id,message_id,kind,payload,created)"
                         " VALUES('p2','previous','m1','other','{}',0)")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE chat_pending SET outcome = 'maybe'")

        # знания: документ — либо базы, либо вложения; куски ищутся через FTS и уходят из него
        conn.execute("INSERT INTO knowledge_bases(id,user_id,name,created) VALUES('kb1',1,'Base',0)")
        conn.execute("INSERT INTO kb_documents(id,kb_id,user_id,name,state,created) VALUES('d1','kb1',1,'a','ready',0)")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO kb_documents(id,user_id,name,state,created) VALUES('d2',1,'a','ready',0)")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO kb_documents(id,kb_id,user_id,name,state,created)"
                         " VALUES('d3','kb1',1,'a','done',0)")
        chunk = conn.execute("INSERT INTO kb_chunks(doc_id,n,text) VALUES('d1',0,'Договор аренды склада')").lastrowid

        def found(word):
            return [r[0] for r in conn.execute("SELECT rowid FROM kb_fts WHERE kb_fts MATCH ?", (word,))]
        assert found("аренды") == [chunk]
        conn.execute("DELETE FROM kb_chunks WHERE id = ?", (chunk,))
        assert found("аренды") == []

        conn.execute("INSERT INTO knowledge_bases(id,user_id,name,created,deleted) VALUES('kb2',1,'Gone',0,1)")
        conn.execute("UPDATE chats SET protected_used = 1")
        add_mcp = ("INSERT INTO mcp_servers(id,user_id,name,url,secret_enc,enabled,protected)"
                   " VALUES(?,NULL,?,'https://tools.test/mcp',x'00',?,?)")
        conn.executemany(add_mcp, [(1, "Enabled protected", 1, 1), (2, "Disabled protected", 0, 1),
                                   (3, "Enabled public", 1, 0)])
        with pytest.raises(sqlite3.IntegrityError, match="no_protected_chats = 1"):
            conn.executescript(trash.ROLLBACK_58)
        assert not conn.in_transaction
        assert conn.execute("SELECT count(*) FROM images").fetchone()[0] == 2
        assert conn.execute("SELECT enabled FROM mcp_servers WHERE id = 1").fetchone()[0] == 1
        assert not conn.execute("SELECT 1 FROM settings WHERE key = ?", (trash.ROLLBACK_MCP_KEY,)).fetchone()
        conn.execute("UPDATE chats SET protected_used = 0 WHERE id = 'before'")
        conn.executescript(trash.ROLLBACK_58)
        conn.executescript(trash.ROLLBACK_58)                              # повтор не затирает сохранённый признак
        assert [r[0] for r in conn.execute("SELECT enabled FROM mcp_servers ORDER BY id")] == [0, 0, 1]

        import access
        import state
        previous_db, state.DB = state.DB, conn
        try:
            access.forward()                                             # старт старой версии не восстановит MCP
            assert conn.execute("SELECT enabled FROM mcp_servers WHERE id = 1").fetchone()[0] == 0
            trash.forward()
            trash.forward()
        finally:
            state.DB = previous_db
        assert [r[0] for r in conn.execute("SELECT enabled FROM mcp_servers ORDER BY id")] == [1, 0, 1]
        assert not conn.execute("SELECT 1 FROM settings WHERE key = ?", (trash.ROLLBACK_MCP_KEY,)).fetchone()
        assert [r[0] for r in conn.execute("SELECT id FROM chats")] == ["before"]
        assert [r[0] for r in conn.execute("SELECT id FROM images")] == ["img2"]
        assert [r[0] for r in conn.execute("SELECT id FROM knowledge_bases")] == ["kb1"]
        assert conn.execute("SELECT count(*) FROM chat_pending").fetchone()[0] == 0     # каскадом с чатом
        conn.execute("DELETE FROM users WHERE id = 1")
        assert conn.execute("SELECT count(*) FROM knowledge_bases").fetchone()[0] == 0
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_step_61_trashes_voice_samples_aside_and_previous_writer_works():
    """Шаг 61: корзина образцов голоса — своя таблица отметок `voice_sample_trash` и вид `voice_sample_items`
    (образец с `deleted`), а не столбец `voice_samples`: прежний код вставляет образец без списка столбцов
    (`INSERT INTO voice_samples VALUES (7 значений)`) и с лишним столбцом упал бы. «Вернуть» — UPDATE вида;
    образец, удалённый прежним кодом, уносит отметку каскадом; `trash.ROLLBACK_61` окончательно удаляет образцы
    корзины."""
    from contextlib import closing
    import trash
    with closing(db.connect(":memory:")) as conn:
        install_schema(conn, 60)
        conn.execute("INSERT INTO users(id,login,name,pw_hash,created) VALUES(1,'owner','Owner','hash',0)")
        voice = ("INSERT INTO voices(id, user_id, name, ref_text, media_id, duration, created)"
                 " VALUES(?,1,'Voice','Reference',?,8,0)")
        conn.execute(voice, ("before", "before-audio"))
        db.migrate(conn)
        db.migrate(conn)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == db.VERSION == SCHEMA_VERSION

        # прежний код: голос (первый образец — триггером) и образец без списка столбцов
        conn.execute(voice, ("previous", "previous-audio"))
        conn.execute("INSERT INTO voice_samples VALUES('second','previous',1,'Two','second-audio',7,1)")
        conn.execute("INSERT INTO voice_samples VALUES('third','previous',1,'Three','third-audio',7,2)")
        assert {tuple(r) for r in conn.execute("SELECT id, deleted FROM voice_sample_items")} == {
            ("before", None), ("previous", None), ("second", None), ("third", None)}

        conn.execute("INSERT INTO voice_sample_trash(id, deleted) VALUES('second', 5), ('third', 6)")
        assert conn.execute("SELECT deleted FROM voice_sample_items WHERE id = 'second'").fetchone()[0] == 5
        conn.execute("UPDATE voice_sample_items SET deleted = NULL WHERE id = 'second'")      # «Вернуть»
        assert [r[0] for r in conn.execute("SELECT id FROM voice_sample_trash")] == ["third"]
        conn.execute("DELETE FROM voice_samples WHERE id = 'third'")                          # прежний код
        assert conn.execute("SELECT count(*) FROM voice_sample_trash").fetchone()[0] == 0

        conn.execute("INSERT INTO voice_sample_trash(id, deleted) VALUES('second', 7)")
        conn.executescript(trash.ROLLBACK_61)
        assert sorted(r[0] for r in conn.execute("SELECT id FROM voice_samples")) == ["before", "previous"]
        assert conn.execute("SELECT count(*) FROM voice_sample_trash").fetchone()[0] == 0
        conn.execute("INSERT INTO voice_sample_trash(id, deleted) VALUES('before', 8)")
        conn.execute("DELETE FROM users WHERE id = 1")
        assert conn.execute("SELECT count(*) FROM voice_sample_trash").fetchone()[0] == 0
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_step_62_marks_shared_mcp_dialog_default_and_previous_writer_works():
    """Шаг 95 снимает прежнее умолчание, старый SQL после отката сохраняет прежний DEFAULT."""
    from contextlib import closing
    with closing(db.connect(":memory:")) as conn:
        install_schema(conn, 61)
        add = "INSERT INTO mcp_servers(name,url,secret_enc,enabled,protected,user_id) VALUES(?,'https://x.test/mcp',x'00',1,0,NULL)"
        conn.execute(add, ("before",))
        db.migrate(conn)
        db.migrate(conn)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == db.VERSION == SCHEMA_VERSION
        conn.execute(add, ("previous",))
        assert [tuple(r) for r in conn.execute("SELECT name, dialog_default FROM mcp_servers ORDER BY id")] == [
            ("before", 0), ("previous", 1)]


def test_step_63_adds_mirror_groups_and_previous_writer_works():
    """Шаг 63: группы копий зеркал, копии, пары и `mirror_legacy`; `project_mirrors` не меняется — прежний код
    по-прежнему пишет в него; удаление учётки уносит группы, копии и пары каскадом."""
    from contextlib import closing
    with closing(db.connect(":memory:")) as conn:
        install_schema(conn, 62)
        conn.execute("INSERT INTO users(id,login,name,pw_hash,created) VALUES(1,'owner','Owner','hash',0)")
        agent = ("INSERT INTO agents(id,user_id,name,key_hash,has_pin,projects_root,cc_version,created,last_seen)"
                 " VALUES(?,1,?,?,0,'root','1',0,0)")
        conn.execute(agent, (1, "A", "hash-a"))
        conn.execute(agent, (2, "B", "hash-b"))
        mirror = ("INSERT INTO project_mirrors(source,project,destination,root,name_key,location)"
                  " VALUES(1,?,2,'root',?,x'00')")
        conn.execute(mirror, ("before", "one"))
        db.migrate(conn)
        db.migrate(conn)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == db.VERSION == SCHEMA_VERSION
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert {"mirror_groups", "mirror_copies", "mirror_pairs", "mirror_legacy"} <= tables
        conn.execute(mirror, ("previous", "two"))                                       # прежний код
        assert conn.execute("SELECT count(*) FROM project_mirrors").fetchone()[0] == 2

        conn.execute("INSERT INTO mirror_groups(id,user_id,exclude) VALUES(1,1,x'00')")
        conn.execute("INSERT INTO mirror_copies(id,grp,agent,project) VALUES(1,1,1,'before')")
        conn.execute("INSERT INTO mirror_copies(id,grp,agent,root,name_key,location,held)"
                     " VALUES(2,1,2,'root','one',x'00',x'00')")
        conn.execute("INSERT INTO mirror_pairs(a,b,state_b,synced) VALUES(1,2,x'00',5)")
        conn.execute("INSERT INTO mirror_legacy(id) VALUES(1)")
        conn.execute("DELETE FROM users WHERE id = 1")
        for table in ("mirror_groups", "mirror_copies", "mirror_pairs", "project_mirrors"):
            assert conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_step_66_adds_cleaner_route_columns_and_previous_writer_works():
    """Шаг 66: `connections.via_cleaner` и `messages.cleaner_request` — прежние строки и вставка прежнего кода
    (своим списком столбцов) получают умолчания; таблица отката пуста."""
    from contextlib import closing
    with closing(db.connect(":memory:")) as conn:
        install_schema(conn, 65)
        conn.execute("INSERT INTO users(id,login,name,pw_hash,created) VALUES(1,'owner','Owner','hash',0)")
        add = ("INSERT INTO connections(user_id,name,kind,base_url,token_enc,sections,created,server_only,cleaner,s06)"
               " VALUES(1,?,'openai','https://x.test/v1',x'00','[]',0,1,0,0)")
        conn.execute(add, ("before",))
        conn.execute("INSERT INTO chats(id,user_id,title,created,updated) VALUES('c',1,'t',0,0)")
        conn.execute("INSERT INTO messages(id,chat_id,role,content,status,via,created)"
                     " VALUES('m1','c','user','hi','done','server',0)")
        db.migrate(conn)
        db.migrate(conn)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == db.VERSION
        columns = {t: {r[1]: r for r in conn.execute(f"PRAGMA table_info({t})")} for t in ("connections", "messages")}
        assert columns["connections"]["via_cleaner"][2:5] == ("INTEGER", 1, "0")        # NOT NULL DEFAULT 0
        assert "cleaner_request" in columns["messages"]

        conn.execute(add, ("previous",))                                              # прежний код
        conn.execute("INSERT INTO messages(id,chat_id,role,content,status,via,created)"
                     " VALUES('m2','c','user','hi','done','server',0)")
        assert [tuple(r) for r in conn.execute("SELECT name, via_cleaner FROM connections ORDER BY id")] == [
            ("before", 0), ("previous", 0)]
        assert [r[0] for r in conn.execute("SELECT cleaner_request FROM messages")] == [None, None]
        assert conn.execute("SELECT count(*) FROM cleaner_rollback").fetchone()[0] == 0

        # контексты: прежний код вставляет без списка столбцов и ставит удаление своим списком — признак `route` 0;
        # контекст с отметкой `cleaner_route_contexts` триггер переносит в очередь с `route` 1 и снимает отметку
        context = "INSERT INTO cleaner_contexts VALUES (?, 1, 'chat', 'c', 1, ?, 'https://x.test', x'01', 0)"
        conn.execute(context, ("old", "r-old"))
        conn.execute(context.replace("'chat'", "'translate'"), ("new", "r-new"))
        conn.execute("INSERT INTO cleaner_route_contexts(id) VALUES ('new')")
        conn.execute("INSERT INTO cleaner_deletions(id, user_id, remote_id, base_url, token_enc, queued)"
                     " VALUES ('queued', 1, 'r-q', 'https://x.test', x'01', 0)")
        conn.execute("DELETE FROM cleaner_contexts")
        assert dict(conn.execute("SELECT id, route FROM cleaner_deletions").fetchall()) == {
            "queued": 0, "old": 0, "new": 1}
        assert conn.execute("SELECT count(*) FROM cleaner_route_contexts").fetchone()[0] == 0
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_step_67_preserves_existing_translation_cleaner_provenance():
    from contextlib import closing
    with closing(db.connect(":memory:")) as conn:
        install_schema(conn, 66)
        conn.execute("INSERT INTO users(id,login,name,pw_hash,created) VALUES(1,'owner','Owner','hash',0)")
        conn.executemany("INSERT INTO translations(id,user_id,kind,model,source_lang,target_lang,name,state,detail,created)"
                         " VALUES(?,1,'text','model','en','ru','translation','done','',0)", [("routed",), ("direct",)])
        conn.execute("INSERT INTO cleaner_contexts VALUES ('c',1,'translate','routed',2,'r','https://x.test',x'01',0)")
        db.migrate(conn)
        conn.execute("DELETE FROM cleaner_contexts WHERE id = 'c'")
        assert dict(conn.execute("SELECT id, cleaner_used FROM translations")) == {"routed": 1, "direct": None}
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_step_68_adds_open_webui_drafts_to_existing_accounts():
    from contextlib import closing
    with closing(db.connect(":memory:")) as conn:
        install_schema(conn, 67)
        conn.execute("INSERT INTO users(id,login,name,pw_hash,created) VALUES(1,'owner','Owner','hash',0)")
        conn.execute("INSERT INTO owui_accounts(id,user_id,label,base_url,who_enc,secret_enc,created)"
                     " VALUES(2,1,'Server','https://example.com',x'00',x'01',0)")
        db.migrate(conn)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == db.VERSION
        assert conn.execute("SELECT id FROM owui_accounts").fetchone()[0] == 2
        conn.execute("INSERT INTO owui_file_drafts VALUES(2,'draft')")
        conn.execute("DELETE FROM owui_accounts WHERE id = 2")
        assert conn.execute("SELECT count(*) FROM owui_file_drafts").fetchone()[0] == 0
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_step_69_adds_authenticator_and_login_notice_to_existing_accounts():
    from contextlib import closing
    with closing(db.connect(":memory:")) as conn:
        install_schema(conn, 68)
        conn.execute("INSERT INTO users(id,login,name,pw_hash,created) VALUES(1,'owner','Owner','hash',0)")
        db.migrate(conn)
        assert conn.execute("SELECT totp_secret, totp_step, login_notice FROM users").fetchone()[:] == (None, 0, 1)
        conn.execute("INSERT INTO totp_backup VALUES(1,'d')")
        conn.execute("DELETE FROM users WHERE id = 1")
        assert conn.execute("SELECT count(*) FROM totp_backup").fetchone()[0] == 0


def test_step_49_keeps_connections_with_their_links_and_never_reuses_an_id():
    """Пересборка `connections` не теряет связи разделов (DROP с FK каскадом унёс бы их); id удалённого — не новому,
    и прежний код (вставка своим списком столбцов) получает тот же монотонный id; триггер Cleaner жив."""
    from contextlib import closing
    with closing(db.connect(":memory:")) as conn:
        install_schema(conn, 48)
        conn.execute("INSERT INTO users(id,login,name,pw_hash,created) VALUES(1,'owner','Owner','hash',0)")
        add = ("INSERT INTO connections(user_id,name,kind,base_url,token_enc,sections,created,passport,cleaner,s06)"
               " VALUES(1,?,'openai','https://x.test',x'00','[]',0,'{}',?,1)")
        conn.execute(add, ("first", 0))
        conn.execute(add, ("second", 1))
        conn.execute("INSERT INTO section_links VALUES(1,'chat',2,'[\"m\"]',0)")
        conn.execute("INSERT INTO section_defaults VALUES(1,'chat',2,'m')")
        conn.execute("INSERT INTO cleaner_contexts VALUES('c',1,'chat','chat',2,'r','https://x.test',x'00',0)")
        db.migrate(conn)
        db.migrate(conn)
        assert [tuple(r) for r in conn.execute("SELECT id,name,passport,cleaner,s06 FROM connections")] == [
            (1, "first", "{}", 0, 1), (2, "second", "{}", 1, 1)]
        assert conn.execute("SELECT connection_id, models FROM section_links").fetchone()[:] == (2, '["m"]')
        assert conn.execute("SELECT connection_id, model FROM section_defaults").fetchone()[:] == (2, "m")
        conn.execute("DELETE FROM connections WHERE id = 2")
        assert conn.execute("SELECT count(*) FROM section_links").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM cleaner_contexts").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM cleaner_deletions").fetchone()[0] == 1
        conn.execute(add, ("third", 0))
        assert conn.execute("SELECT max(id) FROM connections").fetchone()[0] == 3
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_step_42_preserves_references_and_accepts_previous_voice_writer():
    from contextlib import closing
    with closing(db.connect(":memory:")) as conn:
        install_schema(conn, 41)
        conn.execute("INSERT INTO users(id,login,name,pw_hash,created) VALUES(1,'owner','Owner','hash',0)")
        insert = ("INSERT INTO voices(id, user_id, name, ref_text, media_id, duration, created)"   # как прежний код
                  " VALUES(?,1,'Voice','Reference',?,8,0)")
        conn.execute(insert, ('before', 'before-audio'))
        db.migrate(conn)
        db.migrate(conn)
        assert conn.execute("SELECT id,voice_id,ref_text,media_id FROM voice_samples").fetchone()[:] == (
            'before', 'before', 'Reference', 'before-audio')
        conn.execute(insert, ('previous-writer', 'previous-audio'))
        assert conn.execute("SELECT count(*) FROM voice_samples").fetchone()[0] == 2
        conn.execute("DELETE FROM voices WHERE id='before'")
        assert conn.execute("SELECT id FROM voice_samples").fetchone()[0] == 'previous-writer'
        conn.execute("DELETE FROM users WHERE id=1")
        assert conn.execute("SELECT count(*) FROM voice_samples").fetchone()[0] == 0


def test_step_41_preserves_legacy_chats_and_accepts_previous_writer():
    """Прежние отметки не выдаём за создание в Studio; старый код по-прежнему может писать свои столбцы."""
    from contextlib import closing
    import sqlite3

    with closing(db.connect(":memory:")) as conn:
        install_schema(conn, 40)
        conn.execute("INSERT INTO users(id,login,name,pw_hash,created) VALUES(1,'owner','Owner','hash',0)")
        conn.execute("INSERT INTO agents(id,user_id,name,key_hash,created) VALUES(1,1,'PC','key',0)")
        insert = ("INSERT INTO code_chats(user_id,agent_id,project,session_id,state,created,updated)"
                  " VALUES(1,1,'project',?,'open',10,20)")
        conn.execute(insert, ('legacy',))
        db.migrate(conn)
        db.migrate(conn)
        assert conn.execute("SELECT session_id,state,created,updated,origin FROM code_chats").fetchone()[:] == (
            'legacy', 'open', 10, 20, 'other')
        conn.execute(insert, ('previous-writer',))
        assert conn.execute("SELECT origin FROM code_chats WHERE session_id='previous-writer'").fetchone()[0] == 'other'
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE code_chats SET origin='invalid'")
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


@pytest.mark.integration
def test_step_38_keeps_owner_workspace_and_cascades_membership(migration_db):
    conn = migration_db
    install_schema(conn, 37)
    conn.executemany("INSERT INTO users(id,login,name,pw_hash,created) VALUES(?,?,?,'hash',0)",
                     [(1, 'owner', 'Owner'), (2, 'friend', 'Friend')])
    conn.execute("INSERT INTO agents(id,user_id,name,key_hash,created) VALUES(1,1,'PC','key',0)")
    conn.execute("INSERT INTO code_tabs(user_id,agent_id,project,touched) VALUES(1,1,'p',0)")
    db.migrate(conn)
    db.migrate(conn)
    assert conn.execute("SELECT user_id,agent_id,project FROM code_tabs").fetchone()[:] == (1, 1, 'p')
    conn.execute("INSERT INTO project_members(agent_id,project,user_id,created) VALUES(1,'p',2,0)")
    conn.execute("INSERT INTO code_member_tabs(user_id,agent_id,project,touched) VALUES(2,1,'p',0)")
    conn.execute("DELETE FROM users WHERE id=2")
    assert conn.execute("SELECT count(*) FROM project_members").fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM code_member_tabs").fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM code_tabs").fetchone()[0] == 1


@pytest.mark.integration
def test_step_31_keeps_history_and_cascades_acknowledgements_with_chat(migration_db):
    conn = migration_db
    install_schema(conn, 30)
    conn.execute("INSERT INTO users(id,login,name,pw_hash,created) VALUES(1,'owner','Owner','hash',0)")
    conn.execute("INSERT INTO chats(id,user_id,title,created,updated) VALUES('chat',1,'Keep history',0,0)")
    db.migrate(conn)
    assert conn.execute('SELECT title FROM chats').fetchone()[0] == 'Keep history'
    conn.execute("INSERT INTO chat_turn_requests VALUES('chat','request','fingerprint','user','answer')")
    conn.execute("DELETE FROM chats WHERE id='chat'")
    assert conn.execute('SELECT count(*) FROM chat_turn_requests').fetchone()[0] == 0
    assert conn.execute('PRAGMA foreign_key_check').fetchall() == []
    conn.close()


@pytest.mark.integration
def test_step_34_keeps_sessions_and_cascades_security_events_with_the_account(migration_db):
    """Шаг 34: прежние сессии живы (новые столбцы — NULL), прежний код заводит сессии без них; журнал уходит с
    учёткой, а сессия — с push и ntfy устройства, как прежде."""
    conn = migration_db
    install_schema(conn, 33)
    conn.execute("INSERT INTO users(id, login, name, pw_hash, created) VALUES (1, 'u', 'U', 'h', 0)")
    conn.execute("INSERT INTO sessions(digest, user_id, csrf, expires, renewed, mobile, seen) VALUES ('d', 1, 'c', 9, 1, 1, 5)")
    db.migrate(conn); db.migrate(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == db.VERSION
    assert tuple(conn.execute("SELECT seen, mobile, created, device, active FROM sessions").fetchone()) == (5, 1, None, None, None)
    # прежний код (откат): вставка сессии своим списком столбцов
    conn.execute("INSERT INTO sessions(digest, user_id, csrf, expires, renewed, seen) VALUES ('old', 1, 'c', 9, 1, 1)")
    conn.execute("INSERT INTO security_events(user_id, created, kind) VALUES (1, 1, 'login')")
    conn.execute("DELETE FROM users WHERE id = 1")
    assert conn.execute("SELECT count(*) FROM security_events").fetchone()[0] == 0
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


@pytest.mark.integration
def test_step_35_adds_the_answer_error_and_keeps_messages(migration_db):
    """Шаг 35: причина отказа ответа — `messages.error`, у прежних строк NULL. Прежний код (вставка по именам
    столбцов, выборка `*` по именам) с новой базой работает."""
    conn = migration_db
    install_schema(conn, 34)
    conn.execute("INSERT INTO users(id,login,name,pw_hash,created) VALUES(1,'u','U','h',0)")
    conn.execute("INSERT INTO chats(id,user_id,title,created,updated) VALUES('c',1,'Keep',0,0)")
    conn.execute("INSERT INTO messages(id,chat_id,role,content,status,via,created)"
                 " VALUES('m','c','assistant','','error','server',0)")
    db.migrate(conn)
    db.migrate(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == db.VERSION
    assert tuple(conn.execute("SELECT content, status, error FROM messages").fetchone()) == ('', 'error', None)
    conn.execute("INSERT INTO messages(id,chat_id,role,content,status,via,model,created)"      # как прежний код
                 " VALUES('n','c','user','x','done','server',NULL,1)")
    row = conn.execute("SELECT * FROM messages WHERE id='n'").fetchone()
    assert (row["content"], row["error"]) == ('x', None)
    conn.close()


@pytest.mark.integration
def test_step_25_keeps_profile_and_gives_existing_users_initial_quick_actions(migration_db):
    conn = migration_db
    install_schema(conn, 24)
    conn.execute("INSERT INTO users(login, name, pw_hash, created, theme, code_defaults)"
                 " VALUES ('owner', 'Owner', 'hash', 0, 'dark', ?)", ('{"codex":{"effort":"high"}}',))
    db.migrate(conn); db.migrate(conn)
    assert conn.execute("SELECT theme, code_defaults, code_quick_actions FROM users").fetchone()[:] == (
        'dark', '{"codex":{"effort":"high"}}', None)
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    conn.close()


@pytest.mark.integration
def test_step_27_defaults_existing_users_to_moscow_without_changing_their_data(migration_db):
    conn = migration_db
    install_schema(conn, 26)
    conn.execute("INSERT INTO users(login, name, pw_hash, created, theme) VALUES ('owner', 'Owner', 'hash', 0, 'dark')")
    db.migrate(conn)
    assert conn.execute('SELECT timezone, theme FROM users').fetchone()[:] == ('Europe/Moscow', 'dark')
    conn.execute("UPDATE users SET timezone = 'Asia/Kathmandu'")
    db.migrate(conn)
    assert conn.execute('SELECT timezone FROM users').fetchone()[0] == 'Asia/Kathmandu'
    assert conn.execute('PRAGMA foreign_key_check').fetchall() == []
    conn.close()


@pytest.mark.integration
def test_step_28_keeps_profile_and_cascades_attention_with_computer(migration_db):
    conn = migration_db
    install_schema(conn, 27)
    conn.execute("INSERT INTO users(id, login, name, pw_hash, created, timezone) VALUES (1, 'u', 'U', 'h', 0, 'UTC')")
    conn.execute("INSERT INTO agents(id, user_id, name, key_hash, created) VALUES (1, 1, 'PC', 'k', 0)")
    db.migrate(conn)
    conn.execute("INSERT INTO code_attention VALUES (1, 'p', 'c', 'r', 1, 0)")
    db.migrate(conn)
    assert conn.execute('SELECT timezone FROM users').fetchone()[0] == 'UTC'
    assert conn.execute('SELECT seen FROM code_attention').fetchone()[0] == 0
    conn.execute('DELETE FROM agents WHERE id = 1')
    assert conn.execute('SELECT * FROM code_attention').fetchall() == []
    assert conn.execute('PRAGMA foreign_key_check').fetchall() == []
    conn.close()


def test_migrate_brings_a_version_1_base_up_keeping_its_rows(migration_db):
    """База прода — версии 1: шаг добавляет столбцы, строки и настройки остаются."""
    conn = migration_db
    install_schema(conn, 1)
    conn.execute("INSERT INTO users(id, login, name, pw_hash, created) VALUES (1, 'u', 'U', 'h', 0)")
    conn.execute("INSERT INTO images(id, user_id, kind, model, prompt, size, seed, state, detail, created)"
                 " VALUES ('i1', 1, 'edit', 'snofs', 'p', '64x48', 1, 'done', 'готово', 0)")
    db.migrate(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == db.VERSION
    assert conn.execute("SELECT id, mask_media_id FROM images").fetchone()[:] == ("i1", None)
    assert "alive_at" in [r[1] for r in conn.execute("PRAGMA table_info(messages)")]


@pytest.mark.integration
def test_migrate_brings_a_version_2_base_up_keeping_its_rows(migration_db):
    """База прода — версии 2: шаг добавляет столбцы цепочки, строки остаются без неё."""
    conn = migration_db
    install_schema(conn, 2)
    conn.execute("INSERT INTO users(id, login, name, pw_hash, created) VALUES (1, 'u', 'U', 'h', 0)")
    conn.execute("INSERT INTO images(id, user_id, kind, model, prompt, size, seed, state, detail, created)"
                 " VALUES ('i1', 1, 'edit', 'snofs', 'p', '64x48', 1, 'done', 'готово', 0)")
    db.migrate(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == db.VERSION
    assert conn.execute("SELECT id, chain IS NULL FROM images").fetchone()[:] == ("i1", 1)
    assert "chain" in [r[1] for r in conn.execute("PRAGMA table_info(videos)")]


@pytest.mark.integration
def test_migrate_links_a_version_3_base_to_every_section(migration_db):
    """Шаг 4: srvllm — во всех шести разделах с перечнем, чат — с моделью пользователя; openai — в чате.
    Шаг 16 добавляет srvllm в «Распознавание»."""
    conn = migration_db
    install_schema(conn, 3)
    ins = ("INSERT INTO connections(id, user_id, name, kind, base_url, token_enc, sections, created)"
           " VALUES (?, 1, 'c', ?, ?, x'00', ?, 0)")
    conn.execute("INSERT INTO users(id, login, name, pw_hash, created) VALUES (1, 'u', 'U', 'h', 0)")
    conn.execute(ins, (7, "srvllm", "http://10.77.1.15:4000", '["chat","photo","video"]'))
    conn.execute(ins, (8, "openai", "https://cloud.test/v1", '["chat"]'))
    conn.execute("UPDATE users SET default_connection_id = 7, default_model = 'gemma4-abl'")
    db.migrate(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == db.VERSION
    links = {(r[0], r[1]): json.loads(r[2]) for r in conn.execute("SELECT connection_id, section, models FROM section_links")}
    assert links == {(7, "chat"): ["gemma4-abl"], (7, "photo"): ["lustify", "flux"], (7, "video"): ["wan"],
                     (7, "transcribe"): ["whisperx"], (7, "speech"): ["qwen3-tts", "f5-tts"],
                     (7, "dictation"): ["gigaam", "whisperx"],
                     (7, "ocr"): ["hunyuan-ocr"], (8, "chat"): []}
    defaults = dict(((r[0]), (r[1], r[2])) for r in conn.execute("SELECT section, connection_id, model FROM section_defaults"))
    assert defaults == {"chat": (7, "gemma4-abl"), "photo": (7, "lustify"), "video": (7, "wan"),
                        "transcribe": (7, "whisperx"), "speech": (7, "qwen3-tts"), "dictation": (7, "gigaam"),
                        "ocr": (7, "hunyuan-ocr")}


def test_deleting_a_user_cascades(migration_db, fresh_schema):
    conn = migration_db
    conn.deserialize(fresh_schema)
    conn.execute("INSERT INTO users(id, login, name, pw_hash, created) VALUES (1, 'u', 'U', 'h', 0)")
    conn.execute("INSERT INTO sessions(digest, user_id, csrf, expires, renewed) VALUES ('d', 1, 'c', 1, 0)")
    conn.execute("INSERT INTO chats(id, user_id, created, updated) VALUES ('c1', 1, 0, 0)")
    conn.execute("INSERT INTO messages(id, chat_id, role, content, status, via, created)"
                 " VALUES ('m1', 'c1', 'user', 'hi', 'done', 'server', 0)")
    conn.execute("DELETE FROM users WHERE id = 1")
    for table in ("users", "sessions", "chats", "messages"):
        assert conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0, table


@pytest.mark.integration  # Пять вызовов scrypt с рабочими параметрами занимали 1,35–1,94 с под xdist.
def test_password_hash_roundtrip_and_salt():
    a, b = security.hash_password("correct horse"), security.hash_password("correct horse")
    assert a != b and a.startswith("scrypt$32768$8$1$")
    assert security.verify_password("correct horse", a) and not security.verify_password("wrong", a)
    assert not security.verify_password("x", security.DUMMY_HASH)


def test_token_encryption_needs_the_same_key(env, monkeypatch):
    cfg = config.load()
    monkeypatch.setattr(state, "CFG", cfg)
    blob = security.encrypt("sk-secret")
    assert isinstance(blob, bytes) and b"sk-secret" not in blob
    assert security.decrypt(blob) == "sk-secret"
    monkeypatch.setattr(state, "CFG", dataclasses.replace(cfg, data_key=Fernet.generate_key().decode()))
    with pytest.raises(InvalidToken):
        security.decrypt(blob)


@pytest.mark.integration
def test_migrate_adds_the_speech_tables_to_a_version_4_base(migration_db):
    conn = migration_db
    install_schema(conn, 4)
    conn.execute("INSERT INTO users(id, login, name, pw_hash, created) VALUES (1, 'u', 'U', 'h', 0)")
    db.migrate(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == db.VERSION
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert {"transcripts", "voices", "speeches"} <= tables
    assert conn.execute("SELECT count(*) FROM users").fetchone()[0] == 1


@pytest.mark.integration
def test_migrate_gives_a_version_5_base_an_empty_view_choice(migration_db):
    """Шаг 6: вид ленты — в учётке; у прежних учёток выбора нет — разделы берут свой вид по умолчанию."""
    conn = migration_db
    install_schema(conn, 5)
    conn.execute("INSERT INTO users(id, login, name, pw_hash, created) VALUES (1, 'u', 'U', 'h', 0)")
    db.migrate(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == db.VERSION
    assert conn.execute("SELECT views FROM users").fetchone()[0] == "{}"


@pytest.mark.integration
def test_migrate_adds_the_screen_lock_to_a_version_6_base(migration_db):
    """Шаг 7: блокировка на телефоне выключена у прежних учёток, прежние сессии — без отметок."""
    conn = migration_db
    install_schema(conn, 6)
    conn.execute("INSERT INTO users(id, login, name, pw_hash, created) VALUES (1, 'u', 'U', 'h', 0)")
    conn.execute("INSERT INTO sessions(digest, user_id, csrf, expires, renewed) VALUES ('d', 1, 'c', 9e12, 0)")
    db.migrate(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == db.VERSION
    assert conn.execute("SELECT screen_lock FROM users").fetchone()[0] == 0
    assert conn.execute("SELECT mobile, seen IS NULL FROM sessions").fetchone()[:] == (0, 1)
    assert conn.execute("SELECT count(*) FROM passkeys").fetchone()[0] == 0


@pytest.mark.integration
def test_migrate_adds_the_purge_queue_to_a_version_7_base(migration_db):
    """Шаг 8: очередь удаления файлов — пустая и без ссылки на учётку: удаление учётки путь не уносит."""
    conn = migration_db
    install_schema(conn, 7)
    conn.execute("INSERT INTO users(id, login, name, pw_hash, created) VALUES (1, 'u', 'U', 'h', 0)")
    db.migrate(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == db.VERSION
    conn.execute("INSERT INTO purge(media_id, user_id, rel_path, queued) VALUES ('m', 1, 'u1/2027/01/m.png', 0)")
    conn.execute("DELETE FROM users WHERE id = 1")
    assert conn.execute("SELECT media_id, user_id, tries FROM purge").fetchone()[:] == ("m", 1, 0)


@pytest.mark.integration
def test_migrate_indexes_files_and_streaming_answers_in_a_version_8_base(migration_db):
    """Шаг 9: файлы учётки и идущие ответы — по индексу, а не полным просмотром media («Хранилище»,
    стирание истории) и всей переписки (предел ответов на каждом ходу)."""
    conn = migration_db
    install_schema(conn, 8)
    db.migrate(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == db.VERSION

    def plan(sql):
        return " ".join(r[-1] for r in conn.execute("EXPLAIN QUERY PLAN " + sql))
    assert "media_user" in plan("SELECT size FROM media WHERE user_id = 1")
    assert "messages_streaming" in plan("SELECT COUNT(*) FROM messages m JOIN chats c ON c.id = m.chat_id"
                                        " WHERE c.user_id = 1 AND m.via = 'server' AND m.status = 'streaming'")


@pytest.mark.integration
def test_migrate_adds_the_passport_to_a_version_9_base(migration_db):
    """Шаг 10: паспорт подключения (checks.py) — у прежних подключений пуст: «не проверено»."""
    conn = migration_db
    install_schema(conn, 9)
    conn.execute("INSERT INTO users(id, login, name, pw_hash, created) VALUES (1, 'u', 'U', 'h', 0)")
    conn.execute("INSERT INTO connections(user_id, name, kind, base_url, token_enc, sections, created)"
                 " VALUES (1, 'c', 'openai', 'https://cloud.test/v1', x'00', '[]', 0)")
    db.migrate(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == db.VERSION
    assert conn.execute("SELECT passport FROM connections").fetchone()[0] is None


@pytest.mark.integration
def test_migrate_adds_transcript_edits_to_a_version_10_base(migration_db):
    """Шаг 11: правки расшифровки и ссылка вложения на расшифровку; прежние строки — без них."""
    conn = migration_db
    install_schema(conn, 10)
    conn.execute("INSERT INTO users(id, login, name, pw_hash, created) VALUES (1, 'u', 'U', 'h', 0)")
    conn.execute("INSERT INTO transcripts(id, user_id, model, name, source_media_id, state, detail, created)"
                 " VALUES ('t1', 1, 'whisperx', 'a.m4a', 'm', 'done', 'готово', 0)")
    conn.execute("INSERT INTO attachments(id, user_id, kind, name, media_id, created) VALUES ('a1', 1, 'document', 'a.txt', 'm2', 0)")
    db.migrate(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == db.VERSION
    assert conn.execute("SELECT edits FROM transcripts").fetchone()[0] is None
    assert conn.execute("SELECT source_transcript_id FROM attachments").fetchone()[0] is None


@pytest.mark.integration
def test_migrate_adds_presets_and_the_source_index_to_a_version_11_base(migration_db):
    """Шаг 12 (фото): пресеты учётки (каскад с ней) и индекс вариантов — картинки по исходнику."""
    conn = migration_db
    install_schema(conn, 11)
    conn.execute("INSERT INTO users(id, login, name, pw_hash, created) VALUES (1, 'u', 'U', 'h', 0)")
    db.migrate(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == db.VERSION
    conn.execute("INSERT INTO presets(id, user_id, section, name, params, created) VALUES ('p', 1, 'photo', 'n', '{}', 0)")

    def plan(sql):
        return " ".join(r[-1] for r in conn.execute("EXPLAIN QUERY PLAN " + sql))
    assert "presets_user" in plan("SELECT * FROM presets WHERE user_id = 1 AND section = 'photo'")
    assert "images_user_source" in plan("SELECT * FROM images WHERE user_id = 1 AND source_media_id = 'm'")
    conn.execute("DELETE FROM users WHERE id = 1")
    assert conn.execute("SELECT COUNT(*) FROM presets").fetchone()[0] == 0


@pytest.mark.integration
def test_migrate_adds_the_search_index_to_a_version_12_base(migration_db):
    """Шаг 13: индекс поиска заполняется из таблиц истории — промпты, названия и сообщения диалогов,
    отправленные документы, расшифровки по имени, озвучки; идущий ответ и неотправленный документ — нет.
    Текст расшифровки (`transcripts.text`) пуст: его заполнит фон по файлу итога."""
    conn = migration_db
    install_schema(conn, 12)
    conn.execute("INSERT INTO users(id, login, name, pw_hash, created) VALUES (1, 'u', 'U', 'h', 0)")
    conn.execute("INSERT INTO images(id, user_id, kind, model, prompt, size, seed, state, detail, created)"
                 " VALUES ('i1', 1, 'generation', 'snofs', 'Кошка на крыше', '64x48', 1, 'done', 'готово', 1)")
    conn.execute(FEED_ROWS["videos"].replace("'p'", "'Ёлка горит'"), ("v1", 1, 2))
    conn.execute(FEED_ROWS["transcripts"].replace("'a.m4a'", "'Звонок Ивану.m4a'"), ("t1", 1, 3))
    conn.execute(FEED_ROWS["speeches"].replace("'t'", "'Доброе утро'"), ("s1", 1, 4))
    conn.execute("INSERT INTO chats(id, user_id, title, model, created, updated) VALUES ('c1', 1, 'Про отпуск', 'm', 5, 5)")
    for mid, content, status in (("m1", "Где море теплее", "done"), ("m2", "Пишется ответ", "streaming")):
        conn.execute("INSERT INTO messages(id, chat_id, role, content, status, via, model, created)"
                     " VALUES (?, 'c1', 'user', ?, ?, 'server', 'm', 6)", (mid, content, status))
    for aid, message in (("a1", "m1"), ("a2", None)):
        conn.execute("INSERT INTO attachments(id, user_id, message_id, kind, name, media_id, text, created)"
                     " VALUES (?, 1, ?, 'document', ?, 'x', 'Договор аренды', 7)", (aid, message, f"{aid}.txt"))
    db.migrate(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == db.VERSION

    def found(word):
        return sorted(tuple(r) for r in conn.execute(
            "SELECT d.section, d.item, d.part FROM search JOIN search_docs d ON d.id = search.rowid"
            " WHERE search MATCH ?", (f'"{word}"*',)))
    assert found("кошк") == [("photo", "i1", "")]
    assert found("елка") == [("video", "v1", "")]
    assert found("иван") == [("transcribe", "t1", "")]
    assert found("утро") == [("speech", "s1", "")]
    assert found("отпуск") == [("chat", "c1", "title")]
    assert found("море") == [("chat", "c1", "m1")]
    assert found("пишется") == []
    assert found("договор") == [("chat", "c1", "a1")]
    assert conn.execute("SELECT text FROM transcripts").fetchone()[0] is None


@pytest.mark.integration
def test_migrate_adds_the_internet_columns_to_a_version_13_base(migration_db):
    """Шаг 14 (интернет в чате): у прежних диалогов «Интернет» выключен и подтверждения нет, у учёток
    нет ключа Exa, у сообщений — шагов инструментов; строки целы."""
    conn = migration_db
    install_schema(conn, 13)
    conn.execute("INSERT INTO users(id, login, name, pw_hash, created) VALUES (1, 'u', 'U', 'h', 0)")
    conn.execute("INSERT INTO chats(id, user_id, title, model, created, updated) VALUES ('c1', 1, 'Про отпуск', 'm', 5, 5)")
    conn.execute("INSERT INTO messages(id, chat_id, role, content, status, via, model, created)"
                 " VALUES ('m1', 'c1', 'assistant', 'Ответ', 'done', 'server', 'm', 6)")
    db.migrate(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == db.VERSION
    assert conn.execute("SELECT id, title, web, web_consent FROM chats").fetchone()[:] == ("c1", "Про отпуск", 0, None)
    assert conn.execute("SELECT login, exa_key FROM users").fetchone()[:] == ("u", None)
    assert conn.execute("SELECT content, tools FROM messages").fetchone()[:] == ("Ответ", None)


@pytest.mark.parametrize("stepped", [False, pytest.param(True, marks=pytest.mark.integration)], ids=["new", "stepped"])
def test_previous_code_still_works_on_a_version_14_base(migration_db, stepped, fresh_schema):
    """Откат install.sh на код схемы 13 (спека интернета, раздел 9): прежний код пишет строки без новых
    столбцов и читает `SELECT *` — у новой базы (SCHEMA) и у поднятой шагом 14."""
    conn = migration_db
    if stepped:
        install_schema(conn, 13)
        db.migrate(conn)
    else:
        conn.deserialize(fresh_schema)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == db.VERSION
    conn.execute("INSERT INTO users(id, login, name, pw_hash, created) VALUES (1, 'u', 'U', 'h', 0)")
    conn.execute("INSERT INTO chats(id, user_id, title, connection_id, model, created, updated)"
                 " VALUES ('c1', 1, NULL, NULL, 'm', 5, 5)")
    conn.execute("INSERT INTO messages(id, chat_id, role, content, status, via, model, created, alive_at)"
                 " VALUES ('m1', 'c1', 'assistant', '', 'streaming', 'server', 'm', 6, 6)")
    conn.execute("UPDATE messages SET content = 'Ответ', status = 'done' WHERE id = 'm1'")
    chat = dict(conn.execute("SELECT * FROM chats").fetchone())
    assert (chat["id"], chat["model"], chat["web"], chat["web_consent"]) == ("c1", "m", 0, None)
    message = dict(conn.execute("SELECT * FROM messages").fetchone())
    assert (message["content"], message["status"], message["tools"]) == ("Ответ", "done", None)
    assert dict(conn.execute("SELECT * FROM users").fetchone())["exa_key"] is None
    conn.execute("DELETE FROM chats WHERE id = 'c1'")                       # каскад прежний
    assert conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 0


@pytest.mark.integration
def test_migrate_adds_the_reasoning_columns_to_a_version_14_base(migration_db):
    """Шаг 15 добавляет поля рассуждения, шаг 96 включает режим по умолчанию у диалога без настройки."""
    conn = migration_db
    install_schema(conn, 14)
    conn.execute("INSERT INTO users(id, login, name, pw_hash, created) VALUES (1, 'u', 'U', 'h', 0)")
    conn.execute("INSERT INTO chats(id, user_id, title, model, web, created, updated)"
                 " VALUES ('c1', 1, 'Про отпуск', 'm', 1, 5, 5)")
    conn.execute("INSERT INTO messages(id, chat_id, role, content, status, via, model, created, tools)"
                 " VALUES ('m1', 'c1', 'assistant', 'Ответ', 'done', 'server', 'm', 6, '[]')")
    db.migrate(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == db.VERSION
    assert conn.execute("SELECT id, title, web, thinking FROM chats").fetchone()[:] == ("c1", "Про отпуск", 1, 1)
    assert conn.execute("SELECT content, tools, reasoning, reasoning_sec FROM messages").fetchone()[:] == (
        "Ответ", "[]", None, None)


@pytest.mark.parametrize("stepped", [False, pytest.param(True, marks=pytest.mark.integration)], ids=["new", "stepped"])
def test_previous_code_still_works_on_a_version_15_base(migration_db, stepped, fresh_schema):
    """Откат install.sh на код схемы 14: прежний код пишет строки без новых столбцов и читает `SELECT *` — у
    новой базы (SCHEMA) и у поднятой шагом 15."""
    conn = migration_db
    if stepped:
        install_schema(conn, 14)
        db.migrate(conn)
    else:
        conn.deserialize(fresh_schema)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == db.VERSION
    conn.execute("INSERT INTO users(id, login, name, pw_hash, created) VALUES (1, 'u', 'U', 'h', 0)")
    conn.execute("INSERT INTO chats(id, user_id, title, connection_id, model, created, updated)"
                 " VALUES ('c1', 1, NULL, NULL, 'm', 5, 5)")
    conn.execute("UPDATE chats SET web = 1 WHERE id = 'c1'")
    conn.execute("INSERT INTO messages(id, chat_id, role, content, status, via, model, created, alive_at)"
                 " VALUES ('m1', 'c1', 'assistant', '', 'streaming', 'server', 'm', 6, 6)")
    conn.execute("UPDATE messages SET content = 'Ответ', status = 'done', tools = '[]' WHERE id = 'm1'")
    chat = dict(conn.execute("SELECT * FROM chats").fetchone())
    assert (chat["id"], chat["web"], chat["thinking"]) == ("c1", 1, 0)
    message = dict(conn.execute("SELECT * FROM messages").fetchone())
    assert (message["content"], message["tools"], message["reasoning"], message["reasoning_sec"]) == (
        "Ответ", "[]", None, None)
    conn.execute("DELETE FROM chats WHERE id = 'c1'")                       # каскад прежний
    assert conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 0


@pytest.mark.integration
def test_step_16_links_every_srvllm_connection_to_ocr(migration_db):
    """Шаг 16 (распознавание): каждое подключение srvllm — в разделе «Распознавание» с hunyuan-ocr, умолчание —
    наименьшее из них у пользователя; openai — нет. Прежние связи целы."""
    conn = migration_db
    install_schema(conn, 15)
    ins = ("INSERT INTO connections(id, user_id, name, kind, base_url, token_enc, sections, created)"
           " VALUES (?, ?, 'c', ?, ?, x'00', '[]', ?)")
    for uid in (1, 2):
        conn.execute("INSERT INTO users(id, login, name, pw_hash, created) VALUES (?, ?, 'U', 'h', 0)", (uid, f"u{uid}"))
    for cid, uid, kind in ((3, 1, "srvllm"), (4, 1, "openai"), (5, 1, "srvllm"), (6, 2, "openai"), (9, 2, "srvllm")):
        conn.execute(ins, (cid, uid, kind, "https://cloud.test/v1" if kind == "openai" else "http://10.77.1.15:4000",
                           cid * 10))
    conn.execute("INSERT INTO section_links(user_id, section, connection_id, models, created)"
                 " VALUES (1, 'photo', 3, '[\"flux\"]', 1)")
    db.migrate(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == db.VERSION
    links = [(r[0], r[1], json.loads(r[2]), r[3]) for r in conn.execute(
        "SELECT user_id, connection_id, models, created FROM section_links WHERE section = 'ocr' ORDER BY connection_id")]
    assert links == [(1, 3, ["hunyuan-ocr"], 30), (1, 5, ["hunyuan-ocr"], 50), (2, 9, ["hunyuan-ocr"], 90)]
    defaults = [tuple(r) for r in conn.execute(
        "SELECT user_id, connection_id, model FROM section_defaults WHERE section = 'ocr' ORDER BY user_id")]
    assert defaults == [(1, 3, "hunyuan-ocr"), (2, 9, "hunyuan-ocr")]
    assert [tuple(r) for r in conn.execute("SELECT section, models FROM section_links WHERE section != 'ocr'")] == [
        ("photo", '["flux"]')]


@pytest.mark.integration
def test_step_17_adds_the_pin_to_users(migration_db):
    conn = migration_db
    install_schema(conn, 16)
    conn.execute("INSERT INTO users(id, login, name, pw_hash, created, screen_lock) VALUES (1, 'u', 'U', 'h', 0, 1)")
    db.migrate(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == db.VERSION
    assert tuple(conn.execute("SELECT login, screen_lock, pin_hash, pin_fails FROM users").fetchone()) == ("u", 1, None, 0)


@pytest.mark.integration
def test_step_18_adds_translations_with_search_and_keeps_rows(migration_db):
    """Шаг 18 (перевод): записи и куски, поиск триггерами — по исходнику и переводу (с «ё» = «е»); запись и
    куски уходят с учёткой, строка поиска — с ними."""
    conn = migration_db
    install_schema(conn, 17)
    conn.execute("INSERT INTO users(id, login, name, pw_hash, created) VALUES (1, 'u', 'U', 'h', 0)")
    db.migrate(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == db.VERSION
    conn.execute("INSERT INTO translations(id, user_id, kind, model, source_lang, target_lang, name, source,"
                 " state, detail, created) VALUES ('t1', 1, 'text', 'm', 'auto', 'ru', 'Hello', 'Hello world',"
                 " 'queued', 'в очереди', 1)")
    conn.execute("UPDATE translations SET text = 'Привет, ёжик' WHERE id = 't1'")
    found = lambda w: [tuple(r) for r in conn.execute("SELECT d.section, d.item FROM search JOIN search_docs d"   # noqa: E731
                                                      " ON d.id = search.rowid WHERE search MATCH ?", (f'"{w}"*',))]
    assert found("world") == found("ежик") == found("hello") == [("translate", "t1")]
    conn.execute("UPDATE translations SET source = 'Goodbye' WHERE id = 't1'")
    assert found("world") == [] and found("goodbye") == [("translate", "t1")]
    conn.execute("INSERT INTO translation_parts(translation_id, n, source, state) VALUES ('t1', 1, 'Hello', 'waiting')")
    assert conn.execute("SELECT sep, box, text FROM translation_parts").fetchone()[:] == ("", None, None)

    def plan(sql):
        return " ".join(r[-1] for r in conn.execute("EXPLAIN QUERY PLAN " + sql))
    assert "translations_user_created" in plan("SELECT * FROM translations WHERE user_id = 1 ORDER BY created DESC")
    assert "translations_state" in plan("SELECT * FROM translations WHERE state = 'working'")
    import sqlite3
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO translations(id, user_id, kind, model, source_lang, target_lang, name,"
                     " state, detail, created) VALUES ('t2', 1, 'mail', 'm', 'auto', 'ru', 'n', 'queued', '', 1)")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO translation_parts(translation_id, n, source, state) VALUES ('t1', 2, 'x', 'ready')")
    conn.execute("DELETE FROM users WHERE id = 1")                       # запись и куски — каскадом
    assert conn.execute("SELECT COUNT(*) FROM translation_parts").fetchone()[0] == 0
    assert found("goodbye") == [] and conn.execute("SELECT COUNT(*) FROM search_docs").fetchone()[0] == 0


def test_step_105_preserves_existing_agent_chat_and_accepts_new_engines(migration_db):
    conn = migration_db
    install_schema(conn, 104)
    conn.execute("INSERT INTO users(id, login, name, pw_hash, created) VALUES (1, 'u', 'U', 'h', 0)")
    conn.execute("INSERT INTO agents(id, user_id, name, key_hash, created) VALUES (5, 1, 'PC', 'h5', 1)")
    conn.execute("INSERT INTO code_chats VALUES (7, 1, 5, 'project', 'old', 'open', 2, 3, 'deepseek', 'studio', 1)")
    db.migrate(conn)
    assert conn.execute("SELECT * FROM code_chats WHERE id = 7").fetchone()[:] == (
        7, 1, 5, "project", "old", "open", 2, 3, "deepseek", "studio", 1)
    for engine in ("antigravity", "pi"):
        conn.execute("INSERT INTO code_chats(user_id, agent_id, project, session_id, state, created, updated, engine)"
                     " VALUES (1, 5, 'project', ?, 'open', 2, 3, ?)", (engine, engine))
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


@pytest.mark.integration
def test_step_19_adds_code_tables_and_cascades(migration_db):
    """Шаг 19 (Claude Code): компьютеры, история подключений, чаты, подписки push. Подписка уходит с сессией,
    чаты — с компьютером (история подключений остаётся), всё — с учёткой."""
    conn = migration_db
    install_schema(conn, 18)
    conn.execute("INSERT INTO users(id, login, name, pw_hash, created) VALUES (1, 'u', 'U', 'h', 0)")
    conn.execute("INSERT INTO sessions(digest, user_id, csrf, expires, renewed) VALUES ('d1', 1, 'c', 9, 0)")
    db.migrate(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == db.VERSION
    conn.execute("INSERT INTO agents(id, user_id, name, key_hash, created) VALUES (5, 1, 'ПК', 'h5', 1)")
    assert conn.execute("SELECT has_pin, projects_root, cc_version, last_seen FROM agents").fetchone()[:] == (
        0, None, None, None)
    conn.execute("INSERT INTO agent_events(user_id, agent_id, agent_name, created, kind) VALUES (1, 5, 'ПК', 1, 'enroll')")
    conn.execute("INSERT INTO code_chats(user_id, agent_id, project, session_id, state, created, updated)"
                 " VALUES (1, 5, 'p', 's1', 'open', 1, 1)")
    conn.execute("INSERT INTO push_subs(endpoint, user_id, digest, p256dh, auth, created) VALUES ('e1', 1, 'd1', 'k', 'a', 1)")
    import sqlite3
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO agents(user_id, name, key_hash, created) VALUES (1, 'ПК2', 'h5', 1)")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO agent_events(user_id, agent_id, agent_name, created, kind) VALUES (1, 5, 'ПК', 1, 'x')")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO code_chats(user_id, agent_id, project, session_id, state, created, updated)"
                     " VALUES (1, 5, 'p', 's1', 'open', 1, 1)")

    def count(table):
        return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    conn.execute("DELETE FROM sessions WHERE digest = 'd1'")               # подписка — с сессией
    assert count("push_subs") == 0 and count("agents") == 1
    conn.execute("DELETE FROM agents WHERE id = 5")                        # чаты — с компьютером, история — нет
    assert count("code_chats") == 0 and count("agent_events") == 1
    conn.execute("INSERT INTO sessions(digest, user_id, csrf, expires, renewed) VALUES ('d2', 1, 'c', 9, 0)")
    # новый компьютер — id больше любого бывшего (AUTOINCREMENT): без него — наибольший живой + 1, здесь 1
    assert conn.execute("INSERT INTO agents(user_id, name, key_hash, created) VALUES (1, 'ПК', 'h6', 1)"
                        " RETURNING id").fetchone()[0] == 6
    conn.execute("INSERT INTO code_chats(user_id, agent_id, project, session_id, state, created, updated)"
                 " VALUES (1, 6, 'p', 's2', 'closed', 1, 1)")
    conn.execute("INSERT INTO push_subs(endpoint, user_id, digest, p256dh, auth, created) VALUES ('e2', 1, 'd2', 'k', 'a', 1)")
    conn.execute("DELETE FROM users WHERE id = 1")                         # всё — с учёткой
    assert [count(t) for t in ("agents", "agent_events", "code_chats", "push_subs")] == [0, 0, 0, 0]


@pytest.mark.integration
def test_step_20_adds_the_code_workspace_and_cascades(migration_db):
    """Шаг 20 (рабочее место Claude Code): вкладки уходят с компьютером, место и панель с ним пустеют; всё — с
    учёткой; вид — только из перечня, у проекта компьютера — одна строка."""
    import sqlite3
    conn = migration_db
    install_schema(conn, 19)
    conn.execute("INSERT INTO users(id, login, name, pw_hash, created) VALUES (1, 'u', 'U', 'h', 0)")
    conn.execute("INSERT INTO agents(id, user_id, name, key_hash, created) VALUES (5, 1, 'ПК', 'h5', 1)")
    db.migrate(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == db.VERSION
    conn.execute("INSERT INTO code_tabs(user_id, agent_id, project, touched) VALUES (1, 5, 'p', 1)")
    assert conn.execute("SELECT tabs, active FROM code_tabs").fetchone()[:] == ("[]", None)
    conn.execute("INSERT INTO code_place(user_id, panel_id, agent_id, project) VALUES (1, 5, 5, 'p')")
    assert conn.execute("SELECT view FROM code_place").fetchone()[0] == "chat"
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO code_tabs(user_id, agent_id, project, touched) VALUES (1, 5, 'p', 2)")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE code_place SET view = 'x'")

    def count(table):
        return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    conn.execute("DELETE FROM agents WHERE id = 5")
    assert count("code_tabs") == 0
    assert conn.execute("SELECT panel_id, agent_id, project FROM code_place").fetchone()[:] == (None, None, "p")
    conn.execute("DELETE FROM users WHERE id = 1")
    assert count("code_place") == 0


@pytest.mark.integration
def test_step_39_widens_agent_event_kinds_and_keeps_rows(migration_db):
    """Шаг 39: выдача и отзыв доступа к проекту — в истории подключений; прежние строки, id и каскад — на месте."""
    import sqlite3
    conn = migration_db
    install_schema(conn, 38)
    conn.execute("INSERT INTO users(id, login, name, pw_hash, created) VALUES (1, 'u', 'U', 'h', 0)")
    conn.execute("INSERT INTO agent_events(id, user_id, agent_id, agent_name, created, kind, ip)"
                 " VALUES (7, 1, 5, 'ПК', 1, 'enroll', '10.77.1.9')")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO agent_events(user_id, agent_id, agent_name, created, kind) VALUES (1, 5, 'ПК', 2, 'member_add')")
    db.migrate(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == db.VERSION
    assert tuple(conn.execute("SELECT id, kind, ip FROM agent_events").fetchone()) == (7, "enroll", "10.77.1.9")
    conn.execute("INSERT INTO agent_events(user_id, agent_id, agent_name, created, kind) VALUES (1, 5, 'ПК', 2, 'member_add')")
    conn.execute("INSERT INTO agent_events(user_id, agent_id, agent_name, created, kind) VALUES (1, 5, 'ПК', 3, 'pin_ok')")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO agent_events(user_id, agent_id, agent_name, created, kind) VALUES (1, 5, 'ПК', 4, 'x')")
    assert conn.execute("SELECT name FROM sqlite_master WHERE name = 'agent_events_user'").fetchone() is not None
    conn.execute("DELETE FROM users WHERE id = 1")
    assert conn.execute("SELECT COUNT(*) FROM agent_events").fetchone()[0] == 0


def test_code_without_the_translate_section_ignores_its_rows(studio, monkeypatch):
    """Откат на код схемы 17 — так, как его видит прежний код: раздела translate он не знает. Подключение
    со связью translate правится без `sections` (не 422), а поиск со строкой перевода — 200 без неё (не 500)."""
    import connections
    import search
    import sections
    from conftest import add_gateway
    cid = add_gateway(studio)
    uid = state.DB.execute("SELECT user_id FROM connections WHERE id = ?", (cid,)).fetchone()[0]
    assert "translate" in connections.get(uid, cid).sections
    state.DB.execute("INSERT INTO translations(id, user_id, kind, model, source_lang, target_lang, name, source,"
                     " state, detail, created) VALUES ('t1', ?, 'text', 'm', 'auto', 'ru', 'Hello', 'Hello world',"
                     " 'done', 'готово', 1)", (uid,))
    old = tuple(s for s in sections.SECTIONS if s != "translate")
    titles = {k: v for k, v in search.TITLES.items() if k != "translate"}
    monkeypatch.setattr(sections, "SECTIONS", old)
    monkeypatch.setattr(search, "TITLES", titles)
    monkeypatch.setattr(search, "KNOWN", "+d.section IN ({})".format(", ".join(f"'{s}'" for s in titles)))
    assert "translate" not in connections.get(uid, cid).sections
    r = studio.c.patch(f"/api/connections/{cid}", json={"name": "x"})
    assert r.status_code == 200 and "translate" not in r.json()["sections"]
    r = studio.c.post("/api/search", json={"q": "world"})
    assert r.status_code == 200 and r.json()["items"] == []


@pytest.mark.parametrize("stepped", [False, pytest.param(True, marks=pytest.mark.integration)], ids=["new", "stepped"])
def test_scans_and_their_pages_follow_the_user_and_the_constraints(migration_db, stepped, fresh_schema):
    """Документы распознавания (шаг 16): индексы ленты, вложения и состояния; страницы уходят с документом,
    документ — с учёткой; происхождение и состояние страницы — только из перечня."""
    import sqlite3
    conn = migration_db
    if stepped:
        install_schema(conn, 15)
        db.migrate(conn)
    else:
        conn.deserialize(fresh_schema)
    conn.execute("INSERT INTO users(id, login, name, pw_hash, created) VALUES (1, 'u', 'U', 'h', 0)")
    conn.execute("INSERT INTO scans(id, user_id, model, name, origin, attachment_id, pages, state, detail, created)"
                 " VALUES ('s1', 1, 'hunyuan-ocr', 'Скан.pdf', 'chat', 'a1', 2, 'queued', 'в очереди', 1)")
    for n, page_state in ((1, "layer"), (2, "waiting")):
        conn.execute("INSERT INTO scan_pages(scan_id, user_id, n, state) VALUES ('s1', 1, ?, ?)", (n, page_state))
    assert conn.execute("SELECT done_pages, text, finished FROM scans").fetchone()[:] == (0, None, None)

    def plan(sql):
        return " ".join(r[-1] for r in conn.execute("EXPLAIN QUERY PLAN " + sql))
    assert "scans_user_created" in plan("SELECT * FROM scans WHERE user_id = 1 ORDER BY created DESC")
    assert "scans_attachment" in plan("SELECT * FROM scans WHERE attachment_id = 'a1'")
    assert "scans_state" in plan("SELECT * FROM scans WHERE state = 'working'")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO scans(id, user_id, model, name, origin, pages, state, detail, created)"
                     " VALUES ('s2', 1, 'm', 'n', 'mail', 1, 'queued', '', 1)")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO scan_pages(scan_id, user_id, n, state) VALUES ('s1', 1, 3, 'ready')")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO scan_pages(scan_id, user_id, n, state) VALUES ('s1', 1, 1, 'done')")
    conn.execute("DELETE FROM scans WHERE id = 's1'")
    assert conn.execute("SELECT COUNT(*) FROM scan_pages").fetchone()[0] == 0
    conn.execute("INSERT INTO scans(id, user_id, model, name, origin, pages, state, detail, created)"
                 " VALUES ('s3', 1, 'hunyuan-ocr', 'n', 'section', 1, 'done', 'готово', 2)")
    conn.execute("INSERT INTO scan_pages(scan_id, user_id, n, state) VALUES ('s3', 1, 1, 'done')")
    conn.execute("DELETE FROM users WHERE id = 1")
    assert conn.execute("SELECT (SELECT COUNT(*) FROM scans) + (SELECT COUNT(*) FROM scan_pages)").fetchone()[0] == 0


#: строка истории каждой ленты: id, user_id, created
FEED_ROWS = {
    "images": "INSERT INTO images(id, user_id, kind, model, prompt, size, seed, state, detail, created)"
              " VALUES (?, ?, 'generation', 'flux', 'p', '1024x1024', 1, 'done', 'готово', ?)",
    "videos": "INSERT INTO videos(id, user_id, connection_id, source_media_id, prompt, seconds, quality, smooth,"
              " state, detail, created) VALUES (?, ?, 1, 'm', 'p', 1, 'fast', 0, 'completed', 'готово', ?)",
    "transcripts": "INSERT INTO transcripts(id, user_id, model, name, source_media_id, state, detail, created)"
                   " VALUES (?, ?, 'whisperx', 'a.m4a', 'm', 'done', 'готово', ?)",
    "speeches": "INSERT INTO speeches(id, user_id, model, voice, text, state, detail, created)"
                " VALUES (?, ?, 'qwen3-tts', 'v', 't', 'done', 'готово', ?)",
}


@pytest.mark.parametrize("table", FEED_ROWS)
def test_feed_page_keeps_rows_of_the_same_time_at_its_edge(studio, table):
    """Курсор ленты — created и id последней записи: строки с тем же временем на границе страницы не
    теряются. Один created (вкладка до выкладки) по-прежнему отвечает — строки того же времени пропускает."""
    from conftest import T0, make_user, signin
    uid = make_user(studio, "owner")
    signin(studio, "owner")
    a, b, c, old = "a" * 32, "b" * 32, "c" * 32, "0" * 32
    for row_id, created in ((a, T0), (b, T0), (c, T0), (old, T0 - 1)):
        state.DB.execute(FEED_ROWS[table], (row_id, uid, created))
    url = f"/api/{table}?limit=2"
    page = studio.c.get(url).json()["items"]
    assert [x["id"] for x in page] == [c, b]
    last = page[-1]
    rest = studio.c.get(f"{url}&before={last['created']}&before_id={last['id']}").json()["items"]
    assert [x["id"] for x in rest] == [a, old]
    assert [x["id"] for x in studio.c.get(f"{url}&before={last['created']}").json()["items"]] == [old]


@pytest.mark.parametrize("table", ["images", "videos"])
def test_feed_page_after_a_record_gives_its_newer_neighbours(studio, table):
    """Просмотр записи вне загруженной ленты (поиск, цепочка) листает от неё: after=<created>&after_id=<id> —
    ближайшие более новые, в порядке ленты, без чтения всей ленты до неё (03:F12)."""
    from conftest import T0, make_user, signin
    uid = make_user(studio, "owner")
    other = make_user(studio, "bob")
    signin(studio, "owner")
    a, b, c, d, new = "a" * 32, "b" * 32, "c" * 32, "d" * 32, "e" * 32
    for row_id, created in ((a, T0 - 2), (b, T0), (c, T0), (d, T0), (new, T0 + 1)):
        state.DB.execute(FEED_ROWS[table], (row_id, uid, created))
    state.DB.execute(FEED_ROWS[table], ("f" * 32, other, T0 + 1))
    url = f"/api/{table}?limit=2&after={T0}&after_id={b}"
    assert [x["id"] for x in studio.c.get(url).json()["items"]] == [d, c]
    url = f"/api/{table}?limit=5&after={T0}&after_id={b}"
    assert [x["id"] for x in studio.c.get(url).json()["items"]] == [new, d, c]
    assert studio.c.get(f"/api/{table}?after={T0}").status_code == 422          # курсор — только парой


def test_step_99_links_only_unambiguous_older_generations(migration_db):
    conn = migration_db
    install_schema(conn, 98)
    conn.execute("INSERT INTO users(id, login, name, pw_hash, created) VALUES (1, 'user', 'User', 'hash', 0)")
    conn.executemany("INSERT INTO chats(id, user_id, created, updated) VALUES (?, 1, ?, 20)",
                     [("first", 1), ("second", 2), ("fork", 15)])
    conn.executemany("INSERT INTO messages(id, chat_id, role, content, status, via, created)"
                     " VALUES (?, ?, 'assistant', ?, 'done', 'server', 10)",
                     [("a", "first", "one"), ("b", "fork", "one"),
                      ("c", "first", "two"), ("d", "second", "two"), ("e", "fork", "two")])
    db.migrate(conn)
    assert dict(conn.execute("SELECT id, generation_origin FROM messages")) == {
        "a": None, "b": "a", "c": None, "d": None, "e": None}


def test_step_100_preserves_existing_mcp_access_and_removes_review_with_server(migration_db):
    conn = migration_db
    install_schema(conn, 99)
    sid = conn.execute("INSERT INTO mcp_servers(name, url, secret_enc)"
                       " VALUES ('Shared', 'https://mcp.test', x'00')").lastrowid
    db.migrate(conn)
    assert conn.execute("SELECT default_new_tool_policy FROM mcp_servers WHERE id = ?", (sid,)).fetchone()[0] == "inherit"
    conn.execute("INSERT INTO mcp_catalog_reviews(server_id) VALUES (?)", (sid,))
    conn.execute("DELETE FROM mcp_servers WHERE id = ?", (sid,))
    assert conn.execute("SELECT count(*) FROM mcp_catalog_reviews").fetchone()[0] == 0


def test_styles_are_limited_to_self_and_native_select_hash():
    import main
    directives = {part.strip().split()[0]: part.strip().split()[1:] for part in main.CSP.split(";") if part.strip()}
    assert directives["style-src"] == ["'self'"]
    assert "'unsafe-inline'" not in main.CSP
