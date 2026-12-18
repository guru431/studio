"""Оболочка приложения (app/static, app/main.py): адреса только свои, PWA ставится, служебный
работник не кэширует API и медиа, у страниц — CSP и nosniff."""
import json
import re

from conftest import APP, make_user, signin

STATIC = APP / "static"


#: ссылки, по которым человек уходит сам (новая вкладка, без Referer), — не загрузка чужого ресурса
LINKS = (
    "https://dashboard.exa.ai/api-keys",
    "https://code.claude.com/docs/en/overview#get-started",
    "https://github.com/openai/codex#installing-and-running-codex-cli",
    "https://opencode.ai/docs/",
    "https://www.deepseek.com/harness/en/",
    "https://antigravity.google/docs/cli/getting-started/",
    "https://pi.dev/",
    "https://yandex.ru/support/yandex-360/customers/disk/web/ru/upload-and-download/webdav",
)


def test_static_has_no_external_urls():
    for p in STATIC.rglob("*"):
        if p.suffix in {".html", ".js", ".css", ".webmanifest"} and "vendor" not in p.parts:
            text = p.read_text(encoding="utf-8")
            for link in LINKS:
                text = text.replace(f"'{link}'", "''")
            assert not re.search(r"https?://(?!localhost)", text), p


def test_static_has_no_lan_addresses():
    """/static открыт всем в интернете: адреса LAN (шлюз и прочее) в примерах — не свои (B1-M6)."""
    for p in STATIC.rglob("*"):
        if p.suffix in {".html", ".js", ".css", ".webmanifest"} and "vendor" not in p.parts:
            assert not re.search(r"\b192\.168\.\d+\.\d+", p.read_text(encoding="utf-8")), p


def test_vendor_files_name_package_and_version():
    banners = {"marked.min.js": "marked 18.1.1", "purify.min.js": "dompurify 3.4.17",
               "highlight.min.js": "highlight.js 11.12.0", "hl-paper.css": "highlight.js 11.12.0",
               "hl-graphite.css": "highlight.js 11.12.0", "lucide.min.js": "lucide 1.17.0",
               "qrcode.js": "qrcode-generator 1.4.4", "katex/katex.min.js": "katex 0.19.1",
               "katex/katex.min.css": "katex 0.19.1"}
    for name, banner in banners.items():
        first = (STATIC / "vendor" / name).read_text(encoding="utf-8").splitlines()[0]
        assert banner in first, name


def test_manifest_makes_an_installable_app():
    m = json.loads((STATIC / "manifest.webmanifest").read_text(encoding="utf-8"))
    assert m["name"] == m["short_name"] == "Студия"
    assert m["start_url"] == "/" and m["scope"] == "/" and m["display"] == "standalone" and m["lang"] == "ru"
    # заставка PWA одна на обе темы — нейтральный серый (рамка полей), не тёмный «Графит»
    assert m["background_color"] == m["theme_color"] == "#7f786c"
    sizes = {(i["sizes"], i.get("purpose", "any")) for i in m["icons"]}
    assert {("192x192", "any"), ("512x512", "any"), ("512x512", "maskable")} <= sizes
    for icon in m["icons"]:
        assert icon["src"].startswith("/static/icons/")
        assert (STATIC / icon["src"].removeprefix("/static/")).is_file(), icon["src"]


def test_english_manifest_is_the_same_app_named_in_english():
    """FINDINGS 06:F4: английский интерфейс ставит «Studio» — то же приложение (`id`, адреса, значки, цвета)."""
    ru = json.loads((STATIC / "manifest.webmanifest").read_text(encoding="utf-8"))
    en = json.loads((STATIC / "manifest.en.webmanifest").read_text(encoding="utf-8"))
    names = ("name", "short_name", "description", "lang", "shortcuts")
    assert {k: v for k, v in en.items() if k not in names} == {k: v for k, v in ru.items() if k not in names}
    assert en["name"] == en["short_name"] == "Studio" and en["lang"] == "en"
    english = json.JSONDecoder().raw_decode((STATIC / "en.js").read_text(encoding="utf-8").split("Object.freeze(")[1])[0]
    assert en["description"] == english[ru["description"]]
    # ярлыки — те же адреса и значки, имена — словарём страницы
    assert [{**s, "name": english[s["name"]]} for s in ru["shortcuts"]] == en["shortcuts"]
    early = (STATIC / "i18n.js").read_text(encoding="utf-8")
    assert "setAttribute('href', '/manifest.en.webmanifest')" in early
    for page in ("index.html", "login.html"):         # ссылка — до раннего скрипта, иначе он её не найдёт
        html = (STATIC / page).read_text(encoding="utf-8")
        assert -1 < html.index('rel="manifest"') < html.index("/static/i18n.js"), page


