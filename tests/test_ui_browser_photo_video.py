from test_ui_browser import (
    API, ARCHIVED, BRUSH_EDIT, CLICKS, CLIP, COMPARE_SIDES, DRAG, FEED_MODULE, FEED_READY, FITS,
    GATEWAY_URL, GW_TOKEN, Image, JOBS_ROWS, MAKE_CHAIN, MODEL_IDS, NEWEST_DONE, NO_OVERFLOW,
    PHOTO_CARD, PNG_REAL, READY, SERVER_IMAGES, SLOW_POLLS, SPY, TRANSLATION_DOWN, VIDEO_FEED_READY,
    VIDEO_MODEL, add_gateway, asyncio, base64, browser, clips, deletes, described_picture, done_cards,
    go, grid_cols, httpx, ids, io, iphone, is_open, json, known_refusals, live, live_sql, long_press,
    make_clips, make_images, media_of_size, nth, photo_screen, picked, picture, png_of, problems,
    put_file, pytest, pytestmark, re, ready_clips, reload_page, selecting, set_value, shift_click,
    signin, slow_first, text_of, time, video_object, video_screen, viewer_details,
)


@pytest.mark.parametrize("width", [390, 1280])
@pytest.mark.parametrize("model", ["snofs", "flux"])
def test_photo_source_strength_mask_and_model_switch(browser, live, width, model):
    nxt = "flux" if model == "snofs" else "snofs"
    login = f"ph-{model}-{width}"
    live.add_user(login)
    start = len(live.gw.edits)
    r = browser.drive(live.url + "/", [*photo_screen(login), ("eval", "spy", SPY),
        put_file("#photo-file", png_of(40, 30, "blue")),
        ("wait", "document.querySelector('#photo-source img')?.naturalWidth === 40"),
        ("eval", "strengthShown", "!document.querySelector('#photo-strength-label').hidden"),
        set_value("#photo-strength", "0.4"),
        ("type", "#photo-prompt", "watercolor landscape"),
        ("click", "#photo-go"), ("wait", done_cards(1)),
        ("eval", "overflow", f"!({NO_OVERFLOW})"),
        ("click", "#photo-source-clear"),
        ("eval", "cleared", "document.querySelector('#photo-source').hidden"
                            " && document.querySelector('#photo-file').files.length === 0"),
        ("click", "#section-mcp-tool-pick"), ("click", f"#section-mcp-tool-menu [data-api-model$=':{model}']"),
        ("click", NEWEST_DONE), ("wait", is_open("#viewer")),
        *viewer_details(width), ("click", "#viewer .act-edit"),
        ("wait", f"{is_open('#editor')} && !document.querySelector('#viewer')"),
        ("eval", "defaultModel", "document.querySelector('#edit-model-label').textContent"),
        ("eval", "defaultTip", "document.querySelector('#edit-mode-tip').textContent"),
        ("type", "#edit-prompt", "change only this patch to green"),
        ("click", "#edit-local"), ("click", "#edit-submit"),
        ("eval", "emptyMask", f"{is_open('#editor')} && document.querySelector('#edit-error').textContent.length > 0"),
        ("click", "#edit-mask"), ("click", "#edit-submit"),
        ("wait", f"!{is_open('#editor')} && {done_cards(2)}"),
        ("click", "#section-mcp-tool-pick"), ("click", f"#section-mcp-tool-menu [data-api-model$=':{nxt}']"),
        ("click", NEWEST_DONE), ("wait", is_open("#viewer")),
        *viewer_details(width), ("click", "#viewer .act-edit"), ("wait", is_open("#editor")),
        ("eval", "reset", "!document.querySelector('#edit-local').checked && document.querySelector('#edit-prompt').value === ''"),
        ("eval", "nextLabel", "document.querySelector('#edit-model-label').textContent"),
        ("eval", "nextTip", "document.querySelector('#edit-mode-tip').textContent"),
        ("eval", "strengthVisible", "!document.querySelector('#edit-strength-label').hidden"),
        ("eval", "editorOverflow", f"!({NO_OVERFLOW}) || document.querySelector('#editor').scrollWidth"
                                   " > document.querySelector('#editor').clientWidth"),
        ("type", "#edit-prompt", "make the landscape a watercolor"),
        ("click", "#edit-submit"),
        ("wait", f"!{is_open('#editor')} && {done_cards(3)}"),
        ("eval", "forms", "window.sentForms"),
        ("eval", "media", f"(async () => (await {API}.api('GET', '/api/images')).items.map(i => i.media_id))()")],
        width=width, height=900, mobile=width == 390)
    assert not r.get("failed"), r
    v = r["values"]
    names = {"snofs": "SNOFS Krea 2", "flux": "FLUX"}
    assert v["strengthShown"] and not v["overflow"] and v["cleared"]
    assert names[model] in v["defaultModel"] and v["reset"] and names[nxt] in v["nextLabel"]
    # подсказка режима называет выбранную модель, а не снятую Lustify и не FLUX по умолчанию
    assert v["defaultTip"].startswith(names[model]) and v["nextTip"].startswith(names[nxt])
    assert "Lustify" not in v["defaultTip"] + v["nextTip"]
    assert v["strengthVisible"] == (nxt == "snofs") and not v["editorOverflow"] and v["emptyMask"]
    # страница: исходник файлом, затем фото истории с маской и без
    _newest, middle, oldest = v["media"]
    first, second, third = (f["form"] for f in v["forms"])
    assert [f["path"] for f in v["forms"]] == ["/api/images"] * 3
    assert first["model"] == "snofs" and first["strength"] == "0.4" and first["image"].startswith("file:")
    assert "source_media_id" not in first and "mask" not in first
    assert second["size"] == "original" and second["model"] == model and second["source_media_id"] == oldest
    assert second["mask"].startswith("file:") and "image" not in second
    assert third["size"] == "original" and third["model"] == nxt and third["source_media_id"] == middle
    assert "mask" not in third
    # шлюз: модель, сила только у SNOFS Krea 2, фото исходника
    edits = live.gw.edits[start:]
    assert len(edits) == 3
    assert edits[0][0]["model"] == MODEL_IDS["snofs"] and edits[0][0]["strength"] == "0.4"
    assert picture(edits[0][1]) == ((40, 30), (0, 0, 255))
    assert edits[1][0]["model"] == MODEL_IDS[model] and edits[1][0]["size"] == "64x48"
    assert edits[2][0]["model"] == MODEL_IDS[nxt]
    assert edits[1 if model == "snofs" else 2][0]["strength"] == "0.25"
    assert "strength" not in edits[2 if model == "snofs" else 1][0]
    assert not problems(r), problems(r)


@pytest.mark.parametrize("width", [320, 1280])
def test_brush_edit_of_a_picture_larger_than_2_mp_says_the_size_and_works(browser, live, width):
    """Находка 2026-11-09: картинка ленты со стороной больше 2048 — подсказка размера копии и правка кистью
    без 400 «маска … того же размера»."""
    login = f"ph-big-{width}"
    live.add_user(login)
    out = io.BytesIO()
    Image.new("RGB", (2100, 700), (0, 0, 255)).save(out, "PNG")
    live.gw.image_reply = (200, {"data": [{"b64_json": base64.b64encode(out.getvalue()).decode(), "seed": 5}]})
    start = len(live.gw.edits)
    try:
        r = browser.drive(live.url + "/", [*photo_screen(login, cards=1),
            ("click", NEWEST_DONE), ("wait", is_open("#viewer")),
            *viewer_details(width), ("click", "#viewer .act-edit"),
            ("wait", f"{is_open('#editor')} && !document.querySelector('#viewer')"),
            ("eval", "tip", "document.querySelector('#edit-size-tip').hidden ? null"
                            " : document.querySelector('#edit-size-tip').textContent"),
            ("eval", "editorOverflow", f"!({NO_OVERFLOW}) || document.querySelector('#editor').scrollWidth"
                                       " > document.querySelector('#editor').clientWidth"),
            ("type", "#edit-prompt", "change only this patch"),
            ("click", "#edit-local"), ("click", "#edit-mask"), ("click", "#edit-submit"),
            ("wait", f"!{is_open('#editor')} && {done_cards(2)}"),
            ("eval", "error", "document.querySelector('#edit-error')?.textContent || ''")],
            width=width, height=900, mobile=width == 320)
    finally:
        live.gw.image_reply = None
    assert not r.get("failed"), r
    v = r["values"]
    assert v["tip"] == "Фото будет уменьшено до 2046×682." and not v["editorOverflow"] and not v["error"]
    edits = live.gw.edits[start:]
    assert len(edits) == 1 and edits[0][0]["size"] == "2046x682"
    assert not problems(r), problems(r)


@pytest.mark.parametrize("width,model", [(390, "snofs"), (1280, "flux")])
def test_photo_description_is_edited_and_creates_without_a_source(browser, live, width, model):
    login = f"desc-{width}"
    live.add_user(login)
    text = "An exceptionally detailed landscape with precise lighting and textures. " * 100
    saved = live.gw.description_reply
    live.gw.description_reply = {"choices": [{"message": {"content": text}, "finish_reason": "stop"}]}
    d0, g0, e0 = len(live.gw.descriptions), len(live.gw.generations), len(live.gw.edits)
    described = f"{is_open('#describe-dialog')} && document.querySelector('#describe-text').value.length > 0"
    try:
        r = browser.drive(live.url + "/", [*photo_screen(login), ("eval", "spy", SPY),
            ("click", "#section-mcp-tool-pick"), ("click", f"#section-mcp-tool-menu [data-api-model$=':{model}']"),
            ("click", "#photo-menu-toggle"), ("wait", "document.querySelector('#photo-menu').matches(':popover-open')"),
            ("eval", "menu", "[...document.querySelectorAll('#photo-menu .menu-option')].map(e => e.textContent.trim())"),
            ("press", "Escape"), ("wait", "!document.querySelector('#photo-menu').matches(':popover-open')"),
            put_file("#describe-file", png_of(64, 48, "blue"), "source.png"),
            ("wait", described),
            ("eval", "descriptionLength", "document.querySelector('#describe-text').value.length"),
            ("eval", "append", "(() => { const t = document.querySelector('#describe-text'); t.value += ' Visible extra detail.';"
                               " t.dispatchEvent(new Event('input')); return true; })()"),
            ("type", "#describe-extra", "Добавь маленькую оранжевую лодку"),
            ("eval", "counter", "document.querySelector('#describe-counter').textContent"),
            ("click", "#describe-create"),
            ("wait", f"!{is_open('#describe-dialog')} && {done_cards(1)}"),
            ("eval", "prompt", "document.querySelector('#photo-prompt').value"),
            ("click", NEWEST_DONE), ("wait", is_open("#viewer")),
            *viewer_details(width), ("click", "#viewer .act-describe"), ("wait", described),
            ("eval", "fits", f"{NO_OVERFLOW} && document.querySelector('#describe-dialog').scrollWidth"
                             " <= document.querySelector('#describe-dialog').clientWidth"),
            ("eval", "forms", "window.sentForms"),
            ("eval", "tick", "new Promise(r => setTimeout(r, 300)).then(() => true)")],
            width=width, height=900, mobile=width == 390)
    finally:
        live.gw.description_reply = saved
    assert not r.get("failed"), r
    # текст в поле — получение подтверждено, сервер его стирает (повтор GET до того отдал бы его снова)
    assert len([s for s in r["sent"] if s.startswith("DELETE /api/images/descriptions/")]) == 2
    v = r["values"]
    assert {"Описать фото с устройства…", "Улучшить фото с устройства…"}.issubset(v["menu"])
    assert "Освободить карту" not in v["menu"]
    assert v["descriptionLength"] == len(text.strip()) and v["fits"]
    assert v["counter"].startswith(f"{len(v['prompt'])} / 24000")
    assert v["prompt"].startswith(text.strip()) and "Visible extra detail." in v["prompt"]
    assert "Добавь маленькую оранжевую лодку" in v["prompt"]
    paths = [f["path"] for f in v["forms"]]
    assert paths == ["/api/images/descriptions", "/api/images", "/api/images/descriptions"]
    created = v["forms"][1]["form"]
    assert created["model"] == model and created["prompt"] == v["prompt"]
    assert not {"image", "mask", "source_media_id"} & created.keys()
    assert v["forms"][0]["form"]["image"].startswith("file:") and v["forms"][2]["form"]["source_media_id"]
    bodies = live.gw.descriptions[d0:]
    assert [described_picture(b) for b in bodies] == [((64, 48), (0, 0, 255)), picture(PNG_REAL)]
    gens = live.gw.generations[g0:]
    assert len(gens) == 1 and len(live.gw.edits) == e0                  # по тексту, без исходного фото
    assert gens[0][0]["model"] == MODEL_IDS[model] and gens[0][0]["prompt"] == v["prompt"]
    assert not problems(r), problems(r)


@pytest.mark.parametrize("width", [390, 1280])
def test_enhance_photo_from_device_and_viewer(browser, live, width):
    login = f"upscale-{width}"
    live.add_user(login)

    async def upscale(request):
        assert request.headers.get("authorization") == f"Bearer {GW_TOKEN}"
        return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(PNG_REAL).decode()}]})

    route = "/slot/images/upscales"
    dialog = "#photo-upscale-dialog"
    live.gw.on[route] = upscale
    try:
        r = browser.drive(live.url + "/", [*photo_screen(login), ("eval", "spy", SPY),
            ("wait", "!document.querySelector('#photo-upscale-pick').hidden"),
            put_file("#upscale-file", png_of(64, 48, "blue")), ("wait", is_open(dialog)),
            ("eval", "fit", f"{NO_OVERFLOW} && document.querySelector('{dialog}').scrollWidth"
                            f" <= document.querySelector('{dialog}').clientWidth"),
            ("click", "#photo-upscale-submit"), ("wait", done_cards(1)),
            ("click", NEWEST_DONE), ("wait", is_open("#viewer")), *viewer_details(width), ("click", "#viewer .act-upscale"),
            ("wait", is_open(dialog)), set_value("[name=upscale-mode]", "fast"),
            set_value("[name=upscale-scale]", "1.5"), ("click", "#photo-upscale-submit"),
            ("wait", done_cards(2)), ("eval", "forms", "window.sentForms")],
            width=width, height=900, mobile=width == 390)
    finally:
        del live.gw.on[route]
    assert not r.get("failed"), r
    assert r["values"]["fit"]
    first, second = [v["form"] for v in r["values"]["forms"] if v["path"] == "/api/images/upscales"]
    assert first["image"].startswith("file:") and first["mode"] == "restore" and first["scale"] == "2"
    assert second["source_media_id"] and second["mode"] == "fast" and second["scale"] == "1.5"
    assert not problems(r), problems(r)


def test_photo_description_asks_before_replacing_the_prompt(browser, live):
    """«Описать фото с устройства» больше 20 МиБ — предел словами до отправки; «В поле промпта» ставит
    описание без генерации, свой промпт — только после вопроса («Отмена» его оставляет)."""
    login = "descask"
    live.add_user(login)
    saved = live.gw.description_reply
    live.gw.description_reply = {"choices": [{"message": {"content": "a red boat"}, "finish_reason": "stop"}]}
    d0, g0 = len(live.gw.descriptions), len(live.gw.generations)
    big = ("eval", "big", """(() => { const dt = new DataTransfer();
      dt.items.add(new File([new Uint8Array(20 * 1024 * 1024 + 1)], 'big.jpg', { type: 'image/jpeg' }));
      const input = document.querySelector('#describe-file'); input.files = dt.files;
      input.dispatchEvent(new Event('change', { bubbles: true })); return true; })()""")
    prompt = "document.querySelector('#photo-prompt').value"
    try:
        r = browser.drive(live.url + "/", [*photo_screen(login),
            ("type", "#photo-prompt", "мой промпт"), big,
            ("wait", "document.querySelector('#photo-error').textContent === 'Фото больше 20 МиБ'"),
            ("eval", "tooBig", f"[document.querySelector('#photo-error').textContent, {is_open('#describe-dialog')}]"),
            put_file("#describe-file", png_of(64, 48, "blue"), "source.png"),
            ("wait", "document.querySelector('#describe-text')?.value === 'a red boat'"),
            ("click", "#describe-to-field"), ("wait", is_open("#describe-replace-dialog")),
            ("click", "#describe-replace-dialog .dialog-close"), ("wait", f"!{is_open('#describe-replace-dialog')}"),
            ("eval", "kept", f"[{prompt}, {is_open('#describe-dialog')}]"),
            ("click", "#describe-to-field"), ("wait", is_open("#describe-replace-dialog")),
            ("click", "#describe-replace"), ("wait", f"!{is_open('#describe-dialog')}"),
            ("eval", "placed", f"[{prompt}, document.querySelector('#photo-go').disabled]")],
            width=390, height=900, mobile=True)
    finally:
        live.gw.description_reply = saved
    assert not r.get("failed"), r
    v = r["values"]
    assert v["tooBig"] == ["Фото больше 20 МиБ", False]
    assert v["kept"] == ["мой промпт", True]
    assert v["placed"] == ["a red boat", False]
    assert len(live.gw.descriptions) == d0 + 1 and len(live.gw.generations) == g0     # без генерации
    assert not problems(r), problems(r)


