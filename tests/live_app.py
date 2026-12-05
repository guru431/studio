"""Живая студия для браузерных тестов: uvicorn в потоке на свободном порту `localhost`.

Не тестовый файл, а помощник `test_ui_browser.py` и браузерных тестов разделов. Окружение — как у
фикстуры `env` (база и медиа во временном каталоге), шлюз — `FakeGateway` через
httpx.MockTransport, облачный сервис — `FakeCloud` (настоящий HTTP: его зовёт сам браузер).
Администратор `owner`/`password-123` заводится через manage.create_admin, затем ставится тестовый шлюз.
Наблюдатель роликов включён и опрашивает шлюз раз в 0.2 с. Часы настоящие.

Cookie сессии — `__Host-` и Secure: Chromium принимает такие и с `http://localhost` (безопасный
контекст).
"""
from __future__ import annotations

import json
import os
import socket
import ssl
import threading
import time
from contextlib import closing
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import httpx
import uvicorn
from starlette.requests import Request

from fakes import GATEWAY_URL, FakeCloud, FakeGateway, allow_fake_gateway, configure_fake_gateway

PASSWORD = "password-123"
POLL_SEC = 0.2
_server_thread: threading.Thread | None = None


@dataclass
class LiveApp:
    url: str
    gw: FakeGateway | None
    cloud: FakeCloud | None
    db_path: Path
    mcp_id: int | None = None
    _stop: list = field(default_factory=list, repr=False)

    def add_user(self, login: str, password: str = PASSWORD, *, is_admin: bool = False, theme: str = "auto",
                 views: dict | None = None) -> int:
        """Пользователь без подключений; своим соединением с базой (WAL), а не соединением службы.
        `views` — вид лент учётки (`users.views`, как PATCH /api/me), например `{"photo": "tiles"}`."""
        import db
        import security
        conn = db.connect(self.db_path)
        try:
            return conn.execute("INSERT INTO users(login, name, pw_hash, is_admin, theme, created, email, views)"
                                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                                (login, login, security.hash_password(password), int(is_admin), theme,
                                 time.time(), login + '@example.com', json.dumps(views or {}))).lastrowid
        finally:
            conn.close()

    def set_theme(self, login: str, theme: str) -> None:
        import db
        conn = db.connect(self.db_path)
        try:
            conn.execute("UPDATE users SET theme = ? WHERE login = ?", (theme, login))
        finally:
            conn.close()

    def stop(self) -> None:
        while self._stop:
            self._stop[-1]()
            self._stop.pop()


