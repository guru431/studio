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
import html
import json
import logging
import mimetypes
import os
from contextlib import AsyncExitStack, asynccontextmanager

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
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
import static_assets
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
SW_BODY = f'const VERSION = "{STATIC_VERSION}";\n' + (auth.STATIC / "sw.js").read_text(encoding="utf-8")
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
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers.setdefault("Referrer-Policy", "same-origin")
    if request.url.path in ("/share", "/f") or request.url.path.startswith(("/share/", "/f/")):
        response.headers.update(chat_shares.PUBLIC_HEADERS)
    if request.url.path.startswith("/account/"):
        response.headers.update(email_accounts.PUBLIC_HEADERS)
    if response.headers.get("content-type", "").startswith("text/html"):
        cleaner_origin = cleaner_manual.workspace_origin() if request.url.path == "/" else ""
        frame = f"; frame-src 'self' {cleaner_origin}" if cleaner_origin else ""
        response.headers.setdefault("Content-Security-Policy", CSP + frame)
    if request.url.path.startswith("/static/"):
        versioned = "v" in request.query_params or request.url.path.startswith(f"/static/v/{STATIC_VERSION}/")
        response.headers["Cache-Control"] = (VERSIONED if response.status_code in (200, 304) else 'no-store') if versioned else "no-cache"
    return response


# auth.recheck: тело, которое разбирает FastAPI, прочитано до зависимостей — сессия и роль проверяются после него
app = FastAPI(title="studio", version=release.VERSION, lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None,
              dependencies=[Depends(auth.recheck_after_body)])
app.middleware("http")(auth.guard)
app.middleware("http")(headers)
app.mount(f"/static/v/{STATIC_VERSION}", static_assets.Snapshot(auth.STATIC), name="static-versioned")
app.mount("/static", StaticFiles(directory=auth.STATIC), name="static")
app.include_router(auth.router)
app.include_router(cleaner_oidc.router)
app.include_router(cleaner_manual.router)
app.include_router(email_accounts.router)
app.include_router(totp.router)
app.include_router(profile.router)
app.include_router(account.router)
app.include_router(screenlock.router)
app.include_router(connections.router)
app.include_router(checks.router)
app.include_router(profiles.router)
app.include_router(sections.router)
app.include_router(admin.router)
app.include_router(media.router)
app.include_router(media_workbench.router)
app.include_router(yandex_disk.router)
app.include_router(presets.router)          # раньше images: /api/images/presets — не id картинки
app.include_router(images.router)
app.include_router(videos.router)
app.include_router(chat_info.router)          # раньше chat: /api/chats/stats — не id диалога
app.include_router(chat.router)
app.include_router(chat_projects.router)
app.include_router(chat_project_files.router)
app.include_router(chat_pending.router)
app.include_router(chat_preview.router)         # окно HTML и SVG ответа «Чата»
app.include_router(chat_sources.router)         # источники «Знаний» под ответом
app.include_router(chat_list.router)
app.include_router(chat_fork.router)
app.include_router(chat_continue.router)         # «Новый диалог с итогом»
app.include_router(knowledge.router)
app.include_router(knowledge_records.router)
app.include_router(roles.router)
app.include_router(skills.router)
app.include_router(memory.router)
app.include_router(mcp_contracts.router)       # раньше mcp_client: /api/mcp/status — не id сервера
app.include_router(mcp_client.router)
app.include_router(mcp_sections.router)
app.include_router(mcp_files.router)
app.include_router(my_files.router)
app.include_router(project_links.router)
app.include_router(file_tools.router)
app.include_router(aitools_api.router)
app.include_router(reference_tools.router)
app.include_router(my_files.public)            # анонимный `/f` со своей защитой (my_files.py)
app.include_router(chat_exports.router)
app.include_router(chat_shares.router)
app.include_router(dictation.router)
app.include_router(transcripts.router)
app.include_router(pdf_tools.router)
app.include_router(ocr.router)
app.include_router(translate.router)
app.include_router(voices.router)
app.include_router(speeches.router)
app.include_router(speeches.say_router)
app.include_router(jobs.router)
app.include_router(search.router)
app.include_router(trash.router)
app.include_router(help_page.router)
app.include_router(takeout.router)
app.include_router(agents.router)
app.include_router(bridge.router)
app.include_router(workspace.router)
app.include_router(claude_code.router)
app.include_router(project_access.router)
app.include_router(project_mirrors.router)
app.include_router(project_mirrors.all_router)
app.include_router(desktop.router)
app.include_router(code_usage.router)
app.include_router(code_activity.router)
app.include_router(push.router)
app.include_router(ntfy.router)
app.include_router(owui.router)
app.include_router(owui_share.router)


@app.exception_handler(RequestValidationError)
async def invalid_request(_request: Request, exc: RequestValidationError):
    """Отказ в общем формате и без разбора полей: разбор FastAPI повторяет присланное, в том числе пароль.
    Исключения — неверный адрес почты (`email_accounts.BadEmail`) и лишние вложения хода (`chat.ATTACHMENTS`): их
    слова свои, присланного в них нет."""
    if any(isinstance((e.get("ctx") or {}).get("error"), email_accounts.BadEmail) for e in exc.errors()):
        return JSONResponse({"detail": {"code": "email", "message": email_accounts.BAD_EMAIL}}, status_code=422)
    if any(e.get("type") == "too_long" and tuple(e.get("loc", ()))[-1:] == ("attachment_ids",) for e in exc.errors()):
        return JSONResponse({"detail": {"code": "attachments", "message": chat.ATTACHMENTS}}, status_code=422)
    return JSONResponse({"detail": {"code": "invalid", "message": "неверные данные запроса"}}, status_code=422)


@app.api_route("/health", methods=PAGE)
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
    page = auth.page("index.html").replace("{{lock_state}}", html.escape(json.dumps(lock)))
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