def test_photo_shows_a_description_started_before_the_reload(browser, live):
    """Описание, начатое до перезагрузки (или в другой вкладке), в ленте не видно: «Создать» получает 409
    busy — страница показывает строку с «Отменить», закрывает кнопки до конца задания и открывает после."""
    import images
    login = "orphan"
    live.add_user(login)

    async def held(request):
        """Описание «идёт», пока задание не отменят (предел — 20 с)."""
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and not any(j.state == "cancelling" for j in images.JOBS.values()):
            await asyncio.sleep(0.01)
        return await live.gw.builtin(request)

    # описание — запросом страницы мимо раздела: раздел о нём не знает, как после перезагрузки
    elsewhere = ("eval", "started", f"""(async () => {{ const m = {API}; const form = new FormData();
      form.append('image', new File([Uint8Array.from(atob('{base64.b64encode(png_of(8, 8, "red")).decode()}'),
        c => c.charCodeAt(0))], 's.png', {{ type: 'image/png' }}));
      return !!(await m.api('POST', '/api/images/descriptions', form)).id; }})()""")
    line = "document.querySelector('#photo-orphan')"
    live.gw.on["/slot/images/descriptions"] = held
    try:
        r = browser.drive(live.url + "/", [*photo_screen(login), elsewhere,
            ("type", "#photo-prompt", "закат"), ("click", "#photo-go"),
            ("wait", f"{line}.querySelector('#photo-orphan-cancel')"),
            ("eval", "shown", f"[{line}.textContent, document.querySelector('#photo-go').disabled]"),
            ("click", "#photo-orphan-cancel"),
            ("wait", f"!{line}.textContent && !document.querySelector('#photo-go').disabled"),
            ("eval", "error", "document.querySelector('#photo-error').textContent")], timeout=20000)
    finally:
        live.gw.on.pop("/slot/images/descriptions", None)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["started"] is True and v["shown"][1] is True
    assert v["shown"][0].startswith("Идёт описание фото, начатое раньше") and v["error"] == ""
    assert any(s.endswith("/cancel") for s in r["sent"])
    assert not [p for p in problems(r) if not ("status of 409" in p and p.endswith("/api/images)"))], problems(r)


def test_photo_reopens_a_description_after_the_reload(browser, live, monkeypatch):
    """Описание, начатое до перезагрузки (PWA выгружена): в «В работе» — «Описание фото» с «Отменить»; после
    перезагрузки «Фото» само снова открывает окно «Описать», готовый текст — в нём, «В поле промпта» — как обычно."""
    import images
    login = "descreload"
    live.add_user(login)
    asked, real = [0], images.text_job

    def counted(user_id):
        asked[0] += 1
        return real(user_id)

    async def held(request):
        """Описание «идёт», пока раздел после перезагрузки не спросит своё задание (предел — 20 с)."""
        before, deadline = asked[0], time.monotonic() + 20
        while time.monotonic() < deadline and asked[0] == before:
            await asyncio.sleep(0.01)
        return await live.gw.builtin(request)

    monkeypatch.setattr(images, "text_job", counted)
    saved, d0, g0 = live.gw.description_reply, len(live.gw.descriptions), len(live.gw.generations)
    live.gw.description_reply = {"choices": [{"message": {"content": "a red boat"}, "finish_reason": "stop"}]}
    live.gw.on["/slot/images/descriptions"] = held
    started = ("eval", "started", f"""(async () => {{ const m = {API}; const form = new FormData();
      form.append('image', new File([Uint8Array.from(atob('{base64.b64encode(png_of(8, 8, "red")).decode()}'),
        c => c.charCodeAt(0))], 's.png', {{ type: 'image/png' }}));
      return !!(await m.api('POST', '/api/images/descriptions', form)).id; }})()""")
    try:
        r = browser.drive(live.url + "/", [*photo_screen(login), started,
            ("click", "#jobs"), ("wait", "document.querySelector('#jobs-running .jobs-cancel')"),
            ("eval", "rows", JOBS_ROWS.replace("{list}", "#jobs-running")),
            ("press", "Escape"), ("wait", "!" + is_open("#jobs-panel")),
            *reload_page(), ("wait", is_open("#describe-dialog")),
            ("eval", "preview", "document.querySelector('#describe-photo').hidden"),
            ("wait", "document.querySelector('#describe-text')?.value === 'a red boat'"),
            ("click", "#describe-to-field"), ("wait", f"!{is_open('#describe-dialog')}"),
            ("eval", "placed", "[document.querySelector('#photo-prompt').value, document.querySelector('#photo-go').disabled]")],
            width=390, height=900, mobile=True, timeout=20000)
    finally:
        live.gw.on.pop("/slot/images/descriptions", None)
        live.gw.description_reply = saved
    assert not r.get("failed"), r
    v = r["values"]
    assert v["started"] is True and v["rows"] == [["photo", "Описание фото", False, "running"]]
    assert v["preview"] is True and v["placed"] == ["a red boat", False]       # фото с устройства — без превью
    assert len(live.gw.descriptions) == d0 + 1 and len(live.gw.generations) == g0
    assert not problems(r), problems(r)


def test_photo_reopens_a_translation_after_the_reload(browser, live, monkeypatch):
    """Перевод промпта, начатый до перезагрузки: «EN» снова с часами (и при пустом поле), перевод встаёт в поле,
    «Вернуть оригинал» — как после обычного перевода."""
    import images
    login = "trreload"
    live.add_user(login)
    asked, real = [0], images.text_job

    def counted(user_id):
        asked[0] += 1
        return real(user_id)

    async def held(request):
        before, deadline = asked[0], time.monotonic() + 20
        while time.monotonic() < deadline and asked[0] == before:
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.5)                                  # «EN · 0:00» успевают увидеть
        return await live.gw.builtin(request)

    monkeypatch.setattr(images, "text_job", counted)
    saved = live.gw.description_reply
    live.gw.description_reply = {"choices": [{"message": {"content": "a cat"}, "finish_reason": "stop"}]}
    live.gw.on["/slot/images/descriptions"] = held
    started = ("eval", "started", f"""(async () => !!(await {API}.api('POST', '/api/images/translations',
      {{ prompt: 'кошка' }})).id)()""")
    chip = "document.querySelector('#photo-translate')"
    try:
        r = browser.drive(live.url + "/", [*photo_screen(login), started, *reload_page(),
            ("wait", f"{chip}.textContent.startsWith('EN · ') && !{chip}.hidden"),
            ("eval", "busy", "document.querySelector('#photo-go').disabled"),
            ("wait", "document.querySelector('#photo-prompt').value === 'a cat'"),
            ("wait", f"{chip}.textContent === 'EN' && !document.querySelector('#photo-go').disabled"),
            ("eval", "undo", "!document.querySelector('#photo-translate-undo').hidden")], timeout=20000)
    finally:
        live.gw.on.pop("/slot/images/descriptions", None)
        live.gw.description_reply = saved
    assert not r.get("failed"), r
    assert r["values"]["started"] is True and r["values"]["busy"] is True and r["values"]["undo"] is True
    assert any(s.startswith("DELETE /api/images/translations/") for s in r["sent"])
    assert not problems(r), problems(r)


@pytest.mark.parametrize("created", [True, False])
def test_photo_description_is_cancelled_when_the_section_goes_away(browser, live, created):
    """Ушли из раздела («Назад» браузера) при открытом «Описать»: удалённое окно события close не шлёт,
    а задание gemma-abl всё равно отменено — и созданное (created), и то, чьё создание ещё шло; часы окна
    остановлены."""
    import images
    login = f"descgone{int(created)}"
    live.add_user(login)

    async def held(request):
        """Описание «идёт», пока задание не отменят (предел — 20 с)."""
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and not any(j.state == "cancelling" for j in images.JOBS.values()):
            await asyncio.sleep(0.01)
        return await live.gw.builtin(request)

    #: отмены и опросы окна; ответ на создание — через 500 мс, если уйти надо раньше него
    spy = f"""(() => {{ const real = window.fetch; window.cancels = []; window.polls = 0;
      window.fetch = (url, opts = {{}}) => {{ const u = String(url);
        if (opts.method === 'POST' && u.endsWith('/cancel')) window.cancels.push(u);
        if (opts.method === 'GET' && u.startsWith('/api/images/descriptions/')) window.polls += 1;
        const p = real(url, opts);
        return {'false' if created else 'true'} && opts.method === 'POST' && u === '/api/images/descriptions'
          ? p.then(r => new Promise(res => setTimeout(() => res(r), 500))) : p; }};
      return true; }})()"""
    leave = [("wait", "window.polls >= 1")] if created else []
    live.gw.on["/slot/images/descriptions"] = held
    try:
        r = browser.drive(live.url + "/", [*photo_screen(login), ("eval", "spy", spy),
            put_file("#describe-file", png_of(64, 48, "blue"), "source.png"), ("wait", is_open("#describe-dialog")),
            ("eval", "st", "!!(window.st = document.querySelector('#describe-status'))"), *leave,
            *go("chat"), ("wait", "document.querySelector('#composer')"),
            ("wait", "window.cancels.length === 1"), ("wait", "window.st.hidden"),
            ("eval", "polls", "window.polls"),
            ("eval", "after", "new Promise(r => setTimeout(() => r(window.polls), 2000))")], timeout=20000)
    finally:
        live.gw.on.pop("/slot/images/descriptions", None)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["after"] == v["polls"] and (v["polls"] >= 1) == created     # после ухода окно не опрашивает
    assert not problems(r), problems(r)


def test_photo_feed_survives_reload_with_a_running_job(browser, live):
    import images
    login = "runner"
    live.add_user(login)

    async def held(request):
        """Генерация «долгого заката» «идёт», пока задание не отменят (предел — 30 с)."""
        deadline = time.monotonic() + 30
        while (json.loads(request.content)["prompt"] == "долгий закат" and time.monotonic() < deadline
               and not any(j.state == "cancelling" for j in images.JOBS.values())):
            await asyncio.sleep(0.01)
        return await live.gw.builtin(request)

    running = "#photo-feed .photo-card[data-state=working]"
    #: кнопки просмотра, начинающие задание, и «Описать фото с устройства…»: закрыты ли
    starts = ("[...document.querySelectorAll('#viewer .act-edit, #viewer .act-repeat, #viewer .act-describe,"
              " #describe-file')].map(b => b.disabled).concat(document.querySelector('#viewer .act-animate').disabled)")
    live.gw.on["/slot/images/generations"] = held
    try:
        r = browser.drive(live.url + "/", [*photo_screen(login, cards=1), ("wait", done_cards(1)),
            ("type", "#photo-prompt", "долгий закат"), ("click", "#photo-go"),
            ("wait", f"document.querySelector('{running} .card-cancel')"),
            ("eval", "goBusy", "document.querySelector('#photo-go').disabled"),
            ("click", NEWEST_DONE), ("wait", is_open("#viewer")),
            ("eval", "startsBusy", starts),
            ("press", "Escape"), ("wait", "!document.querySelector('#viewer')"),
            ("idle",),
            ("eval", "reload", "location.reload()"),
            ("wait", f"performance.getEntriesByType('navigation')[0].type === 'reload' && {READY}"),
            ("wait", f"document.querySelector('{running} .card-cancel')"),
            ("wait", f"/Генерирую · \\d+:\\d\\d/.test(document.querySelector('{running}').textContent)"),
            ("eval", "goBusyAfter", "document.querySelector('#photo-go').disabled"),
            ("click", f"{running} .card-cancel"),
            ("wait", "document.querySelector('#photo-feed .photo-card[data-state=cancelled]')"),
            ("eval", "final", "document.querySelector('#photo-feed .photo-card').textContent"),
            ("eval", "goFree", "!document.querySelector('#photo-go').disabled"),
            ("click", NEWEST_DONE), ("wait", is_open("#viewer")),
            ("eval", "startsFree", starts)], timeout=20000)
    finally:
        live.gw.on.pop("/slot/images/generations", None)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["goBusy"] and v["goBusyAfter"] and v["goFree"]
    # B1-M2: пока идёт своё задание, просмотр не начинает второе; «Оживить» — раздел видео, открыт
    assert v["startsBusy"] == [True, True, True, True, False] and v["startsFree"] == [False] * 5
    assert "Отменено" in v["final"]
    assert any(s.endswith("/cancel") for s in r["sent"])
    assert not problems(r), problems(r)


@pytest.mark.parametrize("width", [320, 1280])
def test_failed_photo_repeats_from_its_tile_and_row(browser, live, width):
    """У неудачной картинки «Повторить» — в плитке и строке таблицы: то же тело, что у «Повторить» просмотра;
    пока задание идёт, кнопка закрыта."""
    login = f"photoretry{width}"
    live.add_user(login, views={"photo": "tiles"})        # сначала плитка, потом таблица
    calls = []

    async def flaky(request):
        calls.append(1)
        if len(calls) in (1, 2):                   # первая картинка и первый повтор — сбой шлюза
            return httpx.Response(500, json={"error": {"message": "сбой"}})
        return await live.gw.builtin(request)

    failed = "#photo-feed .photo-card[data-state=error]"
    live.gw.on["/slot/images/generations"] = flaky
    try:
        r = browser.drive(live.url + "/", [*photo_screen(login), ("eval", "spy", SPY),
            ("type", "#photo-prompt", "упрямый кот"), ("click", "#photo-go"),
            ("wait", f"document.querySelector('{failed} .card-repeat') && !document.querySelector('#photo-go').disabled"),
            ("eval", "tileFits", NO_OVERFLOW),
            ("click", f"{failed} .card-repeat"),
            ("eval", "busy", f"document.querySelector('{failed} .card-repeat').disabled"),
            ("wait", f"document.querySelectorAll('{failed}').length === 2 && !document.querySelector('#photo-go').disabled"),
            ("click", "#photo-view"), ("click", "#photo-view-table"),
            ("wait", f"document.querySelector('#photo-feed').dataset.view === 'table' && document.querySelector('{failed} .cell-act .card-repeat')"),
            ("eval", "rowActs", f"[...document.querySelector('{failed} .cell-act').children].map(b => b.textContent)"),
            ("eval", "rowFits", NO_OVERFLOW),
            ("click", f"{failed} .cell-act .card-repeat"), ("wait", done_cards(1)),
            ("eval", "sent", "window.sentForms")], width=width, mobile=width == 320, timeout=20000)
    finally:
        live.gw.on.pop("/slot/images/generations", None)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["tileFits"] and v["rowFits"] and v["busy"] is True
    assert v["rowActs"] == ["Повторить", "Удалить"]
    first, *repeats = v["sent"]
    assert first["form"]["prompt"] == "упрямый кот" and len(repeats) == 2
    assert all(s["path"] == "/api/images" and s["form"]["prompt"] == "упрямый кот"
               and s["form"]["model"] == first["form"]["model"] for s in repeats)
    assert not problems(r), problems(r)


def test_editor_strength_out_of_range_is_refused_in_words(browser, live):
    """B1-M9: сила перерисовки вне 0.05–1 — отказ словами в окне, запрос не уходит."""
    login = "strength"
    live.add_user(login)
    edit_error = "document.querySelector('#edit-error').textContent"
    r = browser.drive(live.url + "/", [*photo_screen(login, cards=1), ("wait", done_cards(1)),
        ("click", NEWEST_DONE), ("wait", is_open("#viewer")),
        *viewer_details(390), ("click", "#viewer .act-edit"), ("wait", is_open("#editor")),
        ("type", "#edit-prompt", "make it blue"),
        set_value("#edit-strength", "5"), ("click", "#edit-submit"),
        ("wait", f"{edit_error}.length > 0"), ("eval", "high", edit_error),
        set_value("#edit-strength", "0"), ("click", "#edit-submit"),
        ("eval", "low", f"{is_open('#editor')} && {edit_error}"),
        set_value("#edit-strength", "0.5"), ("click", "#edit-submit"),
        ("wait", f"!{is_open('#editor')} && {done_cards(2)}")], width=390, height=900, mobile=True)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["high"] == v["low"] == "Сила перерисовки — число от 0.05 до 1"
    posts = [s for s in r["sent"] if s == "POST /api/images"]
    assert len(posts) == 2                       # картинка ленты и последняя, верная попытка правки
    assert not problems(r), problems(r)


