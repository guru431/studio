"""Студия на https://studio.example.com (спека docs/superpowers/specs/2026-10-19-studio-pwa-design.md).

Служба слушает только unix-сокет за Apache. Анонимны `/health`, `/login` (страница и вход),
`/logout`, `/robots.txt` (роботам — ничего), PIN-вход `/share` и оболочка PWA: `/static/*`, `/manifest.webmanifest`,
`/manifest.en.webmanifest`, `/sw.js`, `/offline.html`, значки из корня (`/apple-touch-icon.png`, `/apple-touch-icon-precomposed.png`,
`/favicon.ico`); `/` без живой сессии уводит на вход, всё `/api/*` стережёт `auth.guard`.
Почтовые `/account/*` имеют собственные проверки Origin, тела, токенов и пауз (`email_accounts`).
OIDC для Cleaner (`cleaner_oidc`) проверяет регистрацию клиента, сессию Studio и код с PKCE.
Публичные `/share/unlock`, `/share/check`, `/share/file` проверяют отдельные PIN/read-токены;
доступа к API учётки они не дают, секреты несут только телом запроса, ответы не кэшируются.
Страницы отвечают и на HEAD: им проверяют адрес и строят превью ссылок.

У HTML-ответов — CSP с хешем единственной доверенной importmap (`CSP`); у всех — nosniff и Referrer-Policy.
Версия `STATIC_VERSION` фиксирует шаблоны и снимок `/static/v/<hash>/` на время процесса.
Importmap сохраняет один экземпляр API-модуля; неизменяемая статика хранится в браузере год.
Обычные ссылки `/static/*` без версии по-прежнему проверяются через сеть.
"""
import asyncio
import logging
import mimetypes
import os
from contextlib import AsyncExitStack, asynccontextmanager
from functools import partial

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

import access
import account
import admin
import agents
import audio
import auth
import bridge
import chat
import chat_info
import chat_list
import chat_pending
import chat_project_files
import chat_projects
import chat_fork
import chat_continue
import chat_preview
import chat_sources
import mcp_client
import mcp_contracts
import mcp_files
import mcp_sections
import protected_policy
import memory
import mirror_groups
import my_files
import chat_exports
import chat_shares
import cleaner_client as cleaner
import cleaner_manual
import cleaner_oidc
import cleaner_route
import checks
import claude_code
import code_usage
import code_activity
import project_mirrors
import config
import connections
import db
import desktop
import dictation
import email_accounts
import help as help_page
import images
import jobs
import knowledge
import knowledge_records
import work_notes
import work_news
import project_links
import file_tools
import aitools_api
import reference_tools
import ldap_auth
import lifecycle
import media
import media_workbench
import ocr
import pdf_tools
import ntfy
import owui
import owui_link
import owui_share
import presets
import account_profile as profile
import profiles
import project_access
import release
import push
import roles
import screenlock
import security
import search
import sections
import skills
import speeches
import state
from http_json import JSONResponse
from studio_native import core
import takeout
import totp
import transcripts
import translate
import trash
import videos
import voices
import workspace
import yandex_disk

log = logging.getLogger("studio")