def test_manifest_shares_into_the_service_worker_and_offers_shortcuts():
    """Лист «Поделиться» шлёт POST на адрес, который принимает sw.js (у сервера такого маршрута нет — не новый
    анонимный вход); ярлыки — разделы оболочки с именами реестра."""
    from test_sections_meta import registry

    names = {sid: name for sid, name, _ in registry()}
    m = json.loads((STATIC / "manifest.webmanifest").read_text(encoding="utf-8"))
    share = m["share_target"]
    assert (share["action"], share["method"], share["enctype"]) == ("/receive", "POST", "multipart/form-data")
    assert share["params"]["files"] == [{"name": "files", "accept": share["params"]["files"][0]["accept"]}]
    assert {"audio/*", "image/*", "application/pdf"} <= set(share["params"]["files"][0]["accept"])
    sw = (STATIC / "sw.js").read_text(encoding="utf-8")
    assert "const RECEIVE = '/receive';" in sw and "const RECEIVED = 'studio-received';" in sw
    assert "const RECEIVED = 'studio-received';" in (STATIC / "js" / "share-target.js").read_text(encoding="utf-8")
    assert not [p.name for p in APP.glob("*.py") if '"/receive' in p.read_text(encoding="utf-8")]
    shortcuts = {s["url"]: s["name"] for s in m["shortcuts"]}
    assert shortcuts == {"/#/chat?new=1": "Новый чат", "/#/search": "Поиск", "/#/code": names["code"]}
    for s in m["shortcuts"]:
        assert all((STATIC / i["src"].removeprefix("/static/")).is_file() for i in s["icons"])


def test_manifest_icons_are_png_only():
    """SVG `sizes: any` iOS берёт первой и не читает — рисует букву на theme_color."""
    m = json.loads((STATIC / "manifest.webmanifest").read_text(encoding="utf-8"))
    assert m["icons"] and all(i["type"] == "image/png" and i["src"].endswith(".png") for i in m["icons"])


def test_icons_have_the_sizes_they_claim():
    from PIL import Image
    for name, size in {"icon-192.png": 192, "icon-512.png": 512, "icon-maskable-512.png": 512,
                       "apple-touch-icon.png": 180}.items():
        with Image.open(STATIC / "icons" / name) as im:
            assert im.size == (size, size), name
    for name in ("apple-touch-icon.png", "icon-maskable-512.png"):
        with Image.open(STATIC / "icons" / name) as im:
            assert im.mode == "RGB", name                   # без прозрачности: iOS залил бы её чёрным
    with Image.open(STATIC / "icons" / "favicon.ico") as im:
        assert {(16, 16), (32, 32), (48, 48)} <= set(im.info["sizes"])


def test_icon_is_the_bubble_with_a_spark():
    from PIL import Image
    near = lambda a, b: all(abs(x - y) <= 30 for x, y in zip(a, b))
    with Image.open(STATIC / "icons" / "apple-touch-icon.png") as im:
        assert near(im.getpixel((6, 6)), (0xe2, 0x82, 0x5c))       # градиент у левого верхнего угла
        assert near(im.getpixel((60, 60)), (255, 255, 255))         # облачко
        assert near(im.getpixel((90, 86)), (0xc9, 0x64, 0x42))      # центр искры
    with Image.open(STATIC / "icons" / "icon-512.png") as im:
        assert im.getpixel((2, 2))[3] == 0                          # скруглённый угол прозрачен
    svg = (STATIC / "icons" / "icon.svg").read_text(encoding="utf-8")
    assert "#e2825c" in svg and "A84 84 0 0 1 428 192" in svg and "C266 222 286 236 340 246" in svg