def test_photo_cancel_during_a_poll_keeps_one_poll_chain(browser, live):
    """B1-M3: «Отменить», пока опрос задания в пути, не заводит второй цепочки опросов."""
    import images
    login = "onechain"
    live.add_user(login)

    async def held(request):
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and not any(j.state == "cancelling" for j in images.JOBS.values()):
            await asyncio.sleep(0.01)
        await asyncio.sleep(3)                       # «Отменяю» держится: несколько опросов подряд
        return await live.gw.builtin(request)

    running = "#photo-feed .photo-card[data-state=working]"
    live.gw.on["/slot/images/generations"] = held
    try:
        r = browser.drive(live.url + "/", [*photo_screen(login), ("eval", "spy", SLOW_POLLS),
            ("type", "#photo-prompt", "долгий рассвет"), ("click", "#photo-go"),
            ("wait", f"document.querySelector('{running} .card-cancel') && window.polls.now === 1"),
            ("click", f"{running} .card-cancel"),
            ("wait", "document.querySelector('#photo-feed .photo-card[data-state=cancelled]')"),
            ("eval", "polls", "window.polls.max")], timeout=20000)
    finally:
        live.gw.on.pop("/slot/images/generations", None)
    assert not r.get("failed"), r
    assert r["values"]["polls"] == 1
    assert not problems(r), problems(r)


def test_photo_layout_fits_390(browser, live):
    login = "narrow"
    live.add_user(login, views={"photo": "tiles"})       # сетка плиток, не вид по умолчанию
    grid = "document.querySelector('#photo-feed .feed-grid')"
    inside = """(sel) => [...document.querySelectorAll(sel)].every(e => { const b = e.getBoundingClientRect();
      return b.width === 0 || (b.left >= 0 && b.right <= innerWidth); })"""
    r = browser.drive(live.url + "/", [*photo_screen(login, cards=3), ("wait", done_cards(3)),
        ("eval", "overflow", f"!({NO_OVERFLOW}) || document.querySelector('#view').scrollWidth"
                             " > document.querySelector('#view').clientWidth"),
        ("eval", "cols", f"getComputedStyle({grid}).gridTemplateColumns.split(' ').length"),
        ("eval", "day", "document.querySelector('#photo-feed .feed-day-title').textContent"),
        ("eval", "aboveTabs", "document.querySelector('#photo-composer').getBoundingClientRect().bottom"
                              " <= document.querySelector('#rail').getBoundingClientRect().top"),
        ("eval", "chips", f"({inside})('#photo-composer .chip, #photo-go')"),
        ("click", "#chip-size"), ("wait", "document.querySelector('#chip-size-menu').matches(':popover-open')"),
        ("eval", "sizeMenu", f"({inside})('#chip-size-menu .menu-option')"),
        ("eval", "sizes", "[...document.querySelectorAll('#chip-size-menu .menu-option')].map(e => e.textContent)"),
        ("click", "#chip-size-menu [data-value=landscape]"),
        ("eval", "sizeChip", "document.querySelector('#chip-size').textContent"),
        ("click", NEWEST_DONE), ("wait", is_open("#viewer")),
        ("eval", "viewer", f"({inside})('#viewer button, #viewer a') && {NO_OVERFLOW}"),
        ("eval", "actions", "[...document.querySelectorAll('#viewer [class*=act-]')].map(e => e.textContent)"),
        ("press", "Escape"), ("wait", "!document.querySelector('#viewer')")], width=390, mobile=True)
    assert not r.get("failed"), r
    v = r["values"]
    assert not v["overflow"] and v["cols"] == 2 and v["day"] == "Сегодня" and v["aboveTabs"]
    assert v["chips"] and v["sizeMenu"] and v["viewer"]
    assert v["sizes"] == ["Портрет 832×1216", "Квадрат 1024×1024", "Альбом 1216×832"]
    assert "Альбом" in v["sizeChip"]
    assert v["actions"] == ["Изменить", "Взять за основу", "Создать видео", "Повторить с тем же seed", "Ещё варианты", "Описать",
                            "Улучшить фото", "В поле", "Скачать", "Поделиться", "Удалить"]
    assert not problems(r), problems(r)


def test_photo_viewer_actions_and_release_for_the_admin(browser, live):
    login = "boss"
    live.add_user(login, is_admin=True, views={"photo": "tiles"})
    g0, rel0 = len(live.gw.generations), len(live.gw.releases)
    grid = "document.querySelector('#photo-feed .feed-grid')"
    cards = "document.querySelectorAll('#photo-feed .photo-card').length"
    r = browser.drive(live.url + "/", [*photo_screen(login, cards=2), ("wait", done_cards(2)),
        ("eval", "cols", f"getComputedStyle({grid}).gridTemplateColumns.split(' ').length"),
        ("eval", "caption", "document.querySelector('#photo-feed .photo-card .card-cap').textContent"),
        ("click", "#photo-menu-toggle"), ("click", "#photo-release"),
        ("wait", "document.querySelector('#photo-status').textContent.length > 0"),
        ("eval", "released", "document.querySelector('#photo-status').textContent"),
        # «Скачать», «Повторить с тем же seed»
        ("click", NEWEST_DONE), ("wait", is_open("#viewer")), ("eval", "spy", CLICKS),
        ("click", "#viewer .act-download"), ("wait", "window.clicked.length === 1"),
        ("eval", "download", "window.clicked[0]"),
        ("wait", "document.querySelector('#viewer .chain-step')"),          # цепочку просмотр догружает
        ("eval", "meta", "document.querySelector('#viewer .chain-step:last-child .chain-meta').textContent"),
        ("click", "#viewer .act-repeat"),
        ("wait", f"!document.querySelector('#viewer') && {done_cards(3)}"),
        # «Удалить» — через окно подтверждения
        ("click", NEWEST_DONE), ("wait", is_open("#viewer")),
        ("click", "#viewer .act-delete"), ("wait", is_open("#photo-delete-dialog")),
        ("click", "#photo-delete-confirm"),
        ("wait", f"!document.querySelector('#viewer') && {cards} === 2"),
        # «Оживить» — в раздел видео с картинкой
        ("click", NEWEST_DONE), ("wait", is_open("#viewer")),
        ("click", "#viewer .act-animate"),
        # адрес меняется сразу, а рельс — в render по hashchange, позже: ждать обоих
        ("wait", "location.hash === '#/video' && document.querySelector('#video-photo-prompt')?.value === 'кот 1'"
                 " && document.querySelector('#rail a[aria-current=page]')?.dataset.section === 'generation'"),
        ("eval", "hash", "location.hash"),
        ("eval", "current", "document.querySelector('#rail a[aria-current=page]').dataset.section"),
        ("eval", "items", f"(async () => (await {API}.api('GET', '/api/images')).items"
                          ".map(i => [i.prompt, i.seed, i.size, i.media_id]))()")])
    assert not r.get("failed"), r
    v = r["values"]
    assert v["cols"] == 6 and v["caption"] == "SNOFS Krea 2"
    # слот ocr отпускается той же кнопкой (ocr.release_now), когда распознавание не идёт
    assert v["released"] == ("SNOFS Krea 2 — освобождена; FLUX — освобождена; Gemma — освобождена;"
                             " HunyuanOCR — освобождена")
    # две картинки ленты и повтор (SNOFS Krea 2) — release FLUX до запроса; кнопка — три модели и слот ocr
    snofs, flux = MODEL_IDS["snofs"], MODEL_IDS["flux"]
    # None — release слота ocr (`/pages/ocr-release` без модели)
    assert [m for m, _ in live.gw.releases[rel0:]] == [flux, flux, snofs, flux, "gemma4-abl", None, flux]
    newest = v["items"][0]
    assert [i[:3] for i in v["items"]] == [["кот 1", 101, "1024x1024"], ["кот 0", 100, "832x1216"]]
    assert v["download"][0].endswith("?download=1") and v["download"][1] and "seed 101" in v["meta"]
    repeat = live.gw.generations[g0 + 2:]
    assert len(repeat) == 1 and repeat[0][0]["seed"] == 101 and repeat[0][0]["prompt"] == "кот 1"
    assert repeat[0][0]["size"] == "1024x1024" and repeat[0][0]["model"] == MODEL_IDS["snofs"]
    assert any(s.startswith("DELETE /api/images/") for s in r["sent"])
    assert v["hash"] == "#/video" and v["current"] == "generation"
    assert not problems(r), problems(r)


@pytest.mark.parametrize("width", [390, 1280])
def test_preview_save_downloads_without_opening_the_viewer(browser, live, width):
    login = f"save{width}"
    live.add_user(login)
    r = browser.drive(live.url + "/", [*photo_screen(login, cards=1), ("wait", done_cards(1)), ("eval", "spy", CLICKS),
        ("eval", "visible", "getComputedStyle(document.querySelector('#photo-feed .card-save')).opacity !== '0'"
                            " || matchMedia('(hover: hover)').matches"),
        ("click", "#photo-feed .card-save"), ("wait", "window.clicked.length === 1"),
        ("eval", "clicked", "window.clicked"), ("eval", "viewer", "!!document.querySelector('#viewer')")],
        width=width, mobile=width == 390)
    assert not r.get("failed"), r
    (href, download), = r["values"]["clicked"]
    assert href.startswith("/api/media/") and href.endswith("?download=1") and download
    assert r["values"]["viewer"] is False and r["values"]["visible"]
    assert not problems(r), problems(r)


@pytest.mark.parametrize("fail_first", [False, True])
def test_preview_save_on_iphone_goes_through_the_share_sheet(browser, live, fail_first):
    login = f"ios{int(fail_first)}"
    live.add_user(login)
    steps = [*photo_screen(login, cards=1), ("wait", done_cards(1)), iphone(fail_first), ("eval", "spy", CLICKS),
             ("click", "#photo-feed .card-save")]
    if fail_first:
        steps += [("wait", is_open("#save-dialog")), ("click", "#save-again"), ("wait", "!document.querySelector('#save-dialog')")]
    r = browser.drive(live.url + "/", [*steps, ("wait", "window.shared.length === 1"),
        ("eval", "shared", "window.shared"), ("eval", "clicked", "window.clicked.length")], width=390, mobile=True)
    assert not r.get("failed"), r
    assert r["values"]["shared"] == [[[".png", "image/png", True]]] and r["values"]["clicked"] == 0
    assert not problems(r), problems(r)


@pytest.mark.parametrize("header", [True, False])
def test_too_big_for_the_phone_is_downloaded_not_shared(browser, live, header):
    login = f"iosbig{int(header)}"
    live.add_user(login)
    r = browser.drive(live.url + "/", [*photo_screen(login, cards=1), ("wait", done_cards(1)), iphone(),
        media_of_size(200 if header else 101, header),
        ("eval", "spy", CLICKS), ("click", "#photo-feed .card-save"), ("wait", "window.clicked.length === 1"),
        ("eval", "shared", "window.shared.length"), ("eval", "href", "window.clicked[0][0]")], width=390, mobile=True)
    assert not r.get("failed"), r
    assert r["values"]["big"] is None                      # Response из Blob заголовка не несёт
    assert r["values"]["shared"] == 0 and r["values"]["href"].endswith("?download=1")


def test_viewer_shows_the_chain_and_opens_a_step(browser, live):
    login = "chainer"
    live.add_user(login)
    make_chain = ("eval", "chain", f"""(async () => {{ const m = {API};
      const wait = async (id) => {{ for (let t = 0; t < 200; t++) {{ const i = await m.api('GET', '/api/images/' + id);
        if (i.state === 'done') return i; await new Promise(r => setTimeout(r, 30)); }} }};
      const gen = await wait((await m.api('POST', '/api/images', {{ prompt: 'кот', size: 'square', seed: 5 }})).id);
      await wait((await m.api('POST', '/api/images', {{ prompt: 'ярче', size: 'original', model: 'flux',
        source_media_id: gen.media_id }})).id); return true; }})()""")
    steps = "[...document.querySelectorAll('#viewer .chain-step')]"
    r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), add_gateway(), make_chain, *go("photo"),
        ("wait", FEED_READY), ("wait", done_cards(2)),
        ("click", NEWEST_DONE), ("wait", is_open("#viewer")), ("wait", f"{steps}.length === 2"),
        ("eval", "prompts", f"{steps}.map(s => s.querySelector('.chain-prompt').textContent)"),
        ("eval", "now", f"{steps}.map(s => s.getAttribute('aria-current'))"),
        ("eval", "meta", f"{steps}[0].querySelector('.chain-meta').textContent"),
        ("click", "#viewer .chain-step:first-child .chain-open"),
        ("wait", "document.querySelectorAll('#viewer .chain-step').length === 1")])
    assert not r.get("failed"), r
    v = r["values"]
    assert v["prompts"] == ["кот", "ярче"] and v["now"] == [None, "true"]
    assert v["meta"].startswith("1. Генерация · SNOFS Krea 2 · 1024×1024 · seed 5")
    assert not problems(r), problems(r)


def test_photo_repeat_of_a_brush_edit_keeps_its_mask(browser, live):
    """B1-M1: «Повторить» правки кистью шлёт её маску — меняется снова только выделенное."""
    login = "remask"
    live.add_user(login)
    e0 = len(live.gw.edits)
    r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), add_gateway(), make_images(1),
        ("eval", "edit", BRUSH_EDIT), *go("photo"), ("wait", FEED_READY), ("wait", done_cards(2)),
        ("eval", "spy", SPY),
        ("click", NEWEST_DONE), ("wait", is_open("#viewer")), ("click", "#viewer .act-repeat"),
        ("wait", f"!document.querySelector('#viewer') && {done_cards(3)}"),
        ("eval", "forms", "window.sentForms"),
        ("eval", "masks", f"(async () => (await {API}.api('GET', '/api/images')).items.map(i => i.mask_media_id))()")])
    assert not r.get("failed"), r
    v = r["values"]
    source, mask = v["edit"]
    assert mask and v["masks"] == [mask, mask, None]
    (sent,) = v["forms"]
    assert sent["path"] == "/api/images" and sent["form"]["mask_media_id"] == mask
    assert sent["form"]["source_media_id"] == source and sent["form"]["size"] == "original"
    edits = live.gw.edits[e0:]
    assert len(edits) == 2 and edits[0][1] == edits[1][1]       # тот же исходник у шлюза
    assert not problems(r), problems(r)


def test_photo_feed_module_groups_days_and_pages(browser, live):
    r = browser.drive(live.url + "/", [*signin(), ("wait", READY), ("eval", "feed", FEED_MODULE)])
    assert not r.get("failed"), r
    f = r["values"]["feed"]
    assert f["end"] == "end" and f["count"] == 25
    assert f["titles"][:2] == ["Сегодня", "Вчера"] and len(f["titles"]) == 3
    assert f["titles"][2][0].isdigit()                       # «15 октября»
    assert f["calls"] == [None, "i9", "i19", "i24"]          # три страницы и пустая — после последней записи
    assert f["after"] == {"first": "new", "updated": "i0*", "titles": ["Сегодня", f["titles"][2]], "count": 21}
    assert f["reloaded"]["count"] == 10 and f["reloaded"]["calls"] == 5
    assert not problems(r), problems(r)