CSP = (f"default-src 'self'; script-src 'self' 'sha256-{auth.MODULE_IMPORTS_HASH}'; style-src 'self'; "
       # WebKit adds text-overflow:inherit to the internal element of every native select.
       "style-src-attr 'unsafe-hashes' 'sha256-3oFxofzq3N//6J8H86e9ul4WT2OkJrtonB66gn/TLJw='; img-src 'self' blob: data:; "
       "media-src 'self' blob:; connect-src 'self' https: http://localhost:* http://127.0.0.1:*; "
       "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
VERSIONED = "public, max-age=31536000, immutable"
STATIC_VERSION = auth.STATIC_VERSION
# реестр Windows отдаёт .js как text/plain, и браузер модуль не исполнит
mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("application/manifest+json", ".webmanifest")
SW_BODY = f'const VERSION = "{STATIC_VERSION}";\n' + core.snapshot_text(auth.SNAPSHOT.assets, "sw.js")
ROBOTS = "User-agent: *\nDisallow: /\n"
PAGE = ["GET", "HEAD"]


def prepare_database() -> None:
    """Apply schema changes and database-only startup repairs."""
    db.migrate(state.DB)
    access.forward()                             # ключи и включённость общего после отката на шаг 55 — обратно
    cleaner_route.forward()                      # ключи подключений через Cleaner после отката на шаг 65 — обратно
    trash.forward()                              # защищённые MCP после отката на шаг 57 — обратно
    protected_policy.protect_dialogs()           # старые вызовы MCP с неизвестным происхождением
    mirror_groups.adopt()                        # строки `project_mirrors` (прежний код, откат) — в группы
    chat_shares.seal()                          # снимки ссылок открытым текстом (до шага 37, откат) — шифром
    chat_shares.disown()                         # ссылки участников на чужие компьютеры (прежний код, откат) — прочь
    sections.adopt("translate", "chat")          # раз на базу: модели чата через сервер — в переводчик
    sections.drop_cleaner_strays()               # связи Cleaner вне чата и перевода (до запрета, откат) — прочь
    roles.seed_defaults()                        # раз на базу: встроенные роли — в умолчания администратора
    skills.seed_defaults()                       # раз на базу: встроенные навыки — в умолчания администратора
    search.compose_once(state.DB)                # раз на базу: прежние тела индекса — в NFC


@asynccontextmanager
async def lifespan(_app):
    if not logging.getLogger().handlers:
        logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    log.setLevel(logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    state.CFG = config.load()
    state.DB = db.connect(state.CFG.db_path)
    async with AsyncExitStack() as cleanup:
        cleanup.callback(state.DB.close)
        prepare_database()
        if os.environ.get("STUDIO_REHEARSAL_CHILD") == "1":
            yield
            return
        chat_exports.clean_tmp()
        audio.clean_tmp()
        images.recover()
        chat.recover()
        transcripts.recover()
        ocr.recover()
        translate.recover()
        speeches.recover()
        videos.recover()
        state.HTTP = state.make_http()
        cleanup.push_async_callback(state.HTTP.aclose)
        state.CLEANER_HTTP = state.make_cleaner_http()
        if state.CLEANER_HTTP is not state.HTTP:
            cleanup.push_async_callback(state.CLEANER_HTTP.aclose)
        cleanup.callback(cleaner.TICKETS.clear)
        cleanup.callback(cleaner.LOCKS.clear)
        cleanup.push_async_callback(lifecycle.run, lifecycle.SHUTDOWN)
        images.resume()                              # картинки, прерванные перезапуском, — повтор
        transcripts.resume()                         # ждущие в очереди — дальше (после recover и HTTP)
        speeches.resume()
        ocr.resume_queued()
        translate.resume_queued()
        knowledge.resume()                           # векторы документов, прерванные перезапуском
        chat_project_files.index_project_files()     # поиск по содержимому включённых проектов
        loops =([videos.start_watcher(), chat.start_sweeper(), media.start_purger(), transcripts.start_backfill(),
                  asyncio.create_task(cleaner.sweep()), asyncio.create_task(mcp_sections.watch_history()),
                  admin.start_check_watch(), trash.start_purger(), bridge.start_reminders()]
                 if state.WATCHER else [])
        if state.WATCHER:
            loops.append(chat_pending.start_reminders())   # напоминания о ждущей карточке «Чата»
        if state.WATCHER:
            loops.append(asyncio.create_task(ldap_auth.watch()))
            loops.append(asyncio.create_task(work_news.watch()))
        async def stop_loops():
            for task in loops:
                task.cancel()
            await asyncio.gather(*loops, return_exceptions=True)

        cleanup.push_async_callback(stop_loops)
        broker = await media_workbench.start_broker()
        if broker is not None:
            cleanup.push_async_callback(broker.close)
        yield


async def headers(request: Request, call_next):
    response = await chat_shares.public_guard(request, call_next)
    path = request.url.path
    assets = (("v" in request.query_params, response.status_code, STATIC_VERSION, VERSIONED)
              if path.startswith("/static/") else None)
    core.response_headers(response.headers, path, chat_shares.PUBLIC_HEADERS, email_accounts.PUBLIC_HEADERS, CSP,
                          cleaner_manual.workspace_origin, assets)
    return response


# auth.recheck: тело, которое разбирает FastAPI, прочитано до зависимостей — сессия и роль проверяются после него
app = FastAPI(title="studio", version=release.VERSION, lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None,
              dependencies=[Depends(auth.recheck_after_body)])
app.middleware("http")(auth.guard)
app.middleware("http")(headers)
app.mount(f"/static/v/{STATIC_VERSION}", auth.SNAPSHOT, name="static-versioned")
app.mount("/static", StaticFiles(directory=auth.STATIC), name="static")
# Для маршрутов со схемой оставляем прямую выдачу байтов Pydantic.
# Для моста определён свой формат с ASCII-экранированием.
include_json = partial(app.include_router, default_response_class=JSONResponse)
include_json(auth.router)
include_json(cleaner_oidc.router)
include_json(cleaner_manual.router)
include_json(email_accounts.router)
include_json(totp.router)
include_json(profile.router)
include_json(account.router)
include_json(screenlock.router)
include_json(connections.router)
include_json(checks.router)
include_json(profiles.router)
include_json(sections.router)
include_json(admin.router)
include_json(media.router)
include_json(media_workbench.router)
include_json(yandex_disk.router)
include_json(presets.router)          # раньше images: /api/images/presets — не id картинки
include_json(images.router)
include_json(videos.router)
include_json(chat_info.router)          # раньше chat: /api/chats/stats — не id диалога
app.include_router(chat.router)
include_json(chat_projects.router)
app.include_router(chat_project_files.router)
include_json(chat_pending.router)
include_json(chat_preview.router)         # окно HTML и SVG ответа «Чата»
include_json(chat_sources.router)         # источники «Знаний» под ответом
include_json(chat_list.router)
include_json(chat_fork.router)
include_json(chat_continue.router)         # «Новый диалог с итогом»
include_json(work_notes.router)
include_json(work_news.router)
app.include_router(knowledge.router)
app.include_router(knowledge_records.router)
include_json(roles.router)
include_json(skills.router)
include_json(memory.router)
include_json(mcp_contracts.router)       # раньше mcp_client: /api/mcp/status — не id сервера
include_json(mcp_client.router)
include_json(mcp_sections.router)
include_json(mcp_files.router)
include_json(my_files.router)
include_json(project_links.router)
include_json(file_tools.router)
include_json(aitools_api.router)
include_json(reference_tools.router)
include_json(my_files.public)            # анонимный `/f` со своей защитой (my_files.py)
include_json(chat_exports.router)
include_json(chat_shares.router)
include_json(dictation.router)
include_json(transcripts.router)
include_json(pdf_tools.router)
include_json(ocr.router)
include_json(translate.router)
include_json(voices.router)
include_json(speeches.router)
include_json(speeches.say_router)
include_json(jobs.router)
app.include_router(search.router)
include_json(trash.router)
include_json(help_page.router)
include_json(takeout.router)
include_json(agents.router)
include_json(bridge.router)
include_json(workspace.router)
app.include_router(claude_code.router)
include_json(project_access.router)
app.include_router(project_mirrors.router)
app.include_router(project_mirrors.all_router)
app.include_router(desktop.router)
include_json(code_usage.router)
include_json(code_activity.router)
include_json(push.router)
include_json(ntfy.router)
app.include_router(owui.router)
include_json(owui_share.router)


@app.exception_handler(RequestValidationError)
async def invalid_request(_request: Request, exc: RequestValidationError):
    """Отказ в общем формате и без разбора полей: разбор FastAPI повторяет присланное, в том числе пароль.
    Исключения — неверный адрес почты (`email_accounts.BadEmail`) и лишние вложения хода (`chat.ATTACHMENTS`): их
    слова свои, присланного в них нет."""
    detail = core.invalid_request(exc.errors(), email_accounts.BadEmail, email_accounts.BAD_EMAIL, chat.ATTACHMENTS)
    return JSONResponse(detail, status_code=422)


@app.api_route("/health", methods=PAGE, response_class=JSONResponse)
async def health():
    # static — хеш снимка статики: страница прежней выкладки по нему предлагает «Обновить» (stale.js)
    return {"status": "ok", "version": release.VERSION, "static": STATIC_VERSION, "revision": release.REVISION,
            "instance": release.instance(state.CFG.origin)}


@app.api_route("/robots.txt", methods=PAGE)
async def robots():
    return Response(ROBOTS, media_type="text/plain", headers={"Cache-Control": "no-cache"})


@app.api_route("/", methods=PAGE)
async def index(request: Request):
    # renew=False: страница cookie заново не ставит — продлит первый запрос /api/* вместе с cookie
    session = auth.session_user(request.cookies.get(auth.COOKIE), renew=False)
    if session is None:
        return RedirectResponse("/login", status_code=303)
    user, csrf = session
    if not email_accounts.has_email(user.id):
        return RedirectResponse("/account/email", status_code=303)
    # Hash-маршрут виден только браузеру: security даёт истечение общей сессии,
    # а lock.js применяет область защиты к открытому разделу до показа панели.
    lock = screenlock.snapshot(user.id, security.digest(request.cookies[auth.COOKIE]), csrf, "security")
    page = core.page_field(auth.page("index.html"), "{{lock_state}}", core.json_encode(lock))
    return HTMLResponse(page, headers={"Cache-Control": "no-store"})


@app.api_route("/sw.js", methods=PAGE)
async def service_worker():
    """Из корня: область работника — весь сайт (`Service-Worker-Allowed: /`)."""
    return Response(SW_BODY, media_type="text/javascript",
                    headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"})


@app.api_route("/manifest.webmanifest", methods=PAGE)
@app.api_route("/manifest.en.webmanifest", methods=PAGE)
async def manifest(request: Request):
    """Английский — для английского интерфейса: ранний static/i18n.js меняет `<link rel="manifest">` до установки."""
    return FileResponse(auth.STATIC / request.url.path.removeprefix("/"), media_type="application/manifest+json",
                        headers={"Cache-Control": "no-cache"})


@app.api_route("/apple-touch-icon.png", methods=PAGE)
@app.api_route("/apple-touch-icon-precomposed.png", methods=PAGE)
async def apple_touch_icon():
    """iOS спрашивает значок из корня сам, если не нашёл подходящий в странице."""
    return FileResponse(auth.STATIC / "icons" / "apple-touch-icon.png", media_type="image/png",
                        headers={"Cache-Control": "no-cache"})


@app.api_route("/favicon.ico", methods=PAGE)
async def favicon():
    return FileResponse(auth.STATIC / "icons" / "favicon.ico", media_type="image/x-icon",
                        headers={"Cache-Control": "no-cache"})


@app.api_route("/offline.html", methods=PAGE)
async def offline():
    return HTMLResponse(auth.page("offline.html"), headers={"Cache-Control": "no-cache"})
