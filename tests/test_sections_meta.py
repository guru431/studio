"""Реестр разделов страницы (app/static/js/sections-meta.js) — один источник имён, значков и порядка: сверка с
именами сервера, push, страницей входа, manifest и словарём docs/glossary.md, без браузера."""
import json
import re

from conftest import APP

import push
import sections

STATIC = APP / "static"
JS = STATIC / "js"
ORDER = ["chat", "photo", "video", "speech", "transcribe", "ocr", "media", "translate", "cleaner", "owui", "code"]


def registry():
    text = (JS / "sections-meta.js").read_text(encoding="utf-8")
    return re.findall(r'''\{ id: '(\w+)', name: tr\(["']([^"']+)["']\)(?:, group: '(\w+)')?''', text)


def test_rail_order_is_grouped_and_names_match_the_server():
    rows = registry()
    assert [sid for sid, _, _ in rows] == ORDER
    assert [group for *_, group in rows] == ["", "generation", "generation", "generation", "recognition",
                                           "recognition", "", "", "", "", ""]
    names = {sid: name for sid, name, _ in rows}
    for sid, name in sections.NAMES.items():
        if sid in names:
            assert names[sid] == name, sid
    assert names["speech"] == "Аудио" and names["transcribe"] == "Звук"
    assert names["ocr"] == "Сканы" and names["code"] == push.TITLE == "Агенты"


def test_flags_say_which_sections_keep_history_and_settings():
    """`history: false` — раздела нет в «Поиске» (фильтр без него, иначе 422 у `search.SearchIn`), в «Удалить всю
    историю» и в разделах подключений; `settings: false` — нет страницы настроек. Исключения — только флагами реестра."""
    import search
    text = (JS / "sections-meta.js").read_text(encoding="utf-8")
    rows = dict(re.findall(r"^  \{ id: '(\w+)', (.*)$", text, re.M))
    no_history = {sid for sid, rest in rows.items() if "history: false" in rest}
    assert no_history == {"cleaner", "owui", "code", "media"}
    assert set(ORDER) - no_history == set(search.TITLES)
    assert {sid for sid, rest in rows.items() if "settings: false" in rest} == {"cleaner", "owui", "media"}
    for name in ("search.js", "settings.js", "connection-form.js"):
        assert "'owui'" not in (JS / name).read_text(encoding="utf-8"), name
    for name in ("search.js", "connection-form.js"):
        assert "!== 'code'" not in (JS / name).read_text(encoding="utf-8"), name


def test_english_notification_words_match_the_interface_catalog():
    """push и ntfy на английском (язык подписки) говорят словами страницы: имя раздела «Агентов» и поводы —
    переводы en.js, как у локальных уведомлений jobs.js."""
    import admin
    import bridge
    from test_i18n import catalog

    english = catalog()
    assert push.TITLES == {"ru": push.TITLE, "en": english[push.TITLE]}
    assert push.STUDIO == {"ru": "Студия", "en": english["Студия"]}
    words = [*bridge.ASK_WORDS.values(), *bridge.DONE_WORDS.values(), admin.CHECK_NOTICE, admin.COPY_NOTICE,
             *(text for _, *pair in push.JOB_NOTICES.values() for text in pair), push.DECISION_NOTICE]
    for text in words:
        assert english[text["ru"]] == text["en"], text


def test_every_section_has_an_icon_and_no_module_keeps_its_own_table():
    icons = (JS / "icons.js").read_text(encoding="utf-8")
    for sid in [*ORDER, "generation", "recognition"]:
        assert re.search(rf"^  {sid}: '", icons, re.M), sid
    # значки разделов — только в icons.js; рельс строится из реестра, а не размечен в index.html
    index = (STATIC / "index.html").read_text(encoding="utf-8")
    assert 'class="tab"' not in index and "data-section=\"chat\"" not in index
    for path in JS.glob("*.js"):
        if path.name == "icons.js":
            continue
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"^(export )?const ICONS = ", text, re.M), path.name


def test_login_returns_only_to_screens_the_router_knows():
    """Имена после входа — экраны app.js и старый адрес корзины, который перенаправляет роутер."""
    import auth
    loaders = re.findall(r"^  (\w+): \(\) => import\(", (JS / "app.js").read_text(encoding="utf-8"), re.M)
    assert "trash" in auth.PAGE_SECTIONS
    assert tuple(loaders) == tuple(section for section in auth.PAGE_SECTIONS if section != "trash")


def test_svg_markup_lives_only_in_icons_js():
    """Ни строк `<svg`, ни путей рисунка вне icons.js: копии расходились с набором (размер «Стопа», пути «Повторить»
    и скрепки). Значки кнопок index.html ставят app.js и lock.js; сторонние библиотеки (vendor/) — не наши."""
    markup = re.compile(r"<svg|viewBox|<path |<rect |<circle ")
    for path in [*JS.glob("*.js"), *STATIC.glob("*.html")]:
        if path.name == "icons.js":
            continue
        found = markup.search(path.read_text(encoding="utf-8"))
        assert found is None, (path.name, found and found.group(0))
    # символ-кнопка «⋯» — значок more и слова в aria-label
    assert "button('⋯'" not in (JS / "settings.js").read_text(encoding="utf-8")


def test_old_names_are_gone_from_the_interface():
    """Прежние имена «Речь» и «Панель» не появляются в интерфейсе."""
    for path in [*JS.glob("*.js"), *STATIC.glob("*.html")]:
        text = path.read_text(encoding="utf-8")
        for old in ("'Речь'", "«Речь»", ">Речь<", "'Панель'"):
            assert old not in text, (path.name, old)


def test_login_and_manifest_describe_all_sections():
    names = [name.lower() for _, name, _ in registry()]
    manifest = json.loads((STATIC / "manifest.webmanifest").read_text(encoding="utf-8"))
    login = (STATIC / "login.html").read_text(encoding="utf-8")
    for name in names:
        assert name in manifest["description"].lower(), name
        assert name in login.lower(), name


def test_glossary_names_the_sections_like_the_registry():
    glossary = (APP.parent / "docs" / "glossary.md").read_text(encoding="utf-8")
    for sid, name, _ in registry():
        row = re.search(rf"^\| `{sid}`[^|]*\| \*{{0,2}}([^|*]+?)\*{{0,2}}(?: \([^)]*\))? \|", glossary, re.M)
        assert row and row.group(1) == name, (sid, row and row.group(1))