@pytest.mark.parametrize("width", [320, 390, 1280])
def test_rail_labels_fit_their_tabs(browser, live, width):
    """Все разделы — в порядке реестра (sections-meta.js); на телефоне — основные и «Ещё», подписи целиком, страница
    без горизонтальной прокрутки. У верхнего ряда действий раздела остаётся место под пять служебных значков."""
    fits = """[...document.querySelectorAll('#rail .tab > span:last-child, #mobile-more-label')]
      .filter(s => s.getBoundingClientRect().width).map(s => {
      const b = s.getBoundingClientRect(); return [s.textContent, b.left >= 0 && b.right <= innerWidth,
      s.scrollWidth <= s.clientWidth]; })"""
    spacing = """(() => {
      const boxes = [...document.querySelectorAll('#rail .tab, #mobile-more')]
        .map(n => n.getBoundingClientRect()).filter(b => b.width);
      const centers = boxes.map(b => b.left + b.width / 2);
      const gaps = centers.slice(1).map((x, i) => x - centers[i]);
      const labels = [...document.querySelectorAll('#rail .tab > span:last-child, #mobile-more-label')]
        .map(n => n.getBoundingClientRect()).filter(b => b.width);
      return [Math.max(...gaps) - Math.min(...gaps), labels.every((b, i) => !i || b.left >= labels[i - 1].right)];
    })()"""
    room = """(() => { const end = document.querySelector('#view .group-head-actions').getBoundingClientRect().right;
      return document.querySelector('#refresh-app').getBoundingClientRect().left - end; })()"""
    r = browser.drive(live.url + "/", [*signin(), ("wait", READY), *go("photo"),
                                       ("wait", "document.querySelector('#view .head')"),
                                       ("eval", "fits", fits), ("eval", "spacing", spacing),
                                       ("eval", "room", room), ("eval", "page", NO_OVERFLOW)],
                      width=width, mobile=width < 760)
    assert not r.get("failed"), r
    assert r["values"]["page"] is True
    labels = {name: (inside, whole) for name, inside, whole in r["values"]["fits"]}
    expected = (["Проекты", "Генерация", "Агенты", "Ещё"] if width < 760 else
                ["Проекты", "Генерация", "Распознавание", "Медиа", "Перевод", "Очистка", "Open WebUI", "Агенты"])
    assert [name for name, _, _ in r["values"]["fits"]] == expected
    assert all(inside and whole for inside, whole in labels.values()), labels
    if width < 760:
        assert r["values"]["spacing"][0] < 1 and r["values"]["spacing"][1], r["values"]["spacing"]
        assert 0 <= r["values"]["room"] <= 16, r["values"]["room"]


@pytest.mark.parametrize("width", [390, 1280])
def test_photo_views_preview_tiles_and_table_are_kept(browser, live, width):
    login = f"views{width}"
    live.add_user(login)
    card = "#photo-feed .photo-card"
    rows = (f"[...document.querySelectorAll('{card}')].map(r => [r.querySelector('.cell-prompt').textContent,"
            " ...[...r.querySelectorAll('.cell-meta > span')].map(s => s.textContent)])")
    # заголовок «Промпт» — над промптами строк
    aligned = (f"Math.abs(document.querySelectorAll('#photo-feed .feed-head span')[1].getBoundingClientRect().left"
               f" - document.querySelector('{card} .cell-prompt').getBoundingClientRect().left) < 1")
    newest = (f"(() => {{ const c = document.querySelector('{card}'); const o = c.querySelector('.card-open').getBoundingClientRect();"
              " return [c.querySelector('.card-prompt').textContent, c.querySelector('.card-meta').textContent,"
              " c.querySelector('img').getAttribute('srcset'), o.width / o.height]; })()")
    r = browser.drive(live.url + "/", [*photo_screen(login, cards=3), ("wait", done_cards(3)),
        ("eval", "defaultView", "document.querySelector('#photo-feed').dataset.view"),
        ("click", "#photo-view"), ("click", "#photo-view-tiles"),
        ("eval", "pressed", "[...document.querySelectorAll('#view .view-menu [aria-checked=true]')].map(b => b.id)"),
        ("eval", "tiles", grid_cols("#photo-feed")),
        ("click", "#photo-view"), ("click", "#photo-view-table"),
        ("wait", "document.querySelector('#photo-feed').dataset.view === 'table' && document.querySelector('#photo-feed .cell-prompt')"),
        ("eval", "head", "getComputedStyle(document.querySelector('#photo-feed .feed-head')).display"),
        ("eval", "rows", rows),
        ("eval", "aligned", f"{width} < 760 || {aligned}"),
        ("eval", "tableFits", f"{NO_OVERFLOW} && document.querySelector('#photo-feed').scrollWidth <= document.querySelector('#photo-feed').clientWidth"),
        ("click", f"{card} .cell-prompt"), ("wait", is_open("#viewer")), ("wait", "document.querySelector('#viewer .chain-step')"),
        ("press", "Escape"), ("wait", "!document.querySelector('#viewer')"),
        ("click", "#photo-view"), ("click", "#photo-view-preview"), ("wait", "document.querySelector('#photo-feed .card-info')"),
        ("eval", "previewCols", grid_cols("#photo-feed")),
        ("eval", "newest", newest),
        ("idle",), ("eval", "reload", "location.reload()"),
        ("wait", f"performance.getEntriesByType('navigation')[0].type === 'reload' && {READY} && {FEED_READY}"),
        ("eval", "kept", "fetch('/api/me').then(r => r.json()).then(m => [document.querySelector('#photo-feed').dataset.view,"
                         " m.views.photo, document.querySelector('#photo-view-preview').getAttribute('aria-checked')])")],
        width=width, mobile=width == 390)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["defaultView"] == "table"
    assert v["pressed"] == ["photo-view-tiles"] and v["tiles"] == (6 if width == 1280 else 2)
    assert v["head"] == ("grid" if width == 1280 else "none") and v["aligned"] and v["tableFits"]
    assert [row[0] for row in v["rows"]] == ["кот 2", "кот 1", "кот 0"]
    prompt, model, size, seed, when = v["rows"][0]
    assert (model, size, seed) == ("SNOFS Krea 2", "1216×832", "seed 102") and re.fullmatch(r"\d\d:\d\d", when)
    assert (v["previewCols"] == 1) if width == 390 else (v["previewCols"] >= 3)
    text, meta, srcset, ratio = v["newest"]
    assert text == "кот 2" and meta.startswith("SNOFS Krea 2 · 1216×832 · seed 102 · ")
    assert re.fullmatch(r"/api/media/\w+\?thumb=1 384w, /api/media/\w+ 1216w", srcset)
    assert abs(ratio - 1216 / 832) < 0.02                       # картинка целиком, без обрезки
    assert v["kept"] == ["preview", "preview", "true"]
    assert not problems(r), problems(r)


@pytest.mark.parametrize("width", [320, 390, 1280])
def test_views_menu_closes_by_choice_escape_and_outside(browser, live, width):
    """Вид ленты — одна кнопка со значком текущего вида: меню из трёх пунктов (внутри окна и на телефоне)
    закрывается выбором, Escape (фокус — на кнопку) и нажатием вне."""
    login = f"vmenu{width}"
    live.add_user(login)
    menu = "document.querySelector('#photo-view + .view-menu')"
    state = (f"[!{menu}.matches(':popover-open'), document.querySelector('#photo-view').getAttribute('aria-expanded'),"
             " document.activeElement.id]")
    # значок кнопки — тот же, что у пункта вида
    shows = "document.querySelector('#photo-view svg').innerHTML === document.querySelector('#photo-view-{0} svg').innerHTML"
    r = browser.drive(live.url + "/", [*photo_screen(login),
        ("eval", "button", f"[!{menu}.matches(':popover-open'), document.querySelector('#photo-view').getAttribute('aria-haspopup'),"
                           f" {shows.format('table')}]"),
        ("click", "#photo-view"), ("wait", f"{menu}.matches(':popover-open')"),
        ("eval", "items", f"[...{menu}.children].map(b => [b.id, b.getAttribute('role'), b.getAttribute('aria-checked'),"
                          " b.textContent.trim(), !!b.querySelector('svg')])"),
        ("eval", "inside", f"(() => {{ const b = {menu}.getBoundingClientRect();"
                           f" return b.left >= 0 && b.right <= innerWidth && b.bottom <= innerHeight && {NO_OVERFLOW}; }})()"),
        ("click", "#photo-view-tiles"), ("wait", "document.querySelector('#photo-feed').dataset.view === 'tiles'"),
        ("eval", "chosen", state), ("eval", "shows", shows.format("tiles")),
        ("click", "#photo-view"), ("wait", f"{menu}.matches(':popover-open')"), ("press", "Escape"),
        ("eval", "escaped", state),
        ("click", "#photo-view"), ("wait", f"{menu}.matches(':popover-open')"), ("click", "#photo-feed"),
        ("eval", "outside", state)],
        width=width, mobile=width < 760)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["button"] == [True, "menu", True]
    assert v["items"] == [["photo-view-preview", "menuitemradio", "false", "Превью", True],
                          ["photo-view-tiles", "menuitemradio", "false", "Плитка", True],
                          ["photo-view-table", "menuitemradio", "true", "Таблица", True]]
    assert v["inside"] and v["shows"]
    assert v["chosen"] == [True, "false", "photo-view"]
    assert v["escaped"] == [True, "false", "photo-view"]
    assert v["outside"][:2] == [True, "false"]
    assert not problems(r), problems(r)


@pytest.mark.parametrize("width", [320, 390, 1280])
def test_photo_selection_deletes_the_picked_and_keeps_the_rest(browser, live, width):
    """Режим выделения: меню вида внутри окна и на 320 px, где кнопка вида уходит в начало второй строки шапки."""
    login = f"sel{width}"
    live.add_user(login)
    # все три пункта меню вида — в окне и нажимаются (elementFromPoint — сам пункт)
    menu_in = """[...document.querySelectorAll('#photo-view-menu .view-option')].map(e => { const b = e.getBoundingClientRect();
      return b.left >= 0 && b.right <= innerWidth && e.contains(document.elementFromPoint(b.left + b.width / 2, b.top + b.height / 2)); })"""
    r = browser.drive(live.url + "/", [*photo_screen(login, cards=4), ("wait", done_cards(4)),
        ("eval", "all", ids()),
        ("click", "#photo-select"), ("wait", selecting()),
        ("click", nth(1)), ("click", nth(3)),
        ("eval", "viewer", "!!document.querySelector('#viewer')"),
        ("eval", "count", text_of("#photo-select-count")),
        ("eval", "picked", picked()),
        ("click", "#photo-view"), ("wait", "document.querySelector('#photo-view-menu').matches(':popover-open')"),
        ("eval", "menuIn", menu_in), ("click", "#photo-view-table"),
        ("wait", "document.querySelector('#photo-feed').dataset.view === 'table'"),
        ("eval", "pickedTable", picked()),
        ("eval", "fits", NO_OVERFLOW),
        ("eval", "bar", "getComputedStyle(document.querySelector('.photo .select-bar')).display !== 'none'"
                        " && getComputedStyle(document.querySelector('#photo-composer')).display === 'none'"),
        ("eval", "inHead", "!!document.querySelector('.photo .head #photo-select-delete')"),
        ("click", "#photo-view"), ("click", "#photo-view-tiles"),
        ("wait", "document.querySelector('#photo-feed').dataset.view === 'tiles'"),
        ("eval", "pickedTiles", picked()),
        ("click", "#photo-select-delete"), ("wait", is_open("#photo-select-delete-dialog")),
        ("eval", "title", text_of("#photo-select-delete-dialog h2")),
        ("click", "#photo-select-delete-confirm"),
        ("wait", f"document.querySelectorAll('{PHOTO_CARD}').length === 2 && !{selecting()}"),
        ("eval", "left", ids()), ("eval", "server", SERVER_IMAGES)],
        width=width, mobile=width < 760)
    assert not r.get("failed"), r
    v = r["values"]
    first, second, third, fourth = v["all"]
    assert v["viewer"] is False and v["count"] == "Выбрано 2"
    assert v["menuIn"] == [True, True, True], v["menuIn"]
    assert sorted(v["picked"]) == sorted(v["pickedTable"]) == sorted(v["pickedTiles"]) == sorted([first, third])
    assert v["title"] == "Удалить 2 картинки?"
    assert v["left"] == [second, fourth] and sorted(v["server"]) == sorted([second, fourth])
    if width < 760:
        assert v["fits"] and v["bar"] and not v["inHead"]
    else:
        assert v["inHead"]
    assert not problems(r), problems(r)


@pytest.mark.parametrize("width", [390, 1280])
def test_photo_selection_by_long_press_hover_shift_and_day(browser, live, width):
    login = f"pick{width}"
    live.add_user(login)
    steps = [*photo_screen(login, cards=4), ("wait", done_cards(4)), ("eval", "all", ids())]
    if width == 390:
        steps += [long_press(nth(3, ".card-open")), ("wait", selecting()),
                  ("eval", "viewer", "!!document.querySelector('#viewer')"), ("eval", "first", picked())]
    else:
        steps += [("click", nth(1, ".card-pick")), ("wait", selecting()),
                  ("eval", "viewer", "!!document.querySelector('#viewer')"), ("eval", "first", picked()),
                  shift_click(nth(4)), ("eval", "range", picked())]
    steps += [("click", "#photo-feed .day-pick"), ("eval", "day1", picked()),
              ("click", "#photo-feed .day-pick"), ("eval", "day2", picked()),
              ("eval", "allLabel", text_of("#photo-select-all")),
              ("click", "#photo-select-all"), ("eval", "afterAll", picked()),
              ("eval", "allLabel2", text_of("#photo-select-all")),
              ("press", "Escape"), ("wait", f"!{selecting()}"), ("eval", "cleared", picked())]
    r = browser.drive(live.url + "/", steps, width=width, mobile=width == 390)
    assert not r.get("failed"), r
    v = r["values"]
    every = v["all"]
    assert v["viewer"] is False and v["cleared"] == []
    if width == 390:                      # третья → день целиком → день снят → «Все» отмечает всё
        assert v["first"] == [every[2]]
        assert v["day1"] == every and v["day2"] == []
        assert (v["allLabel"], v["afterAll"], v["allLabel2"]) == ("Все", every, "Снять")
    else:                                 # первая → Shift до четвёртой → день снят и снова отмечен → «Снять»
        assert v["first"] == [every[0]] and v["range"] == every
        assert v["day1"] == [] and v["day2"] == every
        assert (v["allLabel"], v["afterAll"], v["allLabel2"]) == ("Снять", [], "Все")
    assert not problems(r), problems(r)


def test_photo_selection_survives_a_new_card_and_counts_gone_as_deleted(browser, live):
    live.add_user("selnew")
    gone_elsewhere = ("eval", "gone", f"""(async () => {{ const id = document.querySelector('{nth(1)}').dataset.id;
      await {API}.api('DELETE', '/api/images/' + id); return id; }})()""")
    r = browser.drive(live.url + "/", [*photo_screen("selnew", cards=3), ("wait", done_cards(3)),
        ("eval", "all", ids()),
        ("click", "#photo-select"), ("click", nth(1)), ("click", nth(2)),
        gone_elsewhere,                                          # удалена в другой вкладке
        ("type", "#photo-prompt", "новый кот"), ("click", "#photo-go"), ("wait", done_cards(4)),
        ("eval", "newest", f"(() => {{ const c = document.querySelector('{nth(1)}');"
                           " return [c.dataset.id, !!c.querySelector('.card-pick'), c.dataset.selected]; })()"),
        ("eval", "count", text_of("#photo-select-count")),
        ("click", "#photo-select-delete"), ("wait", is_open("#photo-select-delete-dialog")),
        ("eval", "title", text_of("#photo-select-delete-dialog h2")),
        ("click", "#photo-select-delete-confirm"), ("wait", f"!{selecting()}"),
        ("eval", "error", text_of("#photo-error")), ("eval", "left", ids())], width=1280)
    assert not r.get("failed"), r
    v = r["values"]
    newest, has_pick, selected = v["newest"]
    assert has_pick and selected == "false" and v["count"] == "Выбрано 2"
    assert v["title"] == "Удалить 2 картинки?" and v["error"] == ""
    assert v["left"] == [newest, v["all"][2]]
    assert not known_refusals(problems(r), 404), problems(r)   # DELETE уже удалённой — 404 gone


def test_photo_selection_escape_in_the_dialog_keeps_the_mode(browser, live):
    live.add_user("selesc")
    r = browser.drive(live.url + "/", [*photo_screen("selesc", cards=1), ("wait", done_cards(1)),
        ("click", "#photo-select"), ("click", nth(1)),
        ("click", "#photo-select-delete"), ("wait", is_open("#photo-select-delete-dialog")),
        ("press", "Escape"), ("wait", f"!{is_open('#photo-select-delete-dialog')}"),
        ("eval", "mode", selecting()), ("eval", "count", text_of("#photo-select-count"))], width=1280)
    assert not r.get("failed"), r
    assert r["values"]["mode"] is True and r["values"]["count"] == "Выбрано 1"
    assert not problems(r), problems(r)