def test_pages_link_the_same_icon():
    for page in ("index.html", "login.html"):
        text = (STATIC / page).read_text(encoding="utf-8")
        assert '<link rel="apple-touch-icon" sizes="180x180" href="/static/icons/apple-touch-icon.png">' in text, page
    assert '<img class="logo" src="/static/icons/icon.svg" alt="">' in (STATIC / "index.html").read_text(encoding="utf-8")


def test_root_icon_paths_answer_without_login(studio):
    touch = (STATIC / "icons" / "apple-touch-icon.png").read_bytes()
    for path in ("/apple-touch-icon.png", "/apple-touch-icon-precomposed.png"):
        r = studio.c.get(path)
        assert r.status_code == 200 and r.headers["content-type"] == "image/png" and r.content == touch, path
    r = studio.c.get("/favicon.ico")
    assert r.status_code == 200 and r.headers["content-type"] in ("image/x-icon", "image/vnd.microsoft.icon")


def test_avatar_menu_is_a_disclosure_with_one_theme_choice():
    """Меню аватара — панель, не role="menu" (в ней сегмент радиокнопок): имя → тема «Авто · Светлая · Тёмная» →
    «Настройки» → «Администрирование» → разделитель → «Выйти». Шрифт, масштаб и нижняя панель — в «Оформлении»."""
    index = (STATIC / "index.html").read_text(encoding="utf-8")
    menu = index[index.index('<div id="menu"'):]
    menu = menu[:menu.index("</div>\n<main")]
    assert 'role="menu' not in menu and 'aria-haspopup="menu"' not in index
    assert re.search(r'<button id="avatar"[^>]*aria-expanded="false"[^>]*aria-controls="menu"', index)
    order = ['class="menu-who"', 'href="#/settings"', 'id="menu-admin"', 'class="menu-sep"',
             'id="menu-theme-auto"', 'id="menu-theme-light"', 'id="menu-theme-dark"', 'id="theme-save-status"',
             '<details id="menu-device">', 'href="#/settings/appearance"', 'id="menu-logout"']
    assert [menu.index(mark) for mark in order] == sorted(menu.index(mark) for mark in order)
    assert "appearance-controls" not in menu and "theme-toggle" not in index and "theme-mode" not in index
    assert "menu.insertBefore" not in (STATIC / "js" / "mobile-navigation.js").read_text(encoding="utf-8")


def test_text_fields_carry_the_mic_through_field_js_and_have_no_seed():
    """Микрофон и «очистить» — только через field.js (спека 2026-10-27-studio-ui-tidy, 4.4): разделы attachMic сами
    не зовут, пустых `mic-note` нет; полей seed у фото, видео и пресетов нет (4.5)."""
    js = STATIC / "js"
    for name in ("chat.js", "photo.js", "editor.js", "video.js", "speech.js", "search.js"):
        text = (js / name).read_text(encoding="utf-8")
        assert "fieldBox(" in text and "attachMic" not in text and "mic-note" not in text, name
    assert "attachMic(" in (js / "field.js").read_text(encoding="utf-8")
    css = (STATIC / "css" / "app.css").read_text(encoding="utf-8")
    assert ".mic-note" not in css and ".with-mic" not in css and ".chip-seed" not in css
    for name in ("photo.js", "video.js", "presets.js"):
        text = (js / name).read_text(encoding="utf-8")
        assert not re.search(r"photo-seed|video-seed|chip-seed|chip-vseed|preset-with-seed|SEED_MAX", text), name
    for name in ("chat.js", "photo.js", "video.js", "speech.js"):
        text = (js / name).read_text(encoding="utf-8")
        assert "composer-bar" in text and ("composer-go" in text or "composerAction(" in text), name