def localhost_tls(root: Path):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    certificate = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
                   .serial_number(1).not_valid_before(datetime(2020, 1, 1, tzinfo=timezone.utc))
                   .not_valid_after(datetime(2040, 1, 1, tzinfo=timezone.utc))
                   .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False)
                   .sign(key, hashes.SHA256()))
    certfile, keyfile = root / "localhost.crt", root / "localhost.key"
    certfile.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    keyfile.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                         serialization.NoEncryption()))
    return certfile, keyfile


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_live_app(tmp_path: Path, *, tls: tuple[Path, Path] | None = None,
                   chat_connection=None, chat_model=None, password=PASSWORD, http_hooks=None,
                   mcp_server=None, reference_mcp=False, mcp_shared=False, ca_file=None) -> LiveApp:
    from cryptography.fernet import Fernet

    import auth
    import config
    import connections
    import db
    import main
    import manage
    import mcp_client
    import mcp_sources
    import sections
    import speech
    import state
    import videos

    global _server_thread
    if _server_thread is not None and _server_thread.is_alive():
        raise RuntimeError("предыдущий тестовый сервер ещё использует общую базу")

    port = _free_port()
    url = f"{'https' if tls else 'http'}://localhost:{port}"
    db_path, media_dir = tmp_path / "studio.db", tmp_path / "media"
    media_dir.mkdir(exist_ok=True)
    env = {"STUDIO_DATA_KEY": Fernet.generate_key().decode(), "STUDIO_DB": str(db_path),
           "STUDIO_MEDIA_DIR": str(media_dir), "STUDIO_ORIGIN": url}
    saved_env = {k: os.environ.get(k) for k in env}
    saved = (state.make_http, state.WATCHER, videos.POLL_SEC)
    fake = chat_connection is None and (mcp_server is None or reference_mcp)
    gw, cloud = (FakeGateway(), FakeCloud()) if fake else (None, None)
    live = LiveApp(url=url, gw=gw, cloud=cloud, db_path=db_path)

    def restore():
        state.make_http, state.WATCHER, videos.POLL_SEC = saved
        for k, v in saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        auth.FAILS.clear()

    live._stop.append(restore)
    if cloud is not None:
        live._stop.append(cloud.stop)
    os.environ.update(env)
    if fake:
        state.make_http = lambda: httpx.AsyncClient(transport=httpx.MockTransport(gw.handler), event_hooks=http_hooks)
    elif http_hooks:
        def observed_http():
            client = state._http(ssl.create_default_context(cafile=ca_file)) if ca_file else saved[0]()
            for event, hooks in http_hooks.items():
                client.event_hooks[event].extend(hooks)
            return client
        state.make_http = observed_http
    state.WATCHER = True
    videos.POLL_SEC = POLL_SEC
    auth.FAILS.clear()
    speech.LIMITS.clear()            # пределы речи другой живой студии (ключ — id подключения её базы)
    try:
        assert manage.create_admin({"STUDIO_ADMIN_LOGIN": "owner", "STUDIO_ADMIN_PASSWORD": password,
                                    "STUDIO_ADMIN_EMAIL": "owner@example.com"}) == 0
        with closing(db.connect(db_path)) as conn:
            uid = conn.execute("SELECT id FROM users WHERE login = ?", ("owner",)).fetchone()["id"]
            original = state.CFG, state.DB
            state.CFG, state.DB = config.load(), conn
            try:
                if fake and mcp_server is None:
                    allow_fake_gateway(conn)
                    body = connections.ConnIn(name="srvllm", kind="srvllm", base_url=GATEWAY_URL,
                                              token=FakeGateway.TOKEN, sections=list(sections.SECTIONS))
                    configure_fake_gateway(connections.create(uid, body)["id"], uid, body.sections)
                else:
                    address = httpx.URL(mcp_server.url if mcp_server else chat_connection.base_url)
                    host = f"[{address.host}]" if ":" in address.host else address.host
                    authority = f"{host}:{address.port or (443 if address.scheme == 'https' else 80)}"
                    conn.execute("UPDATE settings SET value=? WHERE key='allowlist'", (json.dumps([authority]),))
                    if mcp_server:
                        live.mcp_id = mcp_client.create_for(None if mcp_shared else uid, mcp_server)["id"]
                        mcp_sources.forget(live.mcp_id)
                    else:
                        cid = connections.create(uid, chat_connection)["id"]
                        sections.set_models(uid, "chat", cid, [chat_model])
            finally:
                state.CFG, state.DB = original
    except BaseException:
        live.stop()
        raise

    async def gateway_fixture(connection_id: int, request: Request):
        uid = request.state.user.id
        conn = connections.get(uid, connection_id, own=True)
        assert conn.kind == "srvllm" and conn.base_url == GATEWAY_URL
        configure_fake_gateway(conn.id, uid, conn.sections)

    if fake and mcp_server is None:
        main.app.add_api_route("/api/test/gateway/{connection_id}", gateway_fixture, methods=["POST"], status_code=204)
        route = main.app.routes[-1]
        live._stop.append(lambda: main.app.routes.remove(route))

    ssl_options = {"ssl_certfile": str(tls[0]), "ssl_keyfile": str(tls[1])} if tls else {}
    server = uvicorn.Server(uvicorn.Config(main.app, host="127.0.0.1", port=port, log_level="warning",
                                           loop="tools.pytest_support:new_event_loop",
                                           timeout_graceful_shutdown=3,
                                           access_log=False, lifespan="on", **ssl_options))
    thread = threading.Thread(target=server.run, daemon=True)
    _server_thread = thread
    thread.start()

    def shutdown():
        server.should_exit = True
        thread.join(10)
        if thread.is_alive():
            raise RuntimeError("тестовый сервер не остановился за 10 с")

    live._stop.append(shutdown)
    deadline = time.monotonic() + 15
    while not server.started:
        if not thread.is_alive() or time.monotonic() > deadline:
            live.stop()
            raise RuntimeError("студия не поднялась")
        time.sleep(0.02)
    return live