def test_photo_selection_failure_is_told_and_keeps_the_failed_picked(browser, live):
    live.add_user("selfail")
    r = browser.drive(live.url + "/", [*photo_screen("selfail", cards=3), ("wait", done_cards(3)),
        ("eval", "all", ids()), deletes("fail"),
        ("click", "#photo-select"), ("click", "#photo-select-all"),
        ("click", "#photo-select-delete"), ("click", "#photo-select-delete-confirm"),
        ("wait", "document.querySelector('#photo-error').textContent"),
        ("eval", "error", text_of("#photo-error")), ("eval", "mode", selecting()),
        ("eval", "picked", picked()), ("eval", "left", ids())], width=1280)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["error"] == "Не удалось удалить 1 из 3: Хранилище недоступно"
    assert v["mode"] is True and v["picked"] == v["left"] == [v["all"][1]]
    assert not known_refusals(problems(r), 503), problems(r)


def test_photo_selection_cancel_stops_after_the_current_one(browser, live):
    live.add_user("selstop")
    r = browser.drive(live.url + "/", [*photo_screen("selstop", cards=3), ("wait", done_cards(3)),
        ("eval", "all", ids()), deletes("hold"),
        ("click", "#photo-select"), ("click", "#photo-select-all"),
        ("click", "#photo-select-delete"), ("click", "#photo-select-delete-confirm"),
        ("wait", "typeof window.release === 'function'"),
        ("eval", "progress", "document.querySelector('#photo-select-delete-dialog').textContent.includes('Удаляю 2 из 3')"),
        ("click", "#photo-select-delete-dialog .dialog-close"), ("wait", f"!{is_open('#photo-select-delete-dialog')}"),
        ("eval", "released", "window.release() || true"),
        ("wait", "document.querySelector('#photo-error').textContent"),
        ("eval", "error", text_of("#photo-error")), ("eval", "picked", picked()),
        ("eval", "left", ids()), ("eval", "server", SERVER_IMAGES)], width=1280)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["progress"] and v["error"] == "Удалено 2 из 3, остальные не тронуты"
    assert v["picked"] == v["left"] == v["server"] == [v["all"][2]]
    assert not problems(r), problems(r)


def test_photo_two_fingers_do_not_start_the_selection(browser, live):
    """Щипок (второй палец, затем браузер отменяет касания): таймер первого пальца не остаётся жить."""
    live.add_user("pinch")
    pinch = ("eval", "pinch", f"""(async () => {{
      const at = (sel, id, primary) => {{ const e = document.querySelector(sel); const b = e.getBoundingClientRect();
        return [e, {{ bubbles: true, cancelable: true, pointerType: 'touch', isPrimary: primary, pointerId: id,
          clientX: b.left + b.width / 2, clientY: b.top + b.height / 2 }}]; }};
      const [a, pa] = at('{nth(1, ".card-open")}', 11, true);
      const [b, pb] = at('{nth(2, ".card-open")}', 12, false);
      a.dispatchEvent(new PointerEvent('pointerdown', pa));
      b.dispatchEvent(new PointerEvent('pointerdown', pb));
      a.dispatchEvent(new PointerEvent('pointercancel', pa));
      b.dispatchEvent(new PointerEvent('pointercancel', pb));
      await new Promise(r => setTimeout(r, 700)); return true; }})()""")
    r = browser.drive(live.url + "/", [*photo_screen("pinch", cards=2), ("wait", done_cards(2)), pinch,
        ("eval", "mode", selecting()), ("eval", "picked", picked())], width=390, mobile=True)
    assert not r.get("failed"), r
    assert r["values"]["mode"] is False and r["values"]["picked"] == []
    assert not problems(r), problems(r)


@pytest.mark.parametrize("width", [390, 1280])
def test_photo_selection_downloads_one_zip(browser, live, width):
    """Компьютер и Android (не iPhone): отмеченные — одним архивом по ссылке на токен."""
    login = f"zip{width}"
    live.add_user(login)
    first_bytes = ("eval", "zip", """(async () => { const r = await fetch(window.clicked[0][0]);
      const b = new Uint8Array(await r.arrayBuffer()); return [r.headers.get('content-type'), b[0], b[1]]; })()""")
    r = browser.drive(live.url + "/", [*photo_screen(login, cards=3), ("wait", done_cards(3)),
        ("eval", "spy", CLICKS), ("eval", "archiving", ARCHIVED),
        ("click", "#photo-select"), ("click", nth(1)), ("click", nth(3)),
        ("eval", "label", text_of("#photo-select-download")),
        ("click", "#photo-select-download"), ("wait", "window.clicked.length === 1"), ("wait", f"!{selecting()}"),
        ("eval", "clicked", "window.clicked"), ("eval", "archived", "window.archived"), first_bytes],
        width=width, mobile=width == 390)
    assert not r.get("failed"), r
    v = r["values"]
    (href, download), = v["clicked"]
    assert re.fullmatch(r"/api/media/archives/[\w-]+", href) and download and v["label"] == "Скачать"
    newest, _, oldest = v["images"][::-1]                     # лента — новые сверху
    assert v["archived"] == [[newest, oldest]] and v["zip"] == ["application/zip", 0x50, 0x4B]
    assert not problems(r), problems(r)


def test_photo_selection_counts_only_files_to_download(browser, live):
    uid = live.add_user("zipcount")
    live_sql(live, "INSERT INTO images(id, user_id, kind, model, prompt, size, seed, state, detail, created)"
                   " VALUES (?, ?, 'generation', 'snofs', 'упавший кот', '832x1216', 1, 'error', 'шлюз не ответил', ?)",
             ("e" * 32, uid, time.time() - 60))
    r = browser.drive(live.url + "/", [*photo_screen("zipcount", cards=1), ("wait", done_cards(1)),
        ("click", "#photo-select"), ("click", "#photo-select-all"),
        ("eval", "both", f"[{text_of('#photo-select-count')}, {text_of('#photo-select-download')}]"),
        ("click", nth(1)),                                     # готовая снята — осталась неудачная
        ("eval", "failedOnly", "document.querySelector('#photo-select-download').disabled")], width=1280)
    assert not r.get("failed"), r
    assert r["values"]["both"] == ["Выбрано 2", "Скачать 1"] and r["values"]["failedOnly"] is True
    assert not problems(r), problems(r)


@pytest.mark.parametrize("fail_first", [False, True])
def test_photo_selection_on_iphone_shares_all_files(browser, live, fail_first):
    login = f"iosmany{int(fail_first)}"
    live.add_user(login)
    steps = [*photo_screen(login, cards=3), ("wait", done_cards(3)), iphone(fail_first), ("eval", "spy", CLICKS),
             ("click", "#photo-select"), ("click", "#photo-select-all"), ("click", "#photo-select-download")]
    if fail_first:
        steps += [("wait", is_open("#save-dialog")), ("eval", "title", text_of("#save-dialog h2")),
                  ("click", "#save-again"), ("wait", "!document.querySelector('#save-dialog')")]
    r = browser.drive(live.url + "/", [*steps, ("wait", "window.shared.length === 1"), ("wait", f"!{selecting()}"),
        ("eval", "shared", "window.shared"), ("eval", "clicked", "window.clicked.length")], width=390, mobile=True)
    assert not r.get("failed"), r
    assert r["values"]["shared"] == [[[".png", "image/png", True]] * 3] and r["values"]["clicked"] == 0
    if fail_first:
        assert r["values"]["title"] == "Файлы готовы"
    assert not problems(r), problems(r)


@pytest.mark.parametrize("header", [True, False])
def test_photo_selection_too_big_for_the_iphone_is_a_zip(browser, live, header):
    login = f"iosmanybig{int(header)}"
    live.add_user(login)
    r = browser.drive(live.url + "/", [*photo_screen(login, cards=2), ("wait", done_cards(2)), iphone(),
        media_of_size(200 if header else 60, header),          # заголовок — отказ до чтения; без него — 2 × 60 > 100
        ("eval", "spy", CLICKS), ("click", "#photo-select"), ("click", "#photo-select-all"),
        ("click", "#photo-select-download"), ("wait", "window.clicked.length === 1"),
        ("eval", "shared", "window.shared.length"), ("eval", "href", "window.clicked[0][0]")], width=390, mobile=True)
    assert not r.get("failed"), r
    assert r["values"]["shared"] == 0 and r["values"]["href"].startswith("/api/media/archives/")


def test_photo_selection_archive_refusal_is_told(browser, live):
    live.add_user("ziprefused")
    refuse = ("eval", "refuse", """(() => { const real = window.fetch;
      window.fetch = (url, opts = {}) => opts.method === 'POST' && String(url) === '/api/media/archives'
        ? Promise.resolve(new Response(JSON.stringify({ detail: { code: 'storage', message: 'хранилище недоступно' } }),
            { status: 503, headers: { 'Content-Type': 'application/json' } }))
        : real(url, opts); return true; })()""")
    r = browser.drive(live.url + "/", [*photo_screen("ziprefused", cards=2), ("wait", done_cards(2)), refuse,
        ("eval", "spy", CLICKS), ("click", "#photo-select"), ("click", "#photo-select-all"),
        ("click", "#photo-select-download"), ("wait", "document.querySelector('#photo-error').textContent"),
        ("eval", "error", text_of("#photo-error")), ("eval", "mode", selecting()), ("eval", "picked", picked()),
        ("eval", "clicked", "window.clicked.length")], width=1280)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["error"] == "Хранилище недоступно" and v["mode"] is True and len(v["picked"]) == 2 and v["clicked"] == 0
    assert not problems(r), problems(r)


def test_photo_selection_leaves_an_open_chip_menu_to_itself(browser, live):
    """Escape при открытом меню чипа закрывает меню, режим остаётся; нажатие по карточке в режиме закрывает
    меню и отмечает её. Вне режима карточка — свой слой (галочка строки не выше шапки таблицы), картинка
    не перетаскивается (долгое нажатие в Chrome на Android)."""
    live.add_user("selmenu")
    menu_open = "document.querySelector('#chip-size-menu').matches(':popover-open')"
    r = browser.drive(live.url + "/", [*photo_screen("selmenu", cards=2), ("wait", done_cards(2)),
        ("eval", "isolated", f"getComputedStyle(document.querySelector('{nth(1)}')).isolation"),
        ("eval", "drag", f"getComputedStyle(document.querySelector('{nth(1, 'img')}')).webkitUserDrag"),
        ("click", "#photo-select"), ("click", nth(1)),
        ("click", "#chip-size"), ("wait", menu_open),
        ("press", "Escape"), ("wait", f"!({menu_open})"), ("eval", "afterEscape", selecting()),
        ("click", "#chip-size"), ("wait", menu_open),
        ("click", nth(2)), ("eval", "menuAfterCard", menu_open), ("eval", "picked", picked()), ("eval", "all", ids())],
        width=1280)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["isolated"] == "isolate" and v["drag"] == "none"
    assert v["afterEscape"] is True and v["menuAfterCard"] is False and sorted(v["picked"]) == sorted(v["all"])
    assert not problems(r), problems(r)


def test_photo_selection_on_iphone_cancel_of_files_ready_keeps_the_picked(browser, live):
    live.add_user("ioscancel")
    r = browser.drive(live.url + "/", [*photo_screen("ioscancel", cards=2), ("wait", done_cards(2)), iphone(True),
        ("click", "#photo-select"), ("click", "#photo-select-all"), ("click", "#photo-select-download"),
        ("wait", is_open("#save-dialog")), ("click", "#save-dialog .dialog-close"),
        ("wait", "!document.querySelector('#save-dialog')"),
        ("eval", "mode", selecting()), ("eval", "picked", picked()), ("eval", "all", ids()),
        ("eval", "count", text_of("#photo-select-count")), ("eval", "shared", "window.shared.length")],
        width=390, mobile=True)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["mode"] is True and sorted(v["picked"]) == sorted(v["all"]) and v["count"] == "Выбрано 2"
    assert v["shared"] == 0
    assert not problems(r), problems(r)


def test_photo_selection_on_iphone_skips_a_file_gone_in_another_tab(browser, live):
    live.add_user("iosgone")
    gone = ("eval", "gone", f"""(async () => {{ const id = document.querySelector('{nth(1)}').dataset.id;
      const m = {API};
      await m.api('DELETE', '/api/images/' + id);
      await m.api('POST', '/api/trash/empty', {{ password: 'password-123' }});
      return id; }})()""")
    r = browser.drive(live.url + "/", [*photo_screen("iosgone", cards=3), ("wait", done_cards(3)), iphone(),
        ("eval", "spy", CLICKS), ("click", "#photo-select"), ("click", "#photo-select-all"), gone,
        ("click", "#photo-select-download"), ("wait", "window.shared.length === 1"), ("wait", f"!{selecting()}"),
        ("eval", "shared", "window.shared"), ("eval", "clicked", "window.clicked.length")], width=390, mobile=True)
    assert not r.get("failed"), r
    assert r["values"]["shared"] == [[[".png", "image/png", True]] * 2] and r["values"]["clicked"] == 0
    assert not known_refusals(problems(r), 404), problems(r)


def test_theme_and_view_follow_the_account_when_the_studio_comes_back(browser, live):
    """Тему и вид сменили на другом устройстве учётки: открытая студия берёт их, вернувшись на экран,
    без перезагрузки — тему сразу, вид при следующем открытии раздела."""
    login = "comeback"
    live.add_user(login, theme="light")
    elsewhere = ("fetch('/api/me').then(r => r.json()).then(m => fetch('/api/me', { method: 'PATCH',"
                 " headers: { 'content-type': 'application/json', 'x-studio-csrf': m.csrf },"
                 " body: JSON.stringify({ theme: 'dark', views: { photo: 'tiles' } }) })).then(r => r.status)")
    r = browser.drive(live.url + "/", [*photo_screen(login),
        ("eval", "before", "[document.documentElement.dataset.theme, document.querySelector('#photo-feed').dataset.view]"),
        ("eval", "patched", elsewhere),
        ("eval", "back", "document.dispatchEvent(new Event('visibilitychange'))"),
        ("wait", "document.documentElement.dataset.theme === 'dark'"),
        ("eval", "stillOpen", "document.querySelector('#photo-feed').dataset.view"),
        *go("chat"), ("wait", "!document.querySelector('#photo-feed')"),
        *go("photo"), ("wait", FEED_READY),
        ("eval", "after", "document.querySelector('#photo-feed').dataset.view"),
        ("eval", "pressed", "document.querySelector('#photo-view-tiles').getAttribute('aria-checked')")])
    assert not r.get("failed"), r
    v = r["values"]
    assert v["before"] == ["light", "table"] and v["patched"] == 200        # таблица — вид «Фото» по умолчанию
    assert v["stillOpen"] == "table" and v["after"] == "tiles" and v["pressed"] == "true"
    assert not problems(r), problems(r)


def test_photo_translates_the_prompt_into_the_field(browser, live):
    """«EN»: перевод встаёт в поле вместо промпта, генерации нет; во время перевода «Создать» закрыт,
    «очистить» не действует (не прячет «EN» с отменой), а «EN» перевод отменяет — промпт остаётся."""
    login = "translator"
    live.add_user(login)
    gw = live.gw
    d0, g0 = len(gw.descriptions), len(gw.generations)

    async def slow(request):
        await asyncio.sleep(1.0)
        return await gw.builtin(request)

    saved = gw.description_reply
    gw.description_reply = {"choices": [{"message": {"content": "a cat on the windowsill"}, "finish_reason": "stop"}]}
    gw.on["/slot/images/descriptions"] = slow
    idle = "document.querySelector('#photo-translate').textContent === 'EN' && !document.querySelector('#photo-go').disabled"
    try:
        r = browser.drive(live.url + "/", [*photo_screen(login),
            ("eval", "title", "document.querySelector('#photo-translate').title"),
            ("eval", "empty", "document.querySelector('#photo-translate').hidden"),   # пустое поле — «EN» нет
            ("type", "#photo-prompt", "кошка на подоконнике"), ("click", "#photo-translate"),
            ("wait", "document.querySelector('#photo-translate').textContent.startsWith('EN · ')"),
            ("eval", "busy", "[document.querySelector('#photo-go').disabled, document.querySelector('#photo-prompt').readOnly,"
                             " document.querySelector('#photo-translate').title]"),
            # «очистить» во время перевода ничего не делает: «EN» с отменой и часами остаётся
            ("click", "#photo-composer .field-clear"),
            ("eval", "clearBusy", "[document.querySelector('#photo-prompt').value, document.querySelector('#photo-translate').hidden,"
                                  " document.querySelector('#photo-translate').textContent.startsWith('EN · ')]"),
            ("wait", "document.querySelector('#photo-prompt').value === 'a cat on the windowsill'"), ("wait", idle),
            # «Вернуть оригинал» — промпт до перевода, пока поле не правили
            ("eval", "undoShown", "!document.querySelector('#photo-translate-undo').hidden"),
            ("click", "#photo-translate-undo"),
            ("eval", "undone", "[document.querySelector('#photo-prompt').value,"
                               " document.querySelector('#photo-translate-undo').hidden]"),
            # второй перевод — отменён «EN»: промпт тот же
            ("eval", "edit", "(() => { const p = document.querySelector('#photo-prompt'); p.value = 'собака'; return true; })()"),
            ("click", "#photo-translate"),
            ("wait", "document.querySelector('#photo-translate').textContent.startsWith('EN · ')"),
            ("click", "#photo-translate"), ("wait", idle),
            ("eval", "after", "[document.querySelector('#photo-prompt').value, document.querySelector('#photo-prompt').readOnly,"
                              " document.querySelector('#photo-error').textContent]")], timeout=20000)
    finally:
        gw.description_reply = saved
        gw.on.pop("/slot/images/descriptions", None)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["title"] == "Перевести промпт на английский" and v["empty"] is True
    assert v["busy"] == [True, True, "Отменить перевод"]
    assert v["clearBusy"] == ["кошка на подоконнике", False, True]
    assert v["undoShown"] is True and v["undone"] == ["кошка на подоконнике", True]
    assert v["after"] == ["собака", False, ""]
    first, second = gw.descriptions[d0:]
    assert first["messages"][0]["content"].endswith("кошка на подоконнике")
    assert second["messages"][0]["content"].endswith("собака")
    assert len(gw.generations) == g0 and any(s.endswith("/cancel") for s in r["sent"])
    assert any(s.startswith("DELETE /api/images/translations/") for s in r["sent"])   # перевод в поле — получен
    assert not problems(r), problems(r)


