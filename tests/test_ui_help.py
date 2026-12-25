"""«Справка» в браузере: меню тем, одна статья, адрес и возврат к началу."""
import httpx
import pytest

from conftest import browser  # noqa: F401 — фикстура браузера
from live_app import start_live_app
from test_ui_browser import MENU_OPEN, READY, problems, signin
from test_ui_desktop import desktop_browser

pytestmark = [pytest.mark.integration, pytest.mark.timeout(300)]


@pytest.fixture(scope="module")
def live(tmp_path_factory):
    app = start_live_app(tmp_path_factory.mktemp("studio-live-help"))
    yield app
    app.stop()


@pytest.mark.parametrize("width", [320, 1280])
def test_help_page_opens_a_topic_from_the_menu(browser, live, width):
    login = f"help{width}"
    live.add_user(login)
    mobile_menu = [("click", ".help-toggle")] if width == 320 else []
    r = browser.drive(live.url + "/", [*signin(login), ("wait", READY),
        ("click", "#avatar"), ("wait", MENU_OPEN), ("click", "#menu a[href='#/help']"),
        ("wait", "document.querySelector('#help-start') && document.querySelectorAll('#help-toc a').length >= 10"),
        ("eval", "title", "document.querySelector('#view h1').textContent"),
        ("eval", "first", "document.querySelector('#help-text h2').textContent"),
        ("eval", "cards", "document.querySelectorAll('.help-card').length"),
        *mobile_menu,
        ("click", "#help-toc [data-help-section='security']"),
        ("wait", "document.activeElement.id === 'help-security'"),
        ("eval", "article", r"""[location.hash, document.querySelector('#help-toc [aria-current=page]').dataset.helpSection,
          document.querySelectorAll('#help-text h2').length, /docs\/|\.md\b/.test(document.querySelector('#help-text').textContent)]"""),
        ("eval", "overflow", "document.documentElement.scrollWidth > innerWidth"),
        ("eval", "back", "history.back()"),
        ("wait", "document.querySelector('#help-start') && location.hash === '#/help'")],
        width=width, mobile=width == 320)
    assert not r.get("failed"), r
    values = r["values"]
    assert values["title"] == "Справка" and values["first"] == "Начало работы"
    assert values["cards"] == 4 and not values["overflow"]
    assert values["article"] == ["#/help/security", "security", 1, False]
    assert not problems(r), problems(r)


@pytest.mark.parametrize("width,lang", [(320, "ru"), (1280, "en")])
def test_search_help_and_open_local_picture(desktop_browser, live, width, lang):
    mobile = width == 320
    login = f"guide-{desktop_browser.browser_type.name}-{lang}"
    live.add_user(login)
    signed = httpx.post(live.url + "/login", data={"login": login, "password": "password-123"})
    assert signed.status_code == 303
    cookie = "; ".join(f"{key}={value}" for key, value in signed.cookies.items())
    with desktop_browser.new_context(viewport={"width": width, "height": 720}, has_touch=mobile,
                                     service_workers="block", extra_http_headers={"Cookie": cookie},
                                     is_mobile=mobile and desktop_browser.browser_type.name != "firefox") as context:
        context.add_init_script(f"localStorage.setItem('studio-language', '{lang}')")
        page = context.new_page()
        page.set_default_timeout(10000)
        page.goto(live.url + "/#/help/search")
        page.locator("#help-search").wait_for()
        assert not page.locator('[data-help-section="admin"]').count()
        if mobile:
            page.locator(".help-toggle").tap()
        search = page.locator("#help-query")
        search.fill("PDF/A")
        hit = page.locator("#help-toc a")
        assert hit.count() == 1 and hit.get_attribute("data-help-section") == "documents"
        if mobile:
            hit.tap()
        else:
            hit.click()
        page.locator("#help-documents").wait_for()
        picture = page.locator(".help-figure img")
        picture.scroll_into_view_if_needed()
        page.wait_for_function("() => document.querySelector('.help-figure img')?.naturalWidth > 0")
        assert picture.get_attribute("alt") and picture.get_attribute("src").endswith(f"/help/{lang}/ocr.png")
        assert page.locator(".help-figure a").get_attribute("href") == picture.get_attribute("src")
        assert picture.evaluate("""img => {
            const box = img.getBoundingClientRect();
            return box.width > 0 && box.left >= 0 && box.right <= innerWidth &&
                document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2) === img;
        }""")
        page.locator(".help-prose > :last-child").scroll_into_view_if_needed()
        assert page.evaluate("document.querySelector('#view').scrollWidth <= document.querySelector('#view').clientWidth")