def test_service_worker_never_caches_api_or_media():
    sw = (STATIC / "sw.js").read_text(encoding="utf-8")
    assert "'/api/'" in sw and "'/static/js/'" in sw
    # в кэш оболочки попадает только она сама при установке (addAll); ответы на лету не кладутся никогда — put только
    # в свои кэши устройства: принятое листом «Поделиться» (файлы и описание) и число значка
    assert sw.count(".put(") == 3 and sw.count("caches.open(CACHE)") == 1
    assert ".put(" not in sw[sw.index("addEventListener('fetch'"):]
    assert "/offline.html" in sw and "studio-shell-" in sw


def test_job_notifications_use_the_registration_api():
    """Мобильный браузер: уведомления регистрации, а не неподдерживаемый конструктор."""
    sw = (STATIC / "sw.js").read_text(encoding="utf-8")
    # pushManager — только у переподписки (pushsubscriptionchange), не у уведомлений «В работе»
    assert sw.count("pushManager") == 1 and sw.index("pushManager") > sw.index("'pushsubscriptionchange'")
    jobs = (STATIC / "js" / "jobs.js").read_text(encoding="utf-8")
    # только showNotification регистрации: конструктор на Android — «Illegal constructor»
    code = "\n".join(line for line in jobs.splitlines() if not line.lstrip().startswith(("*", "/*", "//")))
    assert "registration.showNotification(" in code and not re.search(r"new\s+Notification\s*\(", code)


def test_service_worker_shows_a_push_and_opens_it_like_a_job():
    """Push «Claude Code» (спека 2026-10-28-studio-claude-code-design, 6.8): обработчик `push` показывает
    уведомление регистрации из полезной нагрузки (сбой разбора — пустая), адрес — в data.href для того же
    notificationclick; шапка больше не говорит, что push нет."""
    sw = (STATIC / "sw.js").read_text(encoding="utf-8")
    assert "addEventListener('push'" in sw and "event.data.json()" in sw
    assert "self.registration.showNotification(" in sw and "data: { href:" in sw and "'Студия'" in sw
    assert "push здесь нет" not in sw
    # тот же tag (чат) — снова звук; без tag renotify бросил бы TypeError — только условно
    assert "...(tag ? { renotify: true } : {})" in sw and sw.count("renotify: true") == 1
    settings = (STATIC / "js" / "settings-notifications.js").read_text(encoding="utf-8")
    sync = (STATIC / "js" / "push-sync.js").read_text(encoding="utf-8")
    # в localStorage — только флаг устройства по учётке ('1'), ни ключей, ни адреса подписки
    assert "localStorage.setItem" not in settings and "import { pushFlag } from './push-sync.js';" in settings
    assert re.findall(r"localStorage\.setItem\(([^)]+)\)", sync) == ["key, '1'", "key, '1'"]
    assert "const PUSH_KEY = 'studio-push';" in sync and "const key = `${PUSH_KEY}:${me.id}`;" in sync
    assert "userVisibleOnly: true" in settings


def test_service_worker_resubscribes_when_the_browser_changes_the_push_subscription():
    """Браузер сменил подписку сам — `pushsubscriptionchange`: новая (из события или заново ключом VAPID сервера)
    уходит `POST /api/me/push` с CSRF сессии из GET /api/me; не дошла — снимается (флажок «Настроек» сверяется с
    подпиской браузера: settings.js pushBox)."""
    sw = (STATIC / "sw.js").read_text(encoding="utf-8")
    start = sw.index("addEventListener('pushsubscriptionchange'")
    handler = sw[start:sw.index("\n});", start)]
    assert "event.waitUntil(" in handler and "event.newSubscription" in handler
    assert "fetch('/api/me/push')" in handler and "pushManager.subscribe({ userVisibleOnly: true" in handler
    assert "fetch('/api/me')" in handler and "'x-studio-csrf': csrf" in handler
    assert re.search(r"fetch\('/api/me/push', \{ method: 'POST'", handler) and "sub.toJSON()" in handler
    assert "sub.unsubscribe()" in handler
    # запертая студия (423): подписку не снимать — её отправит страница после отпирания (push-sync.js)
    assert "err.status === 423" in handler and "push: 'resync'" in handler
    sync = (STATIC / "js" / "push-sync.js").read_text(encoding="utf-8")
    assert "data.push === 'resync'" in sync and "api('POST', '/api/me/push', { ...sub.toJSON(), lang: language() })" in sync
    assert "setupPushSync()" in (STATIC / "js" / "app.js").read_text(encoding="utf-8")
    settings = (STATIC / "js" / "settings-notifications.js").read_text(encoding="utf-8")
    assert "r.pushManager.getSubscription()" in settings and "PUSH_READY_SEC = 10" in settings