def test_photo_translation_that_keeps_failing_lets_the_field_go(browser, live):
    """Опрос перевода отказывает: «EN» отменяет сразу, а без отмены после STATUS_FAILS отказов подряд
    поле снова правится, под ним — ошибка, задание снято."""
    login = "trdown"
    live.add_user(login)
    idle = "document.querySelector('#photo-translate').textContent === 'EN' && !document.querySelector('#photo-prompt').readOnly"
    state = ("[document.querySelector('#photo-prompt').value, document.querySelector('#photo-prompt').readOnly,"
             " document.querySelector('#photo-error').textContent, window.fails]")
    r = browser.drive(live.url + "/", [*photo_screen(login), ("eval", "stub", TRANSLATION_DOWN),
        ("type", "#photo-prompt", "кошка на подоконнике"), ("click", "#photo-translate"),
        ("wait", "window.fails >= 2"), ("click", "#photo-translate"), ("wait", idle),
        ("eval", "cancelled", state),
        ("eval", "fast", "window.fast()"), ("eval", "zero", "window.fails = 0"),
        ("click", "#photo-translate"), ("wait", idle), ("eval", "gaveUp", state)], timeout=20000)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["cancelled"][:3] == ["кошка на подоконнике", False, ""]
    assert v["gaveUp"] == ["кошка на подоконнике", False, "Перевод не получился: Ошибка сервера (500)", 40]
    assert sum(s.endswith("/cancel") for s in r["sent"]) >= 2
    assert not problems(r), problems(r)


def test_photo_releases_the_form_when_another_tabs_job_cannot_be_read(browser, live):
    login = "unreadable-photo"
    live.add_user(login)
    busy = """(() => {
      const request = window.fetch;
      window.fetch = (url, options) => url === '/api/images' && options.method === 'POST'
        ? Promise.resolve(new Response(JSON.stringify({detail: {code: 'busy', kind: 'translation', id: 'existing'}}),
            {status: 409, headers: {'content-type': 'application/json'}}))
        : request(url, options);
      return window.fast();
    })()"""
    r = browser.drive(live.url + "/", [*photo_screen(login), ("eval", "poll", TRANSLATION_DOWN),
        ("eval", "busy", busy), ("type", "#photo-prompt", "Собака"), ("click", "#photo-go"),
        ("wait", "window.fails >= 40 && !document.querySelector('#photo-go').disabled"),
        ("eval", "state", "[window.fails, document.querySelector('#photo-orphan').textContent,"
                          " document.querySelector('#photo-error').textContent]")], timeout=10000)
    assert not r.get("failed"), r
    assert r["values"]["state"] == [40, "", "Ошибка сервера (500)"]
    assert not problems(r), problems(r)


@pytest.mark.parametrize("width", [390, 1280])
def test_photo_series_by_seed_shows_queued_then_done(browser, live, width):
    """Критерий 4: «×3 · seed» → три карточки, две «в очереди серии», готовые встают по одной; чип — снова «×1».
    Поля seed нет: запрос без seed, у шлюза — три разных случайных."""
    login = f"series{width}"
    live.add_user(login, views={"photo": "tiles"})
    g0 = len(live.gw.generations)
    queued = "#photo-feed .photo-card[data-state=queued]"
    live.gw.on["/slot/images/generations"] = slow_first(live, "серия котов")
    try:
        r = browser.drive(live.url + "/", [*photo_screen(login), ("eval", "spy", SPY),
            ("type", "#photo-prompt", "серия котов"),
            ("click", "#chip-series"), ("wait", "document.querySelector('#chip-series-menu').matches(':popover-open')"),
            ("eval", "noStrength", "document.querySelector('#photo-series-panel [data-vary=strength]').hidden"),
            ("click", "#photo-series-panel [data-count='3']"),
            ("eval", "label", text_of("#chip-series")),
            ("eval", "menuFits", f"({FITS})('#chip-series-menu')"),
            ("click", "#photo-go"),
            ("wait", f"document.querySelectorAll('{queued}').length === 2"),
            ("eval", "queued", f"[...document.querySelectorAll('{queued}')].map(c => [c.textContent, !!c.querySelector('.card-cancel')])"),
            ("eval", "after", text_of("#chip-series")),
            ("eval", "goBusy", "document.querySelector('#photo-go').disabled"),
            ("wait", done_cards(3)),
            ("eval", "free", "!document.querySelector('#photo-go').disabled"),
            ("eval", "feed", ids()),
            ("eval", "forms", "window.sentForms")], width=width, height=900, mobile=width == 390, timeout=20000)
    finally:
        live.gw.on.pop("/slot/images/generations", None)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["noStrength"] and v["label"] == "×3 · seed" and v["menuFits"] and v["after"] == "×1"
    assert [q[1] for q in v["queued"]] == [True, True]
    assert sorted("2 из 3" in q[0] or "3 из 3" in q[0] for q in v["queued"]) == [True, True]
    assert all(q[0].startswith("В очереди серии") for q in v["queued"])
    assert v["goBusy"] and v["free"]
    assert v["forms"][0]["form"]["series"] == {"count": 3, "vary": "seed"} and "seed" not in v["forms"][0]["form"]
    seeds = [g[0]["seed"] for g in live.gw.generations[g0:]]
    assert len(seeds) == 3 and len(set(seeds)) == 3 and all(isinstance(s, int) for s in seeds)
    assert not problems(r), problems(r)


def test_photo_strength_series_shows_the_values_here_and_in_the_editor(browser, live):
    """Критерий 5: SNOFS Krea 2 с фото — «сила» от 0.25 до 0.75, 3 варианта: значения видны до запуска; и в «Изменить»."""
    login = "strengths"
    live.add_user(login)
    e0 = len(live.gw.edits)
    values = "document.querySelector('#photo-series-values').textContent"
    r = browser.drive(live.url + "/", [*photo_screen(login), ("eval", "spy", SPY),
        put_file("#photo-file", png_of(40, 30, "blue")),
        ("wait", "document.querySelector('#photo-source img')?.naturalWidth === 40"),
        ("click", "#chip-series"), ("click", "#photo-series-panel [data-count='3']"),
        ("click", "#photo-series-panel [data-vary=strength]"),
        set_value("#photo-series-to", "0.75"),
        ("eval", "values", values), ("eval", "label", text_of("#chip-series")),
        # сила «от» — ползунок поля: строка значений меню идёт за ним и при закрытом меню
        ("click", "#chip-series"), set_value("#photo-strength", "0.4"), ("click", "#chip-series"),
        ("eval", "moved", values),
        set_value("#photo-strength", "0.7"), ("eval", "movedNarrow", values),
        set_value("#photo-strength", "0.25"),
        set_value("#photo-series-to", "0.3"), ("eval", "narrow", values),
        set_value("#photo-series-to", "0.75"),
        # меню серии открыто над полем (чип — в строке под ним): закрыть, как человек, прежде чем писать
        ("press", "Escape"), ("wait", "!document.querySelector('#chip-series-menu').matches(':popover-open')"),
        ("type", "#photo-prompt", "акварель"), ("click", "#photo-go"), ("wait", done_cards(3)),
        # «Изменить»: серия по силе, с кистью — без серии
        ("click", NEWEST_DONE), ("wait", is_open("#viewer")), ("click", "#viewer .act-edit"), ("wait", is_open("#editor")),
        ("click", "#edit-series-panel [data-count='2']"), ("click", "#edit-series-panel [data-vary=strength]"),
        set_value("#edit-series-to", "0.5"),
        ("eval", "editValues", text_of("#edit-series-values")),
        ("click", "#edit-local"), ("eval", "brushHides", "document.querySelector('#edit-series').hidden"),
        ("click", "#edit-local"),
        ("type", "#edit-prompt", "ярче"), ("click", "#edit-submit"),
        ("wait", f"!{is_open('#editor')} && {done_cards(5)}"),
        ("eval", "forms", "window.sentForms")], width=1280, height=900, timeout=20000)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["values"] == "0.25 · 0.50 · 0.75" and v["label"] == "×3 · сила"
    assert v["moved"] == "0.40 · 0.60 · 0.75" and v["movedNarrow"] == "слишком узкий диапазон для 3 вариантов"
    assert v["narrow"] == "слишком узкий диапазон для 3 вариантов"
    assert v["editValues"] == "0.25 · 0.50" and v["brushHides"]
    first, edit = (f["form"] for f in v["forms"])
    assert json.loads(first["series"]) == {"count": 3, "vary": "strength", "strength_to": 0.75}
    assert json.loads(edit["series"]) == {"count": 2, "vary": "strength", "strength_to": 0.5} and "mask" not in edit
    assert [e[0]["strength"] for e in live.gw.edits[e0:]] == ["0.25", "0.5", "0.75", "0.25", "0.5"]
    assert not problems(r), problems(r)


def test_photo_preset_saves_and_applies(browser, live):
    """Критерий 1: «★» → «Сохранить как пресет…» → в меню; применение ставит модель, формат, силу и промпт;
    в непустое поле — после вопроса; то же имя — замена, «×» — удаление. Seed пресет не хранит, а seed
    старого пресета не применяется: картинка по нему идёт без seed."""
    login = "presets"
    live.add_user(login)
    prompt = "document.querySelector('#photo-prompt').value"
    chips = "[document.querySelector('#section-mcp-tool-pick').textContent, document.querySelector('#chip-size').textContent," \
            " document.querySelector('#photo-strength').value]"
    # подключение пресета удалено (id не повторяются) — модель берётся из единственной связи раздела с ней
    old = f"""(async () => {{ await {API}.api('POST', '/api/images/presets', {{ name: 'Старый', params: {{ model: 'flux',
      connection_id: 987654, size: 'square', seed: 42, strength: 0.25, prompt: 'старый кот' }} }}); return true; }})()"""
    r = browser.drive(live.url + "/", [*photo_screen(login),
        ("type", "#photo-prompt", "портрет у окна"),
        ("click", "#chip-size"), ("click", "#chip-size-menu [data-value=landscape]"),
        set_value("#photo-strength", "0.6"),
        ("click", "#chip-preset"), ("wait", "document.querySelector('#chip-preset-menu').matches(':popover-open')"),
        ("eval", "empty", text_of("#chip-preset-menu .preset-list")),
        ("click", "#preset-save"), ("wait", is_open("#preset-dialog")),
        ("eval", "checks", "[document.querySelector('#preset-with-prompt').checked, !!document.querySelector('#preset-with-seed')]"),
        ("type", "#preset-name", "Портрет студия"), ("click", "#preset-save-confirm"),
        ("wait", f"!{is_open('#preset-dialog')}"),
        ("eval", "saved", f"(async () => (await {API}.api('GET', '/api/images/presets')).items.map(p => [p.name, p.params]))()"),
        # всё другое — и пресет возвращает
        set_value("#photo-prompt", ""), set_value("#photo-strength", "0.25"),
        ("click", "#chip-size"), ("click", "#chip-size-menu [data-value=portrait]"),
        ("click", "#section-mcp-tool-pick"), ("click", "#section-mcp-tool-menu [data-api-model$=':flux']"),
        ("click", "#chip-preset"), ("wait", "document.querySelector('#chip-preset-menu .preset-apply')"),
        ("click", "#chip-preset-menu .preset-apply"),
        ("eval", "prompt", prompt), ("eval", "chips", chips),
        # своё в поле — вопрос; «Оставить свой» ставит остальное
        set_value("#photo-prompt", "свой текст"),
        ("click", "#chip-preset"), ("click", "#chip-preset-menu .preset-apply"),
        ("wait", is_open("#preset-prompt-dialog")), ("click", "#preset-prompt-keep"),
        ("wait", f"!{is_open('#preset-prompt-dialog')}"),
        ("eval", "kept", prompt),
        # то же имя — окно говорит, что заменит
        ("click", "#chip-preset"), ("click", "#preset-save"), ("wait", is_open("#preset-dialog")),
        ("type", "#preset-name", "Портрет студия"),
        ("eval", "replace", f"[{text_of('#preset-replace-note')}, {text_of('#preset-save-confirm')}]"),
        ("press", "Escape"), ("wait", f"!{is_open('#preset-dialog')}"),
        # «×» — удаление с подтверждением
        ("click", "#chip-preset"), ("click", "#chip-preset-menu .preset-delete"),
        ("wait", is_open("#preset-delete-dialog")), ("click", "#preset-delete-confirm"),
        ("wait", f"!{is_open('#preset-delete-dialog')}"), ("idle",),
        ("click", "#chip-preset"), ("wait", "!document.querySelector('#chip-preset-menu .preset-apply')"),
        ("eval", "gone", text_of("#chip-preset-menu .preset-list")), ("press", "Escape"),
        # пресет прежнего кода с seed: применяется всё, кроме seed (поле пустое: иначе черновик вернёт «свой текст»)
        set_value("#photo-prompt", ""),
        ("eval", "old", old), *go("chat"), ("wait", "!document.querySelector('#photo-feed')"),
        *go("photo"), ("wait", FEED_READY), ("eval", "spy", SPY),
        ("click", "#chip-preset"), ("wait", "document.querySelector('#chip-preset-menu .preset-apply')"),
        ("click", "#chip-preset-menu .preset-apply"),
        ("eval", "oldStatus", "document.querySelector('.photo-status').textContent"),
        ("click", "#photo-go"), ("wait", done_cards(1)),
        ("eval", "forms", "window.sentForms")], width=1280, height=900)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["empty"] == "Пресетов пока нет" and v["checks"] == [True, False]
    (name, params), = v["saved"]
    assert name == "Портрет студия" and params["model"] == "snofs" and params["size"] == "landscape"
    assert params.get("seed") is None and params["strength"] == 0.6 and params["prompt"] == "портрет у окна"
    assert v["prompt"] == "портрет у окна"
    model, size, strength = v["chips"]
    assert "SNOFS Krea 2" in model and "Альбом" in size and strength == "0.6"
    assert v["kept"] == "свой текст"
    assert "уже есть" in v["replace"][0] and v["replace"][1] == "Заменить"
    assert v["gone"] == "Пресетов пока нет"
    (sent,) = (f["form"] for f in v["forms"])
    assert sent["prompt"] == "старый кот" and sent["size"] == "square" and "seed" not in sent
    assert sent["model"] == "flux" and sent["connection_id"] != 987654 and v["oldStatus"] == ""
    assert not problems(r), problems(r)


def test_photo_external_model_hides_the_seed(browser, live):
    """Критерий 7: у внешнего сервиса seed нет — в таблице seed его картинок не показан; поля seed нет ни у какой модели."""
    login = "extseed"
    uid = live.add_user(login)
    live_sql(live, "INSERT INTO images(id, user_id, kind, model, prompt, size, seed, state, detail, created)"
                   " VALUES (?, ?, 'generation', 'gpt-image-1', 'облако', '1024x1024', 123456, 'error', 'нет', ?)",
             ("5eed" * 8, uid, time.time()))
    # внешний сервис картинок ходит через сервер — адрес из списка администратора (сам он не зовётся)
    cloud = ("eval", "cloud", f"""(async () => {{ const m = {API};
      const c = await m.api('POST', '/api/connections', {{ name: 'Облако', kind: 'openai',
        base_url: {GATEWAY_URL + '/v1'!r}, token: 'cloud-key', sections: ['photo'] }});
      await m.api('PUT', '/api/sections/photo/links/' + c.id, {{ models: ['gpt-image-1'] }});
      await m.loadMe(); return c.id; }})()""")
    no_seed = "!document.querySelector('#chip-seed, #photo-seed')"
    r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), add_gateway(), cloud, *go("photo"),
        ("wait", FEED_READY), ("wait", "!document.querySelector('#section-mcp-tool-pick')?.closest('.pick').hidden"),
        ("eval", "onGateway", no_seed),
        ("click", "#section-mcp-tool-pick"), ("click", "#section-mcp-tool-menu [data-api-model$=':gpt-image-1']"),
        ("eval", "external", no_seed),
        ("click", "#photo-view"), ("click", "#photo-view-table"), ("wait", "document.querySelector('#photo-feed').dataset.view === 'table'"),
        ("eval", "row", text_of(PHOTO_CARD))], width=1280)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["onGateway"] is True and v["external"] is True
    assert "gpt-image-1" in v["row"] and "123456" not in v["row"] and "seed" not in v["row"]
    assert not problems(r), problems(r)


def test_photo_external_series_offers_no_seed(browser, live):
    """Серия внешнему сервису — N независимых картинок: чип «×3» без «меняется: seed», и в «Изменить»."""
    login = "extseries"
    live.add_user(login)
    cloud = ("eval", "cloud", f"""(async () => {{ const m = {API};
      const c = await m.api('POST', '/api/connections', {{ name: 'Облако', kind: 'openai',
        base_url: {GATEWAY_URL + '/v1'!r}, token: 'cloud-key', sections: ['photo'] }});
      await m.api('PUT', '/api/sections/photo/links/' + c.id, {{ models: ['gpt-image-1'] }});
      await m.loadMe(); return c.id; }})()""")
    vary_hidden = "document.querySelector('#{}-series-vary').hidden"
    r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), add_gateway(), make_images(1), cloud,
        *go("photo"), ("wait", FEED_READY), ("wait", done_cards(1)),
        ("wait", "document.querySelector('#section-mcp-tool-pick')?.closest('.pick').hidden === false"),
        ("click", "#section-mcp-tool-pick"), ("click", "#section-mcp-tool-menu [data-api-model$=':gpt-image-1']"),
        ("click", "#chip-series"), ("click", "#photo-series-panel [data-count='3']"),
        ("eval", "varyHidden", vary_hidden.format("photo")), ("eval", "label", text_of("#chip-series")),
        ("click", "#chip-series"),
        ("click", NEWEST_DONE), ("wait", is_open("#viewer")), ("click", "#viewer .act-edit"), ("wait", is_open("#editor")),
        ("click", "#edit-series-panel [data-count='3']"),
        ("eval", "editVaryHidden", vary_hidden.format("edit"))], width=1280)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["varyHidden"] is True and v["label"] == "×3" and v["editVaryHidden"] is True
    assert not problems(r), problems(r)


@pytest.mark.parametrize("width", [390, 1280])
def test_photo_compare_from_the_viewer_and_the_selection(browser, live, width):
    """Критерии 2–3: «Сравнить с исходником» в просмотре правки (исходник слева) и «Сравнить» при двух отмеченных."""
    login = f"compare{width}"
    live.add_user(login)
    r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), add_gateway(), ("eval", "made", MAKE_CHAIN),
        *go("photo"), ("wait", FEED_READY), ("wait", done_cards(2)),
        ("click", NEWEST_DONE), ("wait", is_open("#viewer")), ("wait", "document.querySelector('#viewer .act-compare')"),
        *viewer_details(width), ("click", "#viewer .act-compare"), ("wait", is_open("#compare")),
        ("eval", "sides", COMPARE_SIDES),
        set_value("#compare-range", "30"),
        ("eval", "clip", "[document.querySelector('#compare .compare-right').style.clipPath,"
                         " document.querySelector('#compare .compare-line').style.left]"),
        ("eval", "drag", DRAG),
        ("eval", "fits", f"{NO_OVERFLOW} && ({FITS})('#compare button, #compare input')"),
        ("click", "#compare-swap"), ("eval", "swapped", COMPARE_SIDES),
        ("press", "Escape"), ("wait", f"!document.querySelector('#compare') && {is_open('#viewer')}"),
        ("press", "Escape"), ("wait", "!document.querySelector('#viewer')"),
        # выделение: одна — «Сравнить» нет, две — есть, режим остаётся
        ("click", "#photo-select"), ("wait", selecting()), ("click", nth(1)),
        ("eval", "one", "document.querySelector('#photo-select-compare').hidden"),
        ("click", nth(2)),
        ("eval", "two", "document.querySelector('#photo-select-compare').hidden"),
        ("click", "#photo-select-compare"), ("wait", is_open("#compare")),
        ("eval", "picked", COMPARE_SIDES),
        ("press", "Escape"), ("wait", "!document.querySelector('#compare')"),
        ("eval", "stillSelecting", selecting())], width=width, height=900, mobile=width == 390)
    assert not r.get("failed"), r
    v = r["values"]
    gen, edit = v["made"]
    assert v["sides"][:2] == [f"/api/media/{gen}", f"/api/media/{edit}"]
    assert v["sides"][2].startswith("1. SNOFS Krea 2 · 1024×1024 · seed 5") and v["sides"][3].startswith("2. FLUX · 64×48")
    assert "сила" not in v["sides"][3]                                   # у FLUX силы нет
    assert "30%" in v["clip"][0] and v["clip"][1] == "30%"
    assert 55 <= v["drag"][0] <= 65 and v["drag"][1].endswith("%")
    assert v["fits"] and v["swapped"][:2] == v["sides"][:2][::-1]
    assert v["one"] is True and v["two"] is False and v["stillSelecting"]
    assert sorted(v["picked"][:2]) == sorted(f"/api/media/{m}" for m in (gen, edit))
    assert not problems(r), problems(r)


def test_photo_variants_open_a_variant(browser, live):
    """Критерий 6: «Варианты» в просмотре — соседи по исходнику и сделанные из этой; нажатие открывает вариант."""
    login = "variants"
    live.add_user(login)
    make = ("eval", "made", f"""(async () => {{ const m = {API};
      const wait = async (id) => {{ for (let t = 0; t < 200; t++) {{ const i = await m.api('GET', '/api/images/' + id);
        if (i.state === 'done') return i; await new Promise(r => setTimeout(r, 30)); }} }};
      const gen = await wait((await m.api('POST', '/api/images', {{ prompt: 'кот', size: 'square', seed: 5 }})).id);
      const out = [gen.id];
      for (const p of ['синий', 'красный']) out.push((await wait((await m.api('POST', '/api/images',
        {{ prompt: p, size: 'original', model: 'flux', source_media_id: gen.media_id }})).id)).id);
      out.push((await wait((await m.api('POST', '/api/images', {{ prompt: 'одинокий', size: 'square' }})).id)).id);
      window.made = out; return out; }})()""")
    open_made = ("eval", "openGen", "(() => { document.querySelector(`#photo-feed .photo-card[data-id='${window.made[0]}']"
                                    " .card-open`).click(); return true; })()")
    open_blue = ("eval", "openBlue", "(() => { document.querySelector(`#viewer .variant-open[data-id='${window.made[1]}']`)"
                                     ".click(); return true; })()")
    variants = "[...document.querySelectorAll('#viewer .variant-open')].map(b => b.dataset.id)"
    r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), add_gateway(), make, *go("photo"),
        ("wait", FEED_READY), ("wait", done_cards(4)),
        ("click", NEWEST_DONE), ("wait", is_open("#viewer")), ("idle",),
        ("eval", "lonely", "document.querySelector('#viewer .viewer-variants').hidden"),
        ("press", "Escape"), ("wait", "!document.querySelector('#viewer')"),
        open_made, ("wait", is_open("#viewer")),
        ("wait", "document.querySelectorAll('#viewer .variants-children .variant-open').length === 2"),
        ("eval", "children", variants), ("eval", "noSiblings", "!document.querySelector('#viewer .variants-siblings')"),
        open_blue,
        ("wait", "document.querySelectorAll('#viewer .chain-step').length === 2"
                 " && document.querySelector('#viewer .variants-siblings')"),
        ("eval", "opened", "document.querySelector('#viewer .chain-step.now .chain-prompt').textContent"),
        ("eval", "siblings", variants)])
    assert not r.get("failed"), r
    v = r["values"]
    gen, blue, red, lonely = v["made"]
    assert v["lonely"] is True
    assert v["children"] == [red, blue] and v["noSiblings"]
    assert v["opened"] == "синий" and v["siblings"] == [red]
    assert not problems(r), problems(r)


@pytest.mark.parametrize("width", [390, 1280])
def test_video_animates_a_photo_and_the_clip_plays(browser, live, ready_clips, width):
    """Перенос test_studio_upload_browser «Оживить» на новые разделы: «Оживить» в просмотре фото
    открывает раздел видео с этим фото, «Оживить» раздела шлёт его в /api/videos, готовый ролик
    в ленте — плеер с постером исходника, «Скачать», «Удалить»."""
    login = f"anim{width}"
    live.add_user(login)
    v0 = len(live.gw.video_forms)
    player = f"{CLIP}[data-state=done] video"
    r = browser.drive(live.url + "/", [*photo_screen(login, cards=1), ("wait", done_cards(1)),
        ("click", NEWEST_DONE), ("wait", is_open("#viewer")), *viewer_details(width), ("click", "#viewer .act-animate"),
        ("wait", "document.querySelector('#video-source img')?.naturalWidth > 0"),
        ("eval", "source", "document.querySelector('#video-source img').getAttribute('src').split('/').pop().split('?')[0]"),
        ("eval", "photoPrompt", "document.querySelector('#video-photo-prompt').value"),
        set_value("#video-seconds", "7"),
        ("click", "#chip-quality"), ("click", "#chip-quality-menu [data-value=high]"),
        ("click", "#chip-smooth"),
        ("eval", "smooth", "document.querySelector('#chip-smooth').getAttribute('aria-pressed')"),
        ("type", "#video-prompt", "she slowly turns her head"),
        ("click", "#video-go"),
        ("wait", f"document.querySelector('{player}')"),
        ("eval", "player", f"(() => {{ const v = document.querySelector('{player}');"
                           " return [v.getAttribute('src'), v.getAttribute('poster'), v.controls, v.playsInline, v.preload]; })()"),
        ("eval", "range", f"fetch(document.querySelector('{player}').src, {{ headers: {{ Range: 'bytes=0-9' }} }})"
                          ".then(r => [r.status, r.headers.get('content-type')])"),
        ("eval", "spy", CLICKS), ("click", f"{CLIP} .card-download"), ("wait", "window.clicked.length === 1"),
        ("eval", "download", f"[window.clicked[0][0], document.querySelector('{CLIP} .card-download').textContent]"),
        ("eval", "card", f"document.querySelector('{CLIP}').textContent"),
        ("eval", "items", f"(async () => (await {API}.api('GET', '/api/videos')).items)()"),
        ("eval", "overflow", f"!({NO_OVERFLOW})"),
        # ролик из фото истории — «Промпты»: цепочка фото и промпт ролика последним
        ("click", f"{CLIP} .card-chain"), ("wait", is_open("#chain-dialog")),
        ("eval", "chain", "[...document.querySelectorAll('#chain-dialog .chain-step .chain-prompt')].map(p => p.textContent)"),
        # миниатюра шага-фото открывает эту картинку в «Фото», а не только раздел
        ("click", "#chain-dialog .chain-step:first-child .chain-open"), ("wait", is_open("#viewer")),
        ("eval", "stepImage", "document.querySelector('#viewer .viewer-stage img').getAttribute('src')")],
        width=width, height=900, mobile=width == 390)
    assert not r.get("failed"), r
    v = r["values"]
    forms = live.gw.video_forms[v0:]
    assert len(forms) == 1
    fields, image, _raw = forms[0]
    seed = fields.pop("seed")                                   # пусто — случайный, выбирает студия
    combined = "Описание исходного фото:\nкот 0\n\nДвижение в видео:\nshe slowly turns her head"
    assert fields == {"model": VIDEO_MODEL, "seconds": "7", "quality": "high", "smooth": "false", "prompt": combined}
    assert v["photoPrompt"] == "кот 0"
    assert picture(image) == picture(PNG_REAL)                  # фото истории, а не файл с устройства
    item = v["items"][0]
    assert item["state"] == "done" and item["source_media_id"] == v["source"] and v["smooth"] == "false"
    assert v["player"] == [f"/api/media/{item['media_id']}", f"/api/media/{v['source']}?thumb=1", True, True, "none"]
    assert v["range"] == [206, "video/mp4"]
    assert v["download"] == [f"/api/media/{item['media_id']}?download=1", "Скачать"]
    for words in ("Готово", "7 с", "720p", "16 к/с", "придуман по фото", f"seed {seed}", "Удалить"):
        assert words in v["card"], words
    assert re.search(r"\d+:\d\d", v["card"]) and not v["overflow"]
    assert v["chain"] == ["кот 0", combined]
    assert v["stepImage"] == f"/api/media/{v['source']}"
    assert not problems(r), problems(r)


def test_new_media_models_are_selectable_and_h3_controls_match_its_graph(browser, live):
    live.add_user('media-models')
    r = browser.drive(live.url + '/', [*signin('media-models'), ('wait', READY), add_gateway(),
        *go('photo'), ('wait', "document.querySelector('#section-mcp-tool-pick')"),
        ('click', '#section-mcp-tool-pick'),
        ('wait', "document.querySelector('#section-mcp-tool-menu').matches(':popover-open')"),
        ('eval', 'photos', "document.querySelector('#section-mcp-tool-menu').textContent"),
        ('press', 'Escape'), *go('video'), ('wait', "document.querySelector('#video-model option[value$=\":h3\"]')"),
        set_value('#video-seconds', '15'),
        ('eval', 'pick', "(() => { const s = document.querySelector('#video-model'); s.value = [...s.options].find(o => o.value.endsWith(':h3')).value; s.dispatchEvent(new Event('change')); return s.value; })()"),
        ('eval', 'controls', "[document.querySelector('#chip-smooth').hidden, document.querySelector('#video-seconds').value, document.querySelector('#chip-quality').textContent, document.querySelector('#chip-quality').disabled, document.querySelector('#video-seconds').readOnly]"),
        ('eval', 'wan', "(() => { const s = document.querySelector('#video-model'); s.value = [...s.options].find(o => o.value.endsWith(':wan')).value; s.dispatchEvent(new Event('change')); return s.value; })()"),
        ('eval', 'wanControls', "[document.querySelector('#chip-smooth').hidden, document.querySelector('#chip-quality').disabled, document.querySelector('#video-seconds').readOnly, document.querySelector('#chip-quality').textContent]")], width=390, height=900)
    assert not r.get('failed'), r
    assert all(name in r['values']['photos'] for name in ('SNOFS Krea 2', 'FineView QW21', 'Jib Mix Moss V2', 'FLUX'))
    assert not any(name in r['values']['photos'] for name in ('Lustify', 'Big Love', 'Muse', 'FinePorn', 'Moody'))
    assert r['values']['controls'] == [True, '5', 'Как у модели', True, True]
    assert r['values']['wanControls'] == [False, False, False, '576p']
    assert not problems(r), problems(r)