def test_pages_send_csp_and_nosniff(studio):
    def check(r):
        assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
        csp = r.headers["content-security-policy"]
        assert "script-src 'self'" in csp and "frame-ancestors 'none'" in csp and "base-uri 'none'" in csp
        # картинка из ответа модели (markdown `![](http://…)`) — <img> с внешним src: DOMPurify (markdown.js)
        # его пропускает, наружу запрос не уходит только из-за img-src
        assert "img-src 'self' blob: data:" in csp
        assert r.headers["x-content-type-options"] == "nosniff"
        assert r.headers["referrer-policy"] == "same-origin"

    check(studio.c.get("/login"))
    check(studio.c.get("/offline.html"))
    make_user(studio, "owner")
    signin(studio, "owner")
    check(studio.c.get("/"))


def test_pages_carry_the_static_version(studio):
    import main
    assert re.fullmatch(r"[0-9a-f]{12}", main.STATIC_VERSION)
    page = studio.c.get("/login").text
    assert f"/static/v/{main.STATIC_VERSION}/css/app.css?v={main.STATIC_VERSION}" in page and "{{" not in page
    make_user(studio, "owner")
    signin(studio, "owner")
    page = studio.c.get("/").text
    assert f"/static/v/{main.STATIC_VERSION}/js/app.js" in page and "{{" not in page
    assert 'rel="manifest"' in page and 'rel="apple-touch-icon"' in page
    assert page.count('name="theme-color"') == 2


def test_shell_files_are_public_and_api_is_not(studio):
    for path in ("/sw.js", "/manifest.webmanifest", "/manifest.en.webmanifest", "/offline.html", "/static/css/app.css",
                 "/static/js/app.js", "/static/icons/icon-192.png", "/static/vendor/marked.min.js"):
        assert studio.c.get(path).status_code == 200, path
    for path in ("/manifest.webmanifest", "/manifest.en.webmanifest"):
        assert studio.c.get(path).headers["content-type"].startswith("application/manifest+json"), path
    assert studio.c.get("/static/js/app.js").headers["content-type"].startswith(("text/javascript",
                                                                                 "application/javascript"))
    assert studio.c.get("/api/me").status_code == 401


def test_static_scripts_revalidate_and_versioned_files_are_kept(studio):
    assert studio.c.get("/static/js/app.js").headers["cache-control"] == "no-cache"
    assert "immutable" in studio.c.get("/static/css/app.css?v=abc").headers["cache-control"]


def test_sw_carries_the_static_version(studio):
    import main
    r = studio.c.get("/sw.js")
    assert r.status_code == 200 and r.headers["content-type"].startswith(("text/javascript", "application/javascript"))
    assert r.text.startswith(f'const VERSION = "{main.STATIC_VERSION}";')
    assert re.match(r'const VERSION = "[0-9a-f]{12}";', r.text)
    assert r.headers["cache-control"] == "no-cache" and r.headers["service-worker-allowed"] == "/"


def test_photo_preview_knows_the_thumbnail_side():
    """srcset превью называет ширину миниатюры по media.THUMB_SIDE — копия в photo.js не расходится."""
    import media
    side, = re.findall(r"const THUMB_SIDE = (\d+);", (STATIC / "js" / "photo.js").read_text(encoding="utf-8"))
    assert int(side) == media.THUMB_SIDE


def test_profile_module_is_gone_and_the_menu_opens_settings():
    assert not (STATIC / "js" / "profile.js").exists()
    assert re.search(r'href="#/settings"[^>]*>Настройки</a>', (STATIC / "index.html").read_text(encoding="utf-8"))