@pytest.mark.parametrize("width", [390, 1280])
def test_video_preview_drops_far_clips_and_restores_them(browser, live, width):
    """03:F13: длинная история в «Превью» — у карточек дальше нескольких экранов плеер без `src` (буфер и декодер
    отданы), у видимых `src` есть; при возврате наверх `src` прежний снова на месте."""
    login = f"vfar{width}"
    uid = live.add_user(login)
    now = time.time()
    for n in range(30):
        live_sql(live, "INSERT INTO videos(id, user_id, connection_id, source_media_id, media_id, prompt, seconds,"
                       " quality, smooth, state, progress, detail, created, finished) VALUES (?, ?, 1, 'nope', ?, '',"
                       " 5, 'standard', 1, 'done', 100, '', ?, ?)", (f"vd-far{width}-{n:02}", uid, f"m-far{n:02}",
                                                                    now - 600 + n, now - 500 + n))
    first, last = f"{CLIP}[data-id=vd-far{width}-29] video", f"{CLIP}[data-id=vd-far{width}-00] video"
    scroll = "(() => {{ const f = document.querySelector('#video-feed'); f.scrollTop = {0}; return true; }})()"
    r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *go("video"), ("wait", VIDEO_FEED_READY),
        ("wait", f"document.querySelectorAll('{CLIP} video').length === 30"),
        ("wait", f"document.querySelector('{first}').hasAttribute('src')"),
        ("eval", "src", f"document.querySelector('{first}').getAttribute('src')"),
        ("eval", "farAtStart", f"!document.querySelector('{last}').hasAttribute('src')"),
        ("eval", "down", scroll.format("f.scrollHeight")),
        ("wait", f"!document.querySelector('{first}').hasAttribute('src')"),
        ("wait", f"document.querySelector('{last}').hasAttribute('src')"),
        ("eval", "up", scroll.format("0")),
        ("wait", f"document.querySelector('{first}').hasAttribute('src')"),
        ("eval", "back", f"document.querySelector('{first}').getAttribute('src')"),
        ("eval", "poster", f"document.querySelector('{first}').getAttribute('poster')")], width=width, height=900,
        mobile=width == 390)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["src"] == v["back"] == "/api/media/m-far29" and v["poster"] == "/api/media/nope?thumb=1"
    assert v["farAtStart"] is True
    assert not known_refusals(problems(r), 404), problems(r)


def test_video_feed_shows_progress_and_survives_reload(browser, live, ready_clips):
    login = "vreload"
    live.add_user(login)
    v0 = len(live.gw.video_forms)
    running_id = f"video_{len(live.gw.video_ids) + 2:024x}"     # второй ролик теста «делается»

    async def running(request):
        if request.method != "GET":
            return await live.gw.builtin(request)
        return httpx.Response(200, json=video_object(running_id, status="in_progress", progress=37,
                                                     detail="делается: шаг 3 из 8", seed=7))

    live.gw.on[f"/slot/videos/{running_id}"] = running
    busy = f"{CLIP}[data-state=in_progress]"
    r = browser.drive(live.url + "/", [*video_screen(login),
        ("eval", "empty", "document.querySelector('#video-feed .feed-empty').textContent"),
        ("click", "#video-go"),
        ("wait", "document.querySelector('#video-error').textContent.length > 0"),
        ("eval", "noSource", "document.querySelector('#video-error').textContent"),
        put_file("#video-file", png_of(48, 64, "purple")),
        ("wait", "document.querySelector('#video-source img')?.naturalWidth === 48"),
        ("click", "#video-go"), ("wait", clips("done", 1)),
        ("type", "#video-prompt", "медленный наезд камеры"), ("click", "#video-go"),
        ("wait", f"document.querySelector('{busy}')?.textContent.includes('37%')"),
        ("eval", "bar", f"document.querySelector('{busy} .video-bar span').style.width"),
        ("eval", "busyText", f"document.querySelector('{busy}').textContent"),
        ("eval", "goFree", "!document.querySelector('#video-go').disabled"),
        ("idle",),
        ("eval", "reload", "location.reload()"),
        ("wait", f"performance.getEntriesByType('navigation')[0].type === 'reload' && {READY}"),
        ("wait", f"document.querySelector('{busy}')?.textContent.includes('37%')"),
        ("eval", "after", f"[...document.querySelectorAll('{CLIP}')].map(c => c.dataset.state)"),
        ("click", f"{busy} .card-cancel"),
        ("wait", clips("cancelled", 1)),
        ("eval", "final", f"document.querySelector('{CLIP}[data-state=cancelled]').textContent")], timeout=20000)
    assert not r.get("failed"), r
    v = r["values"]
    assert "Здесь появятся ваши ролики" in v["empty"] and v["noSource"].startswith("Выберите фото")
    assert v["bar"] == "37%" and "Делается: шаг 3 из 8" in v["busyText"] and v["goFree"]
    assert v["after"] == ["in_progress", "done"]
    assert "Отменено" in v["final"]
    assert any(s.endswith("/cancel") for s in r["sent"]) and running_id in live.gw.video_deleted
    first, second = (f[0] for f in live.gw.video_forms[v0:])
    assert picture(live.gw.video_forms[v0][1]) == ((48, 64), (128, 0, 128))
    assert "prompt" not in first and first["seconds"] == "5" and first["quality"] == "standard"
    assert first["smooth"] == "true" and first["seed"].isdigit()     # пустой seed — случайный от студии
    assert second["prompt"] == "медленный наезд камеры"
    assert not problems(r), problems(r)


def test_video_layout_fits_390(browser, live, ready_clips):
    login = "vnarrow"
    live.add_user(login)
    grid = "document.querySelector('#video-feed .feed-grid')"
    inside = """(sel) => [...document.querySelectorAll(sel)].every(e => { const b = e.getBoundingClientRect();
      return b.width === 0 || (b.left >= 0 && b.right <= innerWidth); })"""
    r = browser.drive(live.url + "/", [*video_screen(login),
        ("eval", "defaults", "[document.querySelector('#video-seconds').value,"
                             " document.querySelector('#chip-quality').textContent,"
                             " document.querySelector('#chip-smooth').getAttribute('aria-pressed'),"
                             " document.querySelector('#chip-smooth').title,"
                             " document.querySelector('#video-prompt').placeholder,"
                             " document.querySelector('#video-prompt').maxLength,"
                             " document.querySelector('#video-go').textContent]"),
        put_file("#video-file", png_of(40, 30, "teal")),
        ("wait", "document.querySelector('#video-source img')?.naturalWidth === 40"),
        ("click", "#video-go"), ("wait", clips("done", 1)),
        ("eval", "overflow", f"!({NO_OVERFLOW}) || document.querySelector('#view').scrollWidth"
                             " > document.querySelector('#view').clientWidth"),
        ("eval", "cols", f"getComputedStyle({grid}).gridTemplateColumns.split(' ').length"),
        ("eval", "aboveTabs", "document.querySelector('#video-composer').getBoundingClientRect().bottom"
                              " <= document.querySelector('#rail').getBoundingClientRect().top"),
        ("eval", "inside", f"({inside})('#video-composer .chip, #video-go, #video-source-clear, {CLIP}, {CLIP} .btn')"),
        ("click", "#chip-quality"), ("wait", "document.querySelector('#chip-quality-menu').matches(':popover-open')"),
        ("eval", "menu", f"({inside})('#chip-quality-menu .menu-option')"),
        ("eval", "qualities", "[...document.querySelectorAll('#chip-quality-menu .menu-option')].map(e => e.textContent)"),
        ("press", "Escape"), ("wait", "!document.querySelector('#chip-quality-menu').matches(':popover-open')"),
        set_value("#video-seconds", "31"), ("click", "#video-go"),
        ("wait", "document.querySelector('#video-error').textContent.length > 0"),
        ("eval", "error", "document.querySelector('#video-error').textContent"),
        ("click", "#video-source-clear"),
        ("eval", "cleared", "!document.querySelector('#video-source img[src]')"
                            " && document.querySelector('#video-file').files.length === 0")], width=390, mobile=True)
    assert not r.get("failed"), r
    v = r["values"]
    seconds, quality, smooth, smooth_text, placeholder, maxlength, go_text = v["defaults"]
    assert (seconds, smooth, maxlength, go_text) == ("5", "true", 4000, "Оживить")
    assert quality == "576p" and "32 к/с" in smooth_text            # полные слова качества — в меню
    assert "Опишите движение в кадре" in placeholder
    # вид по умолчанию — превью: на телефоне ролик во всю ширину
    assert not v["overflow"] and v["cols"] == 1 and v["aboveTabs"] and v["inside"] and v["menu"]
    assert v["qualities"] == ["Быстро 480p", "Обычно 576p", "Высоко 720p"]
    assert v["error"].startswith("Длительность") and v["cleared"]
    assert not problems(r), problems(r)


@pytest.mark.parametrize("width", [320, 390, 1280])
def test_video_selection_in_every_view(browser, live, ready_clips, width):
    login = f"vsel{width}"
    live.add_user(login)
    steps = [*video_screen(login), *make_clips(3), ("click", "#video-select"), ("wait", selecting(".video"))]
    for i, view in enumerate(("preview", "tiles", "table"), 1):   # по ролику в каждом виде, отметки копятся
        steps += [("click", "#video-view"), ("click", f"#video-view-{view}"),
                  ("wait", f"document.querySelector('#video-feed').dataset.view === '{view}'"),
                  ("click", nth(i, card=CLIP)),
                  ("eval", f"{view}Picked", picked("#video-feed")),
                  ("eval", f"{view}Viewer", "!!document.querySelector('#video-viewer')"),
                  ("eval", f"{view}Paused", f"[...document.querySelectorAll('{CLIP} video')].every(v => v.paused)"),
                  # кнопки карточки в режиме скрыты: нажатие по ним только отмечает
                  ("eval", f"{view}Shown", f"[...document.querySelectorAll('{CLIP} :is(.video-acts, .cell-act, .video-over) button')]"
                                           ".filter(b => getComputedStyle(b).visibility !== 'hidden').map(b => b.className)"),
                  ("eval", f"{view}Fits", NO_OVERFLOW)]
    steps += [("eval", "bar", "getComputedStyle(document.querySelector('.video .select-bar')).display !== 'none'"),
              ("eval", "label", text_of("#video-select-download"))]
    r = browser.drive(live.url + "/", steps, width=width, mobile=width < 760, timeout=20000)
    assert not r.get("failed"), r
    v = r["values"]
    for n, view in enumerate(("preview", "tiles", "table"), 1):
        assert len(v[f"{view}Picked"]) == n, view
        assert v[f"{view}Viewer"] is False and v[f"{view}Paused"] and v[f"{view}Fits"], view
        assert v[f"{view}Shown"] == [], (view, v[f"{view}Shown"])
    assert set(v["previewPicked"]) < set(v["tilesPicked"]) < set(v["tablePicked"])
    assert v["bar"] is (width < 760) and v["label"] == "Скачать"
    assert not problems(r), problems(r)


def test_video_selection_pauses_the_clips(browser, live, ready_clips):
    """Ролик, запущенный до режима, под слоем выделения не играет дальше (его не остановить нажатием)."""
    live.add_user("vpause")
    spy = ("eval", "spyPause", "(() => { window.pausedClips = 0;"
                               " HTMLMediaElement.prototype.pause = function () { window.pausedClips += 1; }; return true; })()")
    r = browser.drive(live.url + "/", [*video_screen("vpause"), *make_clips(2), spy,
        ("click", "#video-select"), ("wait", selecting(".video")),
        ("eval", "paused", "window.pausedClips"), ("eval", "players", f"document.querySelectorAll('{CLIP} video').length")],
        width=1280, timeout=20000)
    assert not r.get("failed"), r
    assert r["values"]["players"] == 2 and r["values"]["paused"] == 2
    assert not problems(r), problems(r)


def test_video_selection_deletes_and_downloads(browser, live, ready_clips):
    live.add_user("vseldel")
    r = browser.drive(live.url + "/", [*video_screen("vseldel"), *make_clips(3), ("eval", "all", ids("#video-feed")),
        ("click", "#video-select"), ("click", nth(1, card=CLIP)), ("click", nth(2, card=CLIP)),
        ("click", "#video-select-delete"), ("wait", is_open("#video-select-delete-dialog")),
        ("eval", "title", text_of("#video-select-delete-dialog h2")),
        ("click", "#video-select-delete-confirm"),
        ("wait", f"document.querySelectorAll('{CLIP}').length === 1 && !{selecting('.video')}"),
        ("eval", "spy", CLICKS), ("eval", "archiving", ARCHIVED),
        ("click", "#video-select"), ("click", nth(1, card=CLIP)),
        ("click", "#video-select-download"), ("wait", "window.clicked.length === 1"),
        ("eval", "href", "window.clicked[0][0]"), ("eval", "archived", "window.archived"),
        ("eval", "left", ids("#video-feed"))], width=1280, timeout=20000)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["title"] == "Удалить 2 ролика?" and v["left"] == [v["all"][2]]
    assert v["href"].startswith("/api/media/archives/") and len(v["archived"]) == 1 and len(v["archived"][0]) == 1
    assert not problems(r), problems(r)


@pytest.mark.parametrize("width", [390, 1280])
def test_video_tiles_and_table_open_the_clip_in_the_viewer(browser, live, ready_clips, width):
    login = f"vviews{width}"
    live.add_user(login)
    viewer = """(() => { const v = document.querySelector('#video-viewer video');
      return [v.getAttribute('src'), v.controls, document.querySelector('#video-viewer .viewer-meta').textContent,
        [...document.querySelectorAll('#video-viewer .viewer-actions .btn')].map(b => b.textContent)]; })()"""
    r = browser.drive(live.url + "/", [*video_screen(login),
        put_file("#video-file", png_of(48, 64, "olive")),
        ("wait", "document.querySelector('#video-source img')?.naturalWidth === 48"),
        ("click", "#video-go"), ("wait", clips("done", 1)),
        ("eval", "pressed", "document.querySelector('#video-view-preview').getAttribute('aria-checked')"),
        ("click", "#video-view"), ("click", "#video-view-tiles"), ("wait", f"document.querySelector('{CLIP} .video-open')"),
        ("eval", "tile", f"[document.querySelector('{CLIP} .card-cap').textContent, !!document.querySelector('{CLIP} video'),"
                         f" {grid_cols('#video-feed')}]"),
        ("click", f"{CLIP} .video-open"), ("wait", is_open("#video-viewer")),
        *viewer_details(width, "#video-viewer"),
        ("wait", "document.querySelectorAll('#video-viewer .chain-step').length === 2"),
        ("eval", "viewer", viewer),
        ("eval", "inside", f"[...document.querySelectorAll('#video-viewer button')].every(b => {{ const r = b.getBoundingClientRect();"
                           f" return r.left >= 0 && r.right <= innerWidth; }}) && {NO_OVERFLOW}"),
        ("eval", "spy", CLICKS), ("click", "#video-viewer .act-download"), ("wait", "window.clicked.length === 1"),
        ("eval", "download", "window.clicked[0][0]"),
        ("press", "Escape"), ("wait", "!document.querySelector('#video-viewer')"),
        ("click", "#video-view"), ("click", "#video-view-table"), ("wait", f"document.querySelector('{CLIP} .cell-prompt')"),
        ("eval", "row", f"[...document.querySelectorAll('{CLIP} .cell-meta > span')].map(s => s.textContent)"),
        ("eval", "tableFits", f"{NO_OVERFLOW} && document.querySelector('#video-feed').scrollWidth"
                              " <= document.querySelector('#video-feed').clientWidth"),
        ("eval", "tableActs", f"[...document.querySelectorAll('{CLIP} .cell-act button')]"
                              ".map(b => b.getAttribute('aria-label') || b.textContent)"),
        ("click", f"{CLIP} .cell-prompt"), ("wait", is_open("#video-viewer")),
        *viewer_details(width, "#video-viewer"),
        ("click", "#video-viewer .act-repeat"), ("wait", clips("done", 2)),
        ("click", f"{CLIP} .cell-prompt"), ("wait", is_open("#video-viewer")),
        *viewer_details(width, "#video-viewer"),
        ("click", "#video-viewer .act-delete"), ("wait", is_open("#video-delete-dialog")),
        ("click", "#video-delete-confirm"),
        ("wait", f"!document.querySelector('#video-viewer') && document.querySelectorAll('{CLIP}').length === 1"),
        ("eval", "kept", "fetch('/api/me').then(r => r.json()).then(m => m.views.video)")], width=width, mobile=width == 390)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["pressed"] == "true"
    assert v["tile"] == ["5 с", False, 6 if width == 1280 else 2]
    src, controls, meta, actions = v["viewer"]
    assert src.startswith("/api/media/") and controls and meta.startswith("Wan · 5 с · 576p · 32 к/с")
    assert actions == ["Скачать", "Поделиться", "Повторить", "Ещё варианты", "В поле", "Удалить"]
    assert v["inside"] and v["download"] == f"{src}?download=1"
    params, seed, when = v["row"]
    assert params == "Wan · 5 с · 576p · 32 к/с" and seed.startswith("seed ") and re.fullmatch(r"\d\d:\d\d · \d+:\d\d", when)
    assert v["tableFits"] and v["kept"] == "table"
    assert v["tableActs"] == ["Скачать"]
    assert any(s.startswith("DELETE /api/videos/") for s in r["sent"])
    assert not problems(r), problems(r)
