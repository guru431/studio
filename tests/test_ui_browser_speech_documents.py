from test_ui_browser import (
    ANSWERED, API, ASSISTANTS, BAR, CHAT_CHIP, CHAT_ID, CLICKS, CLIP, COPY_SPY, COUNTED_MIC, DOCX_MIME,
    EXA_KEY_SET, FAKE_MIC, FEED_READY, FOUND_PLACE, HELD_DICTATION, HELD_UPLOAD, ITEMS, Image,
    JOBS_POLLED, KICK, LAST_ANSWER, LISTS, MARK, NEWEST_DONE, NOT_ASKED, NO_OVERFLOW, OCR_MARKDOWN,
    OCR_PAGE, PNG_REAL, READY, REFRESH_VETO, SCAN_BADGE, SEARCH_PLACED, SEARCH_ROWS, SENDING,
    SLOW_FIRST_LIST, SLOW_PAGE, SLOW_PATCH, SLOW_READ, SPY, TL_BLOCKS, TL_DONE, TL_FITTED, TL_LANGS,
    TL_OUTPUT, TL_SIGN, TR_EXITS, TR_SHOWN, TR_TEXTS, TR_TXT, TURNS_SO_FAR, UNMARK_LOCAL,
    VIDEO_FEED_READY, WEB_TOGGLE, add_cloud, add_gateway, add_translator, add_voice, attach, base64,
    browser, clips, done_cards, fake_bridge, field_state, field_steps, finished_record, geo_steps, go,
    httpx, ids, io, iphone, is_open, json, known_refusals, live, live_sql, long_chat,
    made_history_then_no_connection, make_images, ocr_reply, open_new_chat, photo_screen,
    photo_translated, problems, put_audio, put_files, pytest, pytestmark, re, ready_clips, recognized,
    scan_file, search_ready, seed_list, set_value, settled, signin, spotted, text_of, time, transcribed,
    translating, translator, viewer_details, wait_for, wav_of,
)


def test_chat_chip_lists_only_checked_models_grouped_by_connection(browser, live):
    login = "chipper"
    live.add_user(login)
    check = f"""(async () => {{ const m = {API}; const s = (await m.api('GET', '/api/sections')).sections[0];
      const id = s.links[0].connection.id;
      await m.api('PUT', '/api/sections/chat/links/' + id, {{ models: ['local-gemma-abl', 'gemma4-abl'] }});
      return true; }})()"""
    r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), add_gateway(), ("eval", "check", check),
        *go("settings"), ("wait", "document.querySelector('.settings-nav')"),
        *open_new_chat(), ("click", "#model-chip"), ("wait", "document.querySelector('.model-option')"),
        ("eval", "models", "[...document.querySelectorAll('.model-option')].map(o => o.dataset.model)"),
        ("eval", "groups", "[...document.querySelectorAll('.model-group-name')].map(e => e.textContent)")])
    assert not r.get("failed"), r
    assert r["values"]["models"] == ["gemma4-abl", "local-gemma-abl"]
    assert r["values"]["groups"] == ["API (личное): Шлюз"]
    assert not problems(r), problems(r)


@pytest.mark.parametrize("width", [320, 390, 1280])
def test_mic_inserts_text_at_the_cursor(browser, live, width):
    """Текст встаёт на место курсора; идущая запись (кнопка шире, с таймером) — в рамке поля и середину поля
    не закрывает и на 320 px."""
    login = f"mic{width}"
    live.add_user(login)
    saved = live.gw.asr_reply
    live.gw.asr_reply = {"text": "кот"}
    put = """(() => { const f = document.querySelector('#photo-prompt'); f.value = 'рыжий на окне';
      f.setSelectionRange(6, 6); return f.selectionStart; })()"""
    try:
        r = browser.drive(live.url + "/", [*photo_screen(login, cards=1), ("wait", done_cards(1)),
            ("eval", "spy", SPY), ("eval", "mic", FAKE_MIC), ("eval", "put", put),
            ("click", "#photo-composer .mic"), ("wait", "document.querySelector('#photo-composer .mic.on')"),
            ("eval", "recording", field_state("#photo-prompt")),
            ("click", "#photo-composer .mic"),
            ("wait", "document.querySelector('#photo-prompt').value === 'рыжий кот на окне'"),
            ("eval", "sent", "window.sentForms.length"),
            ("eval", "overflow", f"!({NO_OVERFLOW})"),
            # микрофон есть и в окне «Изменить», в чате и в видео
            ("click", NEWEST_DONE), ("wait", is_open("#viewer")), *viewer_details(width), ("click", "#viewer .act-edit"),
            ("wait", "document.querySelector('#editor .mic')"), ("press", "Escape"),
            *go("chat"), ("wait", "document.querySelector('#composer .mic')"),
            *go("video"), ("wait", "document.querySelector('#video-composer .mic')")],
            width=width, mobile=width < 760)
    finally:
        live.gw.asr_reply = saved
    assert not r.get("failed"), r
    assert r["values"]["sent"] == 0 and not r["values"]["overflow"]
    # [.mic.on в рамке, «очистить» в рамке, «очистить» скрыт, середина поля — поле, EN скрыт]
    assert r["values"]["recording"] == [True, True, False, True, False], r["values"]["recording"]
    assert not problems(r), problems(r)


def test_mic_inserts_at_the_new_cursor_when_the_field_was_edited_while_recording(browser, live):
    """Поле правили, пока шла запись: курсор на момент нажатия устарел — текст встаёт по нынешнему."""
    login = "micedit"
    live.add_user(login)
    saved = live.gw.asr_reply
    live.gw.asr_reply = {"text": "кот"}
    put = """(() => { const f = document.querySelector('#photo-prompt'); f.value = 'рыжий на окне';
      f.setSelectionRange(6, 6); return f.selectionStart; })()"""
    edit = """(() => { const f = document.querySelector('#photo-prompt'); f.value = 'большой рыжий на окне';
      f.setSelectionRange(14, 14); return true; })()"""
    try:
        r = browser.drive(live.url + "/", [*photo_screen(login, cards=1), ("wait", done_cards(1)),
            ("eval", "mic", FAKE_MIC), ("eval", "put", put),
            ("click", "#photo-composer .mic"), ("wait", "document.querySelector('#photo-composer .mic.on')"),
            ("eval", "edit", edit), ("click", "#photo-composer .mic"),
            ("wait", "document.querySelector('#photo-prompt').value !== 'большой рыжий на окне'"),
            ("eval", "value", "document.querySelector('#photo-prompt').value")], width=1280)
    finally:
        live.gw.asr_reply = saved
    assert not r.get("failed"), r
    assert r["values"]["value"] == "большой рыжий кот на окне"
    assert not problems(r), problems(r)


def test_mic_stops_when_its_section_or_form_goes_away(browser, live):
    """Запись голоса не переживает свой раздел и своё окно: микрофон отпущен, звук не уходит, а
    повторное нажатие, пока браузер спрашивает разрешение, второй записи не начинает."""
    login = "micgone"
    live.add_user(login)
    double = "(() => { const b = document.querySelector('#photo-composer .mic'); b.click(); b.click(); return true; })()"
    r = browser.drive(live.url + "/", [*photo_screen(login, cards=1), ("wait", done_cards(1)), ("eval", "mic", COUNTED_MIC),
        ("eval", "double", double), ("wait", "document.querySelector('#photo-composer .mic.on')"),
        ("eval", "asked", "window.mics"),
        *go("chat"), ("wait", "window.stopped === 1 && document.querySelector('#composer .mic')"),
        # ушли из раздела, пока браузер спрашивал разрешение: микрофон отпущен сразу после ответа
        ("eval", "early", "(() => { document.querySelector('#composer .mic').click(); location.hash = '#/photo'; return true; })()"),
        ("wait", f"window.stopped === 2 && {FEED_READY}"),
        # окно «Изменить» закрыто во время записи
        ("click", NEWEST_DONE), ("wait", is_open("#viewer")), ("click", "#viewer .act-edit"),
        ("wait", "document.querySelector('#editor .mic')"), ("click", "#editor .mic"),
        ("wait", "document.querySelector('#editor .mic.on')"), ("click", "#editor .dialog-close"),
        ("wait", "window.stopped === 3"),
        # образец голоса в настройках: окно закрыто во время записи
        *go("settings/speech"), ("wait", "document.querySelector('#voice-add')"),
        ("click", "#voice-add"), ("wait", is_open("#voice-dialog")), ("click", "#voice-record"),
        ("wait", "document.querySelector('#voice-record').textContent === 'Остановить'"),
        ("click", "#voice-dialog .dialog-close"), ("wait", "window.stopped === 4"),
        ("eval", "on", settled("document.querySelectorAll('.mic.on').length", 500)), ("idle",)])
    assert not r.get("failed"), r
    assert r["values"]["asked"] == 1 and r["values"]["on"] == 0
    assert not any(s in ("POST /api/dictation", "POST /api/voices") for s in r["sent"]), r["sent"]
    assert not problems(r), problems(r)


def test_mic_without_permission_says_so(browser, live):
    live.add_user("nomic")
    deny = """(() => { navigator.mediaDevices.getUserMedia = async () => {
      throw new DOMException('denied', 'NotAllowedError'); }; return true; })()"""
    r = browser.drive(live.url + "/", [*photo_screen("nomic"), ("eval", "deny", deny),
        ("click", "#photo-composer .mic"),
        ("wait", "document.querySelector('#photo-composer .mic-error').textContent.length > 0"),
        ("eval", "words", "document.querySelector('#photo-composer .mic-error').textContent")])
    assert not r.get("failed"), r
    assert "разрешения на микрофон" in r["values"]["words"]


def test_mic_cancels_recording_and_recognition_and_says_there_is_no_model_before_recording(browser, live):
    """«×» за микрофоном и Escape отменяют запись без распознавания; «×» во время распознавания обрывает запрос, текст
    не встаёт и слов ошибки нет. Без модели голосового ввода запись не начинается: слова со ссылкой на настройки."""
    login = "miccancel"
    live.add_user(login)
    mic, x = "#photo-composer .mic", "#photo-composer .mic-cancel"
    prompt = "document.querySelector('#photo-prompt')"
    state = f"""[!!document.querySelector('{mic}.on'), !document.querySelector('{x}').hidden,
      document.querySelector('{x}').getAttribute('aria-label'), {prompt}.value,
      document.querySelector('#photo-composer .mic-error').textContent]"""
    r = browser.drive(live.url + "/", [*photo_screen(login), ("eval", "mic", COUNTED_MIC), set_value("#photo-prompt", "кот"),
        ("click", mic), ("wait", f"document.querySelector('{mic}.on')"), ("eval", "recording", state),
        ("click", x), ("wait", f"!document.querySelector('{mic}.on') && window.stopped === 1"),
        ("eval", "dropped", state),
        ("click", mic), ("wait", f"document.querySelector('{mic}.on')"), ("press", "Escape"),
        ("wait", f"!document.querySelector('{mic}.on') && window.stopped === 2"),
        ("eval", "held", HELD_DICTATION),
        ("click", mic), ("wait", f"document.querySelector('{mic}.on')"), ("click", mic),
        ("wait", f"document.querySelector('{mic}.busy')"), ("eval", "sending", state),
        ("click", x), ("wait", f"window.aborted && !document.querySelector('{mic}.busy')"),
        ("eval", "aborted", state),
        # без модели голосового ввода: раздел снят в настройках — запись не начинается
        ("eval", "off", f"""(async () => {{ const m = {API}; const s = await m.api('GET', '/api/sections');
          for (const link of s.sections.find(x => x.id === 'dictation').links)
            await m.api('DELETE', '/api/sections/dictation/links/' + link.connection.id);
          await m.loadMe(); return m.me.capabilities.dictation; }})()"""),
        ("click", mic), ("wait", "document.querySelector('#photo-composer .mic-error a')"),
        ("eval", "nomodel", "[document.querySelector('#photo-composer .mic-error').textContent,"
                            " document.querySelector('#photo-composer .mic-error a').getAttribute('href'), window.mics]")])
    assert not r.get("failed"), r
    v = r["values"]
    assert v["recording"] == [True, True, "Отменить запись", "кот", ""]
    assert v["dropped"] == [False, False, "Отменить распознавание", "кот", ""]
    assert v["sending"] == [False, True, "Отменить распознавание", "кот", ""]
    assert v["aborted"] == [False, False, "Отменить распознавание", "кот", ""]
    assert v["nomodel"] == ["Модель голосового ввода не выбрана — открыть настройки", "#/settings/input", 3]
    assert "POST /api/dictation" not in r["sent"]
    assert not problems(r), problems(r)


@pytest.mark.parametrize("width", [320, 390, 1280])
def test_every_field_has_the_mic_and_clear_inside(browser, live, width):
    """Чат, фото, «Изменить», видео, озвучка, поиск: микрофон и «очистить» — в рамке поля, «очистить» виден
    только при тексте и очищает поле с фокусом в нём; середина поля значками не закрыта; EN фото — при тексте."""
    login = f"fields{width}"
    live.add_user(login)
    mobile = width < 760
    r = browser.drive(live.url + "/", [*photo_screen(login, cards=1), ("wait", done_cards(1)),
        *field_steps("photo", "#photo-prompt", "#photo-composer"),
        ("click", NEWEST_DONE), ("wait", is_open("#viewer")), *viewer_details(width),
        ("click", "#viewer .act-edit"), ("wait", is_open("#editor")),
        *field_steps("editor", "#edit-prompt", "#editor"), ("press", "Escape"), ("wait", f"!{is_open('#editor')}"),
        *open_new_chat(mobile), ("wait", "document.querySelector('#chats').getBoundingClientRect().right <= 0"
                                         " || innerWidth > 760"),     # выдвижная панель списка уехала
        *field_steps("chat", "#chat-input", "#composer"),
        *go("video"), ("wait", "document.querySelector('#video-prompt')"),
        *field_steps("video", "#video-prompt", "#video-composer"),
        *go("speech"), ("wait", "document.querySelector('#speech-text')"),
        *field_steps("speech", "#speech-text", "#speech-composer"),
        *go("search"), ("wait", "document.querySelector('#search-q')"),
        *field_steps("search", "#search-q", ".search-page"),
        ("eval", "noNote", "!document.querySelector('.mic-note')"),
        ("eval", "overflow", f"!({NO_OVERFLOW})")], width=width, mobile=mobile, height=900)
    assert not r.get("failed"), r
    v = r["values"]
    for name in ("photo", "editor", "chat", "video", "speech", "search"):
        en = name == "photo" or None
        assert v[f"{name}-empty"] == [True, True, True, True, en], name
        assert v[f"{name}-typed"] == [True, True, False, True, en and False], name
        assert v[f"{name}-cleared"] == ["", True, True], name
    assert v["noNote"] and not v["overflow"]
    assert not problems(r), problems(r)


@pytest.mark.parametrize("width", [320, 390])
def test_composer_bars_keep_the_main_button_on_the_last_row(browser, live, width):
    """320 и 390 px: у чата «Интернет», «Рассуждение» и ↑ — одной строкой (слова кнопок — только в подписях);
    у фото, видео и озвучки главная кнопка справа на строке последнего чипа; поля seed нет; у чипа качества —
    название параметра."""
    login = f"bars{width}"
    live.add_user(login)
    local = f"""(async () => {{ const m = {API};
      const chat = (await m.api('GET', '/api/sections')).sections.find(x => x.id === 'chat');
      const link = chat.links.find(l => l.connection.kind === 'srvllm');
      await m.api('PUT', '/api/sections/chat/links/' + link.connection.id, {{ models: ['local-gemma-abl'] }});
      return true; }})()"""
    line = """[...document.querySelectorAll('#web-toggle, #think-toggle, #send')].map(e => {
      const b = e.getBoundingClientRect(); return Math.round(b.top + b.height / 2); })"""
    words = "[...document.querySelectorAll('#web-toggle, #think-toggle')].map(e => [e.getAttribute('aria-label'), e.offsetWidth < 50])"
    r = browser.drive(live.url + "/", [*photo_screen(login),
        ("eval", "photo", f"({BAR})('#photo-go')"),
        ("eval", "photoSeed", "!!document.querySelector('#chip-seed, #photo-seed')"),
        ("eval", "sizeChip", text_of("#chip-size")),
        *go("video"), ("wait", "document.querySelector('#video-model option')"),
        ("eval", "video", f"({BAR})('#video-go')"),
        ("eval", "videoSeed", "!!document.querySelector('#chip-vseed, #video-seed')"),
        ("eval", "videoChips", "[document.querySelector('#chip-quality').textContent,"
                               " document.querySelector('#chip-smooth').textContent, document.querySelector('#chip-smooth').title]"),
        ("eval", "qualityName", "[document.querySelector('#chip-quality').getAttribute('aria-label'),"
                                " document.querySelector('#chip-quality').title]"),
        ("click", "#chip-quality"), ("click", "#chip-quality-menu [data-value=high]"),
        ("eval", "qualityHigh", "[document.querySelector('#chip-quality').textContent,"
                                " document.querySelector('#chip-quality').getAttribute('aria-label')]"),
        *go("speech"), ("wait", "document.querySelector('#chip-voice, #speech-add-voice:not([hidden])')"),
        ("eval", "speech", f"({BAR})('#speech-go')"),
        ("eval", "exa", EXA_KEY_SET), ("eval", "local", local),
        *open_new_chat(mobile=True),
        ("wait", "!document.querySelector('#think-toggle').hidden && !document.querySelector('#web-toggle').hidden"),
        ("eval", "chat", line), ("eval", "words", words),
        ("eval", "goHeight", "document.querySelector('#send').offsetHeight"),
        ("eval", "overflow", f"!({NO_OVERFLOW})")], width=width, mobile=True)
    assert not r.get("failed"), r
    v = r["values"]
    for name in ("photo", "video", "speech"):
        gap, overlap, height = v[name]
        assert gap <= 4 and overlap <= 1 and height == 34, (name, v[name])
    assert not v["photoSeed"] and not v["videoSeed"] and v["sizeChip"] == "Портрет"
    quality, smooth, smooth_title = v["videoChips"]
    assert quality == "576p" and smooth == "плавно" and "32 к/с" in smooth_title
    assert v["qualityName"] == ["Качество: Обычно 576p"] * 2
    assert v["qualityHigh"] == ["720p", "Качество: Высоко 720p"]
    assert len(v["chat"]) == 3 and max(v["chat"]) - min(v["chat"]) <= 2, v["chat"]
    assert v["words"] == [["Интернет", True], ["Рассуждение", True]]
    assert v["goHeight"] == 34 and not v["overflow"]
    assert not problems(r), problems(r)


@pytest.mark.parametrize("width", [320, 390])
def test_one_line_fields_keep_their_height_and_clear_sends_input(browser, live, width):
    """Чат, фото, видео: с первой буквой появляется «очистить» над скрепкой и микрофоном (у чата — вместо
    «Разговора»), рамка поля не меняет высоту, значки в рамке, середина поля свободна. «Очистить» шлёт `input`: поле чата сжимается
    обратно, счётчик озвучки — «0 / 200 000», поиск — снова в ожидании."""
    login = f"oneline{width}"
    live.add_user(login)
    tall = """(() => { const f = document.querySelector('#chat-input'); f.value = 'кот '.repeat(80);
      f.dispatchEvent(new Event('input', { bubbles: true })); return Math.round(f.getBoundingClientRect().height); })()"""
    chat_height = "Math.round(document.querySelector('#chat-input').getBoundingClientRect().height)"
    speech = f"[document.querySelector('#speech-text').value, {text_of('#speech-count')}]"
    state = "document.querySelector('#search-results').dataset.state"
    r = browser.drive(live.url + "/", [*photo_screen(login),
        *geo_steps("photo", "#photo-prompt", "#photo-composer"),
        *open_new_chat(mobile=True), ("wait", "document.querySelector('#chats').getBoundingClientRect().right <= 0"),
        *geo_steps("chat", "#chat-input", "#composer"),
        ("eval", "chatTall", tall), ("click", "#composer .field-clear"), ("eval", "chatBack", chat_height),
        *go("video"), ("wait", "document.querySelector('#video-prompt')"),
        *geo_steps("video", "#video-prompt", "#video-composer"),
        *go("speech"), ("wait", "document.querySelector('#speech-add-voice:not([hidden])')"),
        ("type", "#speech-text", "кот"), ("eval", "speechTyped", speech),
        ("click", "#speech-composer .field-clear"), ("eval", "speechCleared", speech),
        *go("search"), ("wait", "document.querySelector('#search-q')"),
        ("type", "#search-q", "кот"), ("wait", f"{state} === 'ready'"),
        ("click", ".search-page .field-clear"), ("wait", f"{state} === 'idle'"),
        ("eval", "searchCleared", "document.querySelector('#search-q').value"),
        ("eval", "overflow", f"!({NO_OVERFLOW})")], width=width, mobile=True, height=760)
    assert not r.get("failed"), r
    v = r["values"]
    # у чата пустое поле держит ещё «Разговор»: с первой буквой его место занимает «очистить» — значков столько же
    for name, idle, tools in (("photo", 2, 3), ("chat", 2, 3), ("video", 2, 3)):
        empty, typed, cleared = v[f"{name}-empty"], v[f"{name}-typed"], v[f"{name}-cleared"]
        # Начальные три строки держат колонку кнопок и не прыгают после первой буквы.
        assert 72 <= empty[0] <= 76, (name, empty)
        hint, height = v[f"{name}-hint"]
        assert name == "chat" or hint <= height, (name, v[f"{name}-hint"], empty)
        assert abs(typed[0] - empty[0]) <= 1 and cleared[0] == empty[0], (name, empty, typed, cleared)
        assert empty[1:4] == [idle, True, True] and typed[1:4] == [tools, True, True], (name, empty, typed)
    assert v["chatTall"] > v["chat-empty"][4] + 20 and abs(v["chatBack"] - v["chat-empty"][4]) <= 1, (v["chatTall"], v["chatBack"])
    assert v["speechTyped"] == ["кот", "3 / 200 000"]
    assert v["speechCleared"] == ["", "0 / 200 000"]
    assert v["searchCleared"] == "" and not v["overflow"]
    assert not problems(r), problems(r)


@pytest.mark.parametrize("width,scale", [(320, 1), (390, 1), (390, 1.5)])
def test_photo_and_video_heads_fit_the_phone(browser, live, width, scale):
    """Действия «Фото» и «Видео» слева от обновления, видимое название целиком во вкладке ниже."""
    login = f"heads{width}-{scale}"
    live.add_user(login)
    head = """((root) => { const h = document.querySelector(root + ' .head');
      const t = h.querySelector('.section-tabs a[aria-current=page]');
      const refresh = document.querySelector('#refresh-app').getBoundingClientRect();
      const kids = [...h.querySelectorAll('.group-head-actions button')].filter(e => e.offsetWidth);
      return [t.textContent, t.scrollWidth <= t.clientWidth && t.getBoundingClientRect().top >= refresh.bottom,
        h.querySelector('.select-btn').offsetWidth, kids.every(e => e.getBoundingClientRect().right <= refresh.left)]; })"""
    font = f"document.documentElement.style.setProperty('--font-scale', '{scale}'); true"
    r = browser.drive(live.url + "/", [*photo_screen(login), ("eval", "font", font), ("eval", "photo", f"({head})('.photo')"),
        *go("video"), ("wait", VIDEO_FEED_READY), ("eval", "video", f"({head})('.video')")],
        width=width, mobile=True)
    assert not r.get("failed"), r
    assert r["values"]["photo"] == ["Фото", True, 34, True], r["values"]["photo"]
    assert r["values"]["video"] == ["Видео", True, 34, True], r["values"]["video"]
    assert not problems(r), problems(r)


@pytest.mark.parametrize("width", [390, 1280])
def test_transcribe_uploads_and_reads_by_speakers(browser, live, width):
    login = f"tr{width}"
    live.add_user(login)
    r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), add_gateway(),
        *go("settings"), ("wait", "document.querySelector('.settings-nav')"),
        *go("transcribe"), ("wait", "document.querySelector('#transcribe-add input')"),
        ("wait", "document.querySelector('#tr-model').options.length === 3"), set_value('#tr-model', '1'),
        put_audio("#transcribe-add input", wav_of(1.0)),
        ("wait", "document.querySelectorAll('.tr-view .tr-turn').length === 2"),
        ("eval", "who", "[...document.querySelectorAll('.tr-view .tr-who')].map(e => e.textContent)"),
        ("eval", "meta", "document.querySelector('.tr-view .tr-meta').textContent"),
        ("eval", "audio", "document.querySelector('.tr-view audio.tr-audio').getAttribute('src').startsWith('/api/media/')"),
        ("eval", "item", "document.querySelector('.tr-item[data-state=done]').textContent"),
        ("eval", "group", "document.querySelector('.tr-group').textContent"),
        ("eval", "copy", COPY_SPY), ("click", "#tr-copy"), ("wait", "window.copied"),
        ("eval", "copied", "window.copied"),
        ("eval", "spy", CLICKS), ("click", "#tr-download"), ("click", ".tr-formats [data-format=docx]"),
        ("wait", "window.clicked.length === 1"), ("eval", "clicked", "window.clicked[0]"),
        ("eval", "overflow", f"!({NO_OVERFLOW})")], width=width, mobile=width == 390)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["who"] == ["Собеседник 1 · 00:00", "Собеседник 2 · 00:03"]
    assert live.gw.asr_requests[-1].url.params["model"] == "small"
    assert "собеседников: 2" in v["meta"] and v["audio"] and "Звонок.wav" in v["item"]
    assert v["group"] == "Сегодня"                     # подпись дня — dayTitle ленты (с годом, если не текущий)
    assert v["copied"].startswith("Собеседник 1 · 00:00\nЗдравствуйте.")
    assert v["clicked"][0].endswith("/export?format=docx&lang=ru") and v["clicked"][1]
    assert not v["overflow"]
    assert not problems(r), problems(r)


def test_transcribe_retries_using_the_saved_recording(browser, live):
    login = "trretry"
    live.add_user(login)
    selected = "document.querySelector('.tr-item[aria-current=true]')"
    player = "document.querySelector('.tr-view audio').getAttribute('src')"
    r = browser.drive(live.url + "/", [*transcribed(login),
        ("eval", "original", f"window.original = {selected}.dataset.id"),
        ("eval", "audio", player), ("click", "#tr-retry"),
        ("wait", "!document.querySelector('#tr-retry-confirm').disabled"),
        ("eval", "choice", "document.querySelector('#tr-retry-model option').textContent"),
        set_value('#tr-retry-model', '1'),
        ("click", "#tr-retry-confirm"),
        ("wait", f"{selected}?.dataset.id && {selected}.dataset.id !== window.original"),
        ("wait", "document.querySelectorAll('.tr-view .tr-turn').length === 2"),
        ("eval", "new_audio", player)], timeout=20000)
    assert not r.get("failed"), r
    assert r["values"]["audio"] == r["values"]["new_audio"]
    assert "WhisperX" in r["values"]["choice"]
    assert live.gw.asr_requests[-1].url.params["model"] == "small"
    assert sum(p == "POST /api/transcripts" for p in r["sent"]) == 1
    assert not problems(r), problems(r)


@pytest.mark.parametrize("width", [390, 1280])
def test_transcribe_uploads_several_files_and_renames_a_record(browser, live, width):
    """Несколько файлов одним выбором уходят по одному; первый отказ (не звук) останавливает пачку и называет
    неотправленные. «Переименовать» меняет имя в списке и заголовке, расширение остаётся."""
    login = f"trmany{width}"
    live.add_user(login)
    wav = base64.b64encode(wav_of(1.0)).decode()
    pick = f"""(() => {{ const bytes = Uint8Array.from(atob('{wav}'), c => c.charCodeAt(0)); const dt = new DataTransfer();
      for (const [name, type] of [['Первая.wav', 'audio/wav'], ['Вторая.wav', 'audio/wav'], ['notes.txt', 'text/plain'],
                                  ['Четвёртая.wav', 'audio/wav']]) dt.items.add(new File([bytes], name, {{ type }}));
      const input = document.querySelector('#transcribe-add input'); input.files = dt.files;
      input.dispatchEvent(new Event('change', {{ bubbles: true }})); return input.multiple; }})()"""
    r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), add_gateway(),
        *go("transcribe"), ("wait", "document.querySelector('#transcribe-add input')"),
        ("eval", "multiple", pick),
        ("wait", "document.querySelector('.tr-error').textContent.includes('notes.txt')"),
        ("wait", "document.querySelectorAll('.tr-item').length === 2"),
        ("eval", "error", "document.querySelector('.tr-error').textContent"),
        ("eval", "items", "[...document.querySelectorAll('.tr-item')].map(e => e.textContent)"),
        ("wait", "document.querySelectorAll('.tr-view .tr-turn').length === 2"),
        ("click", "#tr-rename"), ("wait", is_open("#tr-rename-dialog")),
        ("eval", "field", "document.querySelector('#tr-rename-dialog [name=name]').value"),
        set_value("#tr-rename-dialog [name=name]", "Планёрка"), ("click", "#tr-rename-dialog-save"),
        ("wait", "!document.querySelector('#tr-rename-dialog')"),
        ("wait", "document.querySelector('.tr-item[aria-current=true]')?.textContent.includes('Планёрка.wav')"),
        ("eval", "title", "document.querySelector('.recognition-title').textContent"),
        ("eval", "fits", NO_OVERFLOW)], width=width, mobile=width == 390)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["multiple"] is True
    assert "Не отправлены: notes.txt, Четвёртая.wav" in v["error"] and "Первая.wav" not in v["error"]
    assert any("Первая.wav" in i for i in v["items"]) and any("Вторая.wav" in i for i in v["items"])
    assert v["field"] in ("Первая", "Вторая") and v["title"] == "Планёрка.wav" and v["fits"]
    assert not known_refusals(problems(r), 415), problems(r)


def test_transcribe_can_cancel_while_waiting_for_unlock(browser, live):
    live.add_user("trcancel")
    lock = """(async () => {
        const {hooks} = await import('/static/js/api.js');
        hooks.locked = () => new Promise(resolve => { window.unlockUpload = resolve; });
        Object.defineProperties(window.held, {
          status: {value: 423}, responseText: {value: JSON.stringify({detail: {code: 'screen_locked'}})}
        });
        window.held.dispatchEvent(new Event('loadend'));
        window.held = null;
        return true;
    })()"""
    r = browser.drive(live.url + "/", [*signin("trcancel"), ("wait", READY), add_gateway(),
        *go("transcribe"), ("wait", "document.querySelector('#transcribe-add input')"),
        ("eval", "spy", HELD_UPLOAD), put_audio("#transcribe-add input", wav_of(1.0)),
        ("wait", "window.held"), ("eval", "locked", lock), ("wait", "window.unlockUpload"),
        ("click", "#transcribe-cancel"), ("wait", "document.querySelector('.tr-sending').hidden"),
        ("eval", "unlock", "window.unlockUpload(); true"),
        ("eval", "cancelled", "!window.held && !document.querySelector('#transcribe-upload').disabled")],
        width=320, mobile=True)
    assert not r.get("failed"), r
    assert r["values"]["cancelled"]


def test_transcribe_upload_shows_progress_on_the_phone_and_cancels_after_coming_back(browser, live):
    """Телефон: ход загрузки виден над видом записи (список спрятан), уход из раздела и возврат его не теряют,
    «Отменить загрузку» обрывает её словами, кнопка снова доступна."""
    login = "trheld"
    live.add_user(login)
    r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), add_gateway(),
        *go("transcribe"), ("wait", "document.querySelector('#transcribe-add input')"),
        ("eval", "spy", HELD_UPLOAD), put_audio("#transcribe-add input", wav_of(1.0)),
        ("wait", "document.querySelector('#transcribe-progress').textContent.includes('37%')"),
        ("eval", "first", SENDING),
        *go("settings"), ("wait", "document.querySelector('.settings-nav')"),
        *go("transcribe"), ("wait", "document.querySelector('#transcribe-progress')?.textContent.includes('37%')"),
        ("eval", "back", SENDING),
        ("click", "#transcribe-cancel"), ("wait", "document.querySelector('.tr-sending').hidden"),
        ("eval", "error", "document.querySelector('.tr-error').textContent"),
        ("eval", "free", "document.querySelector('#transcribe-upload').disabled")], width=390, mobile=True)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["first"] == ["Загружаю запись · 37%", True, True] and v["back"] == v["first"]
    assert v["error"] == "Загрузка отменена." and v["free"] is False
    assert "POST /api/transcripts" not in r["sent"]
    assert not problems(r), problems(r)


@pytest.mark.parametrize("width", [390, 1280])
def test_transcribe_edits_names_seeks_and_exports(browser, live, width):
    """«Править» → текст реплики → «Сохранить»; «Имена» → «Иван»; выгрузка TXT — с ними; нажатие по
    реплике ставит плеер на её начало и подсвечивает её; «Сбросить правки» — исходное распознавание."""
    login = f"tredit{width}"
    live.add_user(login)
    r = browser.drive(live.url + "/", [*transcribed(login),
        ("click", "#tr-edit"), ("wait", "document.querySelectorAll('.tr-edit-text').length === 2"),
        set_value(".tr-turn[data-index='1'] .tr-edit-text", "Добрый вечер."),
        ("eval", "marked", "!document.querySelector(\".tr-turn[data-index='1'] .tr-mark\").hidden"),
        ("click", "#tr-save"), ("wait", "!document.querySelector('.tr-edit-text')"),
        ("click", "#tr-names"), ("wait", is_open("#tr-names-dialog")),
        set_value("#tr-names-dialog input[data-label='Собеседник 1']", "Иван"),
        ("click", "#tr-names-save"), ("wait", "!document.querySelector('#tr-names-dialog')"),
        ("eval", "who", "[...document.querySelectorAll('.tr-view .tr-who')].map(e => e.textContent)"),
        ("eval", "texts", TR_TEXTS), ("eval", "txt", TR_TXT),
        ("eval", "fits", NO_OVERFLOW),
        ("click", ".tr-turn[data-index='1'] .tr-text"),
        ("wait", "Math.abs(document.querySelector('audio.tr-audio').currentTime - 3) < 0.3"),
        ("wait", "document.querySelector('.tr-turn[aria-current=true]')?.dataset.index === '1'"),
        ("click", "#tr-edit"), set_value(".tr-turn[data-index='1'] .tr-turn-speaker", "Собеседник 1"),
        ("click", "#tr-save"), ("wait", "!document.querySelector('.tr-turn-speaker')"),
        ("eval", "reassigned", "document.querySelector(\".tr-turn[data-index='1'] .tr-who\").textContent"),
        ("click", "#tr-reset"), ("wait", is_open("#tr-reset-dialog")), ("click", "#tr-reset-confirm"),
        ("wait", "!document.querySelector('#tr-reset')"),
        ("eval", "after", TR_TEXTS),
        ("eval", "who_after", "document.querySelector('.tr-view .tr-who').textContent"),
        ("click", "#tr-source-delete"), ("wait", is_open("#tr-source-dialog")),
        ("click", "#tr-source-confirm"), ("wait", "!document.querySelector('#tr-source-delete')"),
        ("eval", "afterDrop", TR_TEXTS), ("click", "#tr-edit"),
        ("wait", "document.querySelector('.tr-turn-speaker')"),
        ("eval", "noAudio", "document.querySelector('.tr-turn[data-index=\"1\"] .tr-who').textContent")],
        width=width, mobile=width == 390)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["marked"] is True and v["fits"] is True
    assert v["who"] == ["Иван · 00:00", "Собеседник 2 · 00:03"] and v["texts"] == ["Здравствуйте.", "Добрый вечер."]
    assert v["txt"] == "Иван · 00:00\nЗдравствуйте.\n\nСобеседник 2 · 00:03\nДобрый вечер.\n"
    assert v["reassigned"] == "Иван · 00:03"
    assert v["after"] == ["Здравствуйте.", "Добрый день."] and v["who_after"] == "Собеседник 1 · 00:00"
    assert v["afterDrop"] == ["Здравствуйте.", "Добрый день."]
    assert "00:03" in v["noAudio"] and "null" not in v["noAudio"]
    assert not problems(r), problems(r)


def test_transcribe_edit_hides_the_exits_seeks_by_the_time_and_a_late_save_keeps_the_pick(browser, live):
    """Время реплики — кнопка (перемотка и с клавиатуры), и в правке тоже. Во время правки нет «Копировать»,
    «Скачать» и «В чат». «Сохранить», а пока PATCH идёт, выбрана другая запись: ответ вид не забирает, правка —
    на сервере. Запись, которую браузер не играет (здесь — без файла), — слова под плеером."""
    login = "trlate"
    other = seed_list(live, "transcribe", live.add_user(login), 1)[0]
    player = "document.querySelector('audio.tr-audio')"
    unplayable = "document.querySelector('.tr-unplayable')"
    r = browser.drive(live.url + "/", [*transcribed(login),
        ("eval", "seek", """(() => { const b = document.querySelector(".tr-turn[data-index='1'] .tr-seek");
          b.focus(); b.click(); return [b.tagName, b.type, document.activeElement === b, b.textContent]; })()"""),
        ("wait", f"Math.abs({player}.currentTime - 3) < 0.3"),
        ("eval", "who", "document.querySelector(\".tr-turn[data-index='1'] .tr-who\").textContent"),
        ("eval", "playable", f"{unplayable}.hidden"),
        ("click", "#tr-edit"), ("wait", "document.querySelectorAll('.tr-edit-text').length === 2"),
        ("eval", "editing", TR_EXITS),
        # в правке время — та же кнопка: плеер встал на 5 с, нажатие по 00:00 — на начало
        ("eval", "park", f"(() => {{ {player}.pause(); {player}.currentTime = 5; return true; }})()"),
        ("wait", f"Math.abs({player}.currentTime - 5) < 0.3"),
        ("click", ".tr-turn[data-index='0'] .tr-seek"), ("wait", f"{player}.currentTime < 2.5"),
        set_value(".tr-turn[data-index='1'] .tr-edit-text", "Добрый вечер."),
        ("eval", "spy", SLOW_PATCH), ("click", "#tr-save"),
        ("click", f".tr-item[data-id='{other}']"),
        ("wait", "document.querySelector('.recognition-title').textContent === 'Запись 0' && window.patched"),
        ("eval", "shown", TR_SHOWN),
        ("wait", f"{unplayable} && !{unplayable}.hidden"),
        ("click", f".tr-item:not([data-id='{other}'])"),
        ("wait", "document.querySelector('.recognition-title').textContent === 'Звонок.wav'"),
        ("eval", "texts", TR_TEXTS), ("eval", "after", TR_EXITS)], timeout=20000)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["seek"] == ["BUTTON", "button", True, "00:03"] and v["who"] == "Собеседник 2 · 00:03"
    assert v["playable"] is True
    assert v["editing"] == [False, False, False] and v["after"] == [True, True, True]
    assert v["shown"] == ["Запись 0", other]
    assert v["texts"] == ["Здравствуйте.", "Добрый вечер."]
    assert not known_refusals(problems(r), 404), problems(r)      # плеер записи без файла (строка — без media)


def test_transcribe_keeps_text_typed_while_a_previous_edit_is_saving(browser, live):
    live.add_user("tr-patch")
    selector = ".tr-turn[data-index='1'] .tr-edit-text"
    r = browser.drive(live.url + "/", [*transcribed("tr-patch"),
        ("click", "#tr-edit"), ("wait", f"document.querySelector({json.dumps(selector)})"),
        set_value(selector, "Первое исправление."),
        ("eval", "spy", SLOW_PATCH), ("click", "#tr-save"),
        set_value(selector, "Второе исправление."), ("wait", "window.patched"),
        ("eval", "kept", f"document.querySelector({json.dumps(selector)})?.value"),
        ("click", "#tr-save"), ("wait", "!document.querySelector('.tr-edit-text')"),
        ("eval", "saved", TR_TEXTS)])
    assert not r.get("failed"), r
    assert r["values"]["kept"] == "Второе исправление."
    assert r["values"]["saved"][-1] == "Второе исправление."


def test_transcribe_link_does_not_take_a_record_picked_meanwhile(browser, live):
    """#/transcribe?id=<A>, а пока идёт первый список, загрузили запись: она и остаётся выбранной."""
    login = "trwanted"
    wanted = seed_list(live, "transcribe", live.add_user(login), 1)[0]
    r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), add_gateway(), *go("settings"),
        ("wait", "document.querySelector('.settings-nav')"),
        ("eval", "spy", SLOW_FIRST_LIST), ("eval", "go", f"location.hash = '#/transcribe?id={wanted}'"),
        ("wait", "document.querySelector('#transcribe-add input')"),
        put_audio("#transcribe-add input", wav_of(1.0)),
        ("wait", "document.querySelector('.recognition-title').textContent === 'Звонок.wav'"),
        ("wait", "window.slow"),
        ("eval", "shown", "document.querySelector('.recognition-title').textContent")], timeout=20000)
    assert not r.get("failed"), r
    assert r["values"]["shown"] == "Звонок.wav"
    assert not known_refusals(problems(r), 404), problems(r)


@pytest.mark.parametrize("width", [390, 1280])
def test_transcript_to_chat_with_the_local_model_and_back(browser, live, width):
    """«В чат ▾» → «Составить итоги»: новый диалог с вложением «Звонок.txt» (число знаков, текст по
    нажатию) и вопросом, модель — локальная по умолчанию, ничего не отправлено; после отправки —
    ссылка «к записи» открывает эту расшифровку."""
    login = f"trchat{width}"
    live.add_user(login)
    r = browser.drive(live.url + "/", [*transcribed(login, 1.0),
        ("eval", "tid", "document.querySelector('.tr-item').dataset.id"),
        ("click", "#tr-chat"), ("click", ".tr-chat-menu [data-ask=summary]"),
        ("wait", CHAT_CHIP), ("eval", "hash", "location.hash"),
        ("eval", "chip", "document.querySelector('#composer .att-chip').textContent"),
        ("eval", "question", "document.querySelector('#chat-input').value"),
        ("wait", "document.querySelector('#model-chip').textContent.includes('local-gemma-abl')"),
        ("eval", "ready", "!document.querySelector('#send').disabled && !document.querySelector('#model-note').textContent"),
        ("click", "#composer .att-open"), ("wait", is_open("#att-text-dialog")),
        ("eval", "shown", "document.querySelector('#att-text-dialog .att-text').textContent"),
        ("eval", "tokens", "document.querySelector('#att-text-dialog p').textContent"),
        ("click", "#att-text-dialog .dialog-close"), ("wait", "!document.querySelector('#att-text-dialog')"),
        ("eval", "fits", NO_OVERFLOW), ("eval", "before", TURNS_SO_FAR),
        ("click", "#send"), ("wait", ANSWERED), ("wait", "document.querySelector('#messages .att-source')"),
        ("click", "#messages .att-source"),
        ("wait", "location.hash === '#/transcribe' && document.querySelectorAll('.tr-view .tr-turn').length === 2"),
        ("eval", "back", "[document.querySelector('.tr-item[aria-current=true]').dataset.id,"
                         " document.querySelector('.recognition-title').textContent]")],
        width=width, mobile=width == 390)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["hash"] == "#/chat?new=1" and "Звонок.txt" in v["chip"] and "зн." in v["chip"]
    assert v["question"] == "Составь краткие итоги этой записи: о чём говорили и к чему пришли."
    assert v["ready"] is True and v["fits"] is True and v["before"] == 0
    assert v["shown"].startswith("Расшифровка «Звонок.wav»") and "Собеседник 1 · 00:00\nЗдравствуйте." in v["shown"]
    assert "тыс. токенов" in v["tokens"]
    content = live.gw.chat_requests[-1]["messages"][-1]["content"]
    assert live.gw.chat_requests[-1]["model"] == "local-gemma-abl"
    assert content.startswith('<document name="Звонок.txt">\nРасшифровка «Звонок.wav»') and content.endswith(v["question"])
    assert v["back"] == [v["tid"], "Звонок.wav"]          # ?id выбрал запись и ушёл из адреса (как «Открыть» в «В работе»)
    assert not problems(r), problems(r)


def test_transcript_to_chat_keeps_the_unsent_chat_draft(browser, live):
    """Набранный и не отправленный текст чата не пропадает от «В чат ▾»: «Составить итоги» дописывает вопрос
    после него, «Обсудить в чате» поле не трогает."""
    login = "trdraft"
    live.add_user(login)
    field = "document.querySelector('#chat-input')"
    r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), add_gateway(),
        *go("chat"), ("wait", field), set_value("#chat-input", "Мой черновик"),
        *go("transcribe"), ("wait", "document.querySelector('#transcribe-add input')"),
        put_audio("#transcribe-add input", wav_of(1.0)),
        ("wait", "document.querySelectorAll('.tr-view .tr-turn').length === 2"),
        ("click", "#tr-chat"), ("click", ".tr-chat-menu [data-ask=summary]"),
        ("wait", CHAT_CHIP), ("eval", "summary", f"{field}.value"),
        *go("transcribe"), ("wait", "document.querySelector('.tr-item')"), ("click", ".tr-item"),
        ("wait", "document.querySelector('#tr-chat')"),
        ("click", "#tr-chat"), ("click", ".tr-chat-menu [data-ask=discuss]"),
        ("wait", CHAT_CHIP), ("eval", "discuss", f"{field}.value")])
    assert not r.get("failed"), r
    v = r["values"]
    assert v["summary"] == "Мой черновик\n\nСоставь краткие итоги этой записи: о чём говорили и к чему пришли."
    assert v["discuss"] == v["summary"]
    assert not problems(r), problems(r)


def test_transcript_to_chat_without_a_local_model_asks_first(browser, live):
    """В чате отмечена только облачная роль шлюза: модель не выбрана и «Отправить» закрыто; после
    явного выбора — окно «уйдёт во внешний сервис», и только «Отправить» в нём шлёт ход."""
    live.add_user("trcloud")
    r = browser.drive(live.url + "/", [*transcribed("trcloud", 1.0),
        ("eval", "cloud_only", f"""(async () => {{ const m = {API}; const s = await m.api('GET', '/api/sections');
          const link = s.sections.find(x => x.id === 'chat').links[0];
          await m.api('PUT', '/api/sections/chat/links/' + link.connection.id, {{ models: ['gemma4-abl'] }});
          return true; }})()"""),
        ("click", "#tr-chat"), ("click", ".tr-chat-menu [data-ask=tasks]"),
        ("wait", CHAT_CHIP),
        ("wait", "document.querySelector('#model-chip').textContent.includes('модель не выбрана')"),
        ("eval", "locked", "[document.querySelector('#send').disabled, document.querySelector('#model-note').textContent]"),
        ("click", "#model-chip"), ("click", "#model-menu .model-option[data-model='gemma4-abl']"),
        ("eval", "open", "[document.querySelector('#send').disabled, document.querySelector('#model-note').textContent]"),
        ("click", "#send"), ("wait", is_open("#external-dialog")),
        ("eval", "asked", "document.querySelector('#external-dialog p').textContent"),
        ("eval", "before", TURNS_SO_FAR),
        ("click", "#external-confirm"), ("wait", ANSWERED)])
    assert not r.get("failed"), r
    v = r["values"]
    assert v["locked"] == [True, "Запись уйдёт во внешний сервис — выберите модель"] and v["open"] == [False, ""]
    assert v["asked"] == "Расшифровка уйдёт во внешний сервис «Шлюз» — отправить?" and v["before"] == 0
    assert live.gw.chat_requests[-1]["model"] == "gemma4-abl"
    assert live.gw.chat_requests[-1]["messages"][-1]["content"].endswith("сроки, если названы.")
    assert not problems(r), problems(r)


def test_transcript_in_the_chat_history_asks_once_per_cloud_model(browser, live):
    """Расшифровка ушла локальной модели. Её сняли с отметки — диалог на ней ходит без вопроса (признак
    сервера `local`, а не отмеченные модели). Смена модели на облачную — окно «уйдёт во внешний сервис»
    и для хода без нового вложения; после подтверждения — без окна, и «Ответить заново» тоже."""
    live.add_user("trhist")
    sent = len(live.gw.chat_requests)
    r = browser.drive(live.url + "/", [*transcribed("trhist", 1.0),
        ("click", "#tr-chat"), ("click", ".tr-chat-menu [data-ask=summary]"), ("wait", CHAT_CHIP),
        ("wait", "document.querySelector('#model-chip').textContent.includes('local-gemma-abl')"),
        ("click", "#send"), ("wait", f"{ASSISTANTS} === 1 && {ANSWERED}"), ("wait", CHAT_ID),
        ("eval", "unmark", UNMARK_LOCAL),
        ("eval", "reload", "location.reload()"),
        ("wait", f"performance.getEntriesByType('navigation')[0].type === 'reload' && {READY}"),
        ("wait", f"{ASSISTANTS} === 1 && {ANSWERED}"),
        ("type", "#chat-input", "Ещё"), ("click", "#send"),
        ("wait", f"{ASSISTANTS} === 2 && {ANSWERED}"), ("eval", "local", NOT_ASKED),
        ("click", "#model-chip"), ("click", "#model-menu .model-option[data-model='gemma4-abl']"),
        ("wait", "document.querySelector('#model-chip').textContent.includes('gemma4-abl')"),
        ("type", "#chat-input", "Облаку"), ("click", "#send"), ("wait", is_open("#external-dialog")),
        ("eval", "asked", "document.querySelector('#external-dialog p').textContent"),
        ("eval", "before", TURNS_SO_FAR),
        ("click", "#external-confirm"), ("wait", f"{ASSISTANTS} === 3 && {ANSWERED}"),
        ("type", "#chat-input", "Ещё облаку"), ("click", "#send"),
        ("wait", f"{ASSISTANTS} === 4 && {ANSWERED}"), ("eval", "again", NOT_ASKED),
        ("click", "#messages .msg.assistant:last-child .msg-retry"),
        ("wait", f"{TURNS_SO_FAR} === 4 && {ANSWERED}"), ("eval", "retried", NOT_ASKED)], timeout=20000)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["local"] and v["again"] and v["retried"] and v["before"] == 1
    assert v["asked"] == "Расшифровка уйдёт во внешний сервис «Шлюз» — отправить?"
    assert [q["model"] for q in live.gw.chat_requests[sent:]] == [
        "local-gemma-abl", "local-gemma-abl", "gemma4-abl", "gemma4-abl", "gemma4-abl"]
    assert not problems(r), problems(r)


def test_chat_internet_transcript_asks_before_exa(browser, live):
    """Расшифровка в диалог локальной модели с включённым «Интернетом» и ключом Exa: окно «могут уйти в
    Exa», ход — только после «Отправить» в нём; следующий ход того же диалога — без окна."""
    live.add_user("trweb")
    r = browser.drive(live.url + "/", [*transcribed("trweb", 1.0), ("eval", "exa", EXA_KEY_SET),
        ("click", "#tr-chat"), ("click", ".tr-chat-menu [data-ask=summary]"), ("wait", CHAT_CHIP),
        ("wait", "document.querySelector('#model-chip').textContent.includes('local-gemma-abl')"),
        ("wait", f"{WEB_TOGGLE} && !{WEB_TOGGLE}.hidden"), ("click", "#web-toggle"),
        ("click", "#send"), ("wait", is_open("#web-dialog")),
        ("eval", "asked", "document.querySelector('#web-dialog p').textContent"),
        ("eval", "before", TURNS_SO_FAR), ("eval", "external", NOT_ASKED),
        ("click", "#web-confirm"), ("wait", f"{ASSISTANTS} === 1 && {ANSWERED}"),
        ("eval", "web", f"""(async () => {{ const m = {API};
          return (await m.api('GET', '/api/chats/' + location.hash.split('/')[2])).chat.web; }})()"""),
        ("type", "#chat-input", "Ещё"), ("click", "#send"),
        ("wait", f"{ASSISTANTS} === 2 && {ANSWERED}"), ("eval", "again", "!document.querySelector('#web-dialog')")])
    assert not r.get("failed"), r
    v = r["values"]
    assert v["asked"] == "Запросы, составленные из расшифровки, могут уйти во внешние сервисы — отправить?"
    assert v["before"] == 0 and v["external"] and v["web"] is True and v["again"]
    assert not problems(r), problems(r)


def test_chat_internet_and_a_cloud_model_ask_in_turn(browser, live):
    """Расшифровка, нелокальная модель и «Интернет» с ключом Exa: сначала окно внешнего сервиса, затем окно
    Exa, ход — одним запросом после обоих."""
    live.add_user("trboth")
    r = browser.drive(live.url + "/", [*transcribed("trboth", 1.0), ("eval", "exa", EXA_KEY_SET),
        ("eval", "unmark", UNMARK_LOCAL),
        ("click", "#tr-chat"), ("click", ".tr-chat-menu [data-ask=tasks]"), ("wait", CHAT_CHIP),
        ("click", "#model-chip"), ("click", "#model-menu .model-option[data-model='gemma4-abl']"),
        ("wait", f"{WEB_TOGGLE} && !{WEB_TOGGLE}.hidden"), ("click", "#web-toggle"),
        ("click", "#send"), ("wait", is_open("#external-dialog")), ("eval", "first", "!document.querySelector('#web-dialog')"),
        ("click", "#external-confirm"), ("wait", is_open("#web-dialog")),
        ("eval", "before", TURNS_SO_FAR),
        ("click", "#web-confirm"), ("wait", f"{ASSISTANTS} === 1 && {ANSWERED}"),
        ("eval", "turns", TURNS_SO_FAR)])
    assert not r.get("failed"), r
    v = r["values"]
    assert v["first"] and v["before"] == 0 and v["turns"] == 1
    assert live.gw.chat_requests[-1]["model"] == "gemma4-abl" and live.gw.chat_requests[-1].get("tools")
    assert not problems(r), problems(r)


def test_transcript_to_chat_that_fails_leaves_the_sections_default(browser, live):
    """Вложение из расшифровки не создалось (запись удалили): чип — умолчание раздела, а не «модель не
    выбрана»: сообщение без вложения уйдёт в диалог с этим умолчанием."""
    live.add_user("trgone")
    r = browser.drive(live.url + "/", [*transcribed("trgone", 1.0),
        ("eval", "gone", f"""(async () => {{ const m = {API}; const id = document.querySelector('.tr-item').dataset.id;
          await m.api('DELETE', '/api/transcripts/' + id); window.gone = id; return id; }})()"""),
        ("eval", "unmark", UNMARK_LOCAL),
        ("eval", "go", "location.hash = '#/chat?transcript=' + window.gone + '&ask=summary'"),
        ("wait", "document.querySelector('#chat-error')?.textContent"),
        ("wait", "document.querySelector('#model-chip').textContent.includes('gemma4-abl')"),
        ("eval", "open", "[document.querySelector('#send').disabled, document.querySelector('#model-note').textContent]")])
    assert not r.get("failed"), r
    assert r["values"]["open"] == [False, ""]
    assert not known_refusals(problems(r), 404), problems(r)


@pytest.mark.parametrize("width", [390, 1280])
def test_ocr_uploads_photos_and_pages_through_scan_and_text(browser, live, ocr_reply, width):
    """Два фото одним выбором — один документ из двух страниц: слева (на телефоне — сверху) картинка
    страницы, справа текст с HTML-таблицей; «›» — вторая страница; нажатие на картинку — окно просмотра."""
    from scans import photo
    login = f"ocr{width}"
    live.add_user(login)
    r = browser.drive(live.url + "/", [*recognized(login, [("Договор.png", photo("PNG", (800, 600))),
                                                           ("Лист 2.png", photo("PNG", (600, 800)))]),
        ("eval", "item", "document.querySelector('.ocr-item[data-state=done]').textContent"),
        ("eval", "title", "document.querySelector('.recognition-title').textContent"),
        ("eval", "meta", "document.querySelector('.ocr-meta').textContent"),
        ("eval", "page1", OCR_PAGE),
        ("wait", "document.querySelector('img.ocr-scan')?.complete && document.querySelector('img.ocr-scan').naturalWidth > 0"),
        ("eval", "scan1", "document.querySelector('img.ocr-scan').naturalWidth"),
        ("eval", "cells", "[...document.querySelectorAll('.ocr-text td')].map(e => e.textContent)"),
        ("eval", "unsafe", "[document.querySelectorAll('.ocr-view script').length, window.pwned || 0,"
                           " [...document.querySelectorAll('.ocr-text a')].some(a => a.href.startsWith('javascript'))]"),
        ("eval", "placed", """(() => { const s = document.querySelector('.ocr-scan').getBoundingClientRect();
          const t = document.querySelector('.ocr-text').getBoundingClientRect();
          return [s.bottom <= t.top + 0.5, s.right <= t.left + 0.5]; })()"""),
        ("eval", "fits", NO_OVERFLOW),
        ("eval", "prev", "document.querySelector('#ocr-prev').disabled"),
        ("click", "#ocr-next"), ("wait", f"{OCR_PAGE} === 'страница 2 из 2'"),
        ("wait", "document.querySelector('img.ocr-scan')?.complete && document.querySelector('img.ocr-scan').naturalWidth === 600"),
        ("eval", "next", "document.querySelector('#ocr-next').disabled"),
        ("click", "img.ocr-scan"), ("wait", is_open("#ocr-viewer")),
        ("eval", "viewer", "document.querySelector('#ocr-viewer img').getAttribute('src').startsWith('/api/media/')"),
        ("click", "#ocr-viewer .viewer-close"), ("wait", "!document.querySelector('#ocr-viewer')")],
        width=width, mobile=width == 390)
    assert not r.get("failed"), r
    v = r["values"]
    assert "Договор.png" in v["item"] and "2 стр." in v["item"] and v["title"] == "Договор.png"
    assert v["meta"].startswith("2 страницы · ")
    assert v["page1"] == "страница 1 из 2" and v["scan1"] == 800 and v["prev"] is True and v["next"] is True
    assert v["cells"] == ["Офис", "38,5"] and v["unsafe"] == [0, 0, False]
    assert v["placed"] == ([True, False] if width == 390 else [False, True])   # телефон — над текстом, иначе — слева
    assert v["fits"] is True and v["viewer"] is True
    assert not problems(r), problems(r)


def test_ocr_renames_a_document_keeping_its_pages(browser, live, ocr_reply):
    from scans import photo
    live.add_user("ocrren")
    r = browser.drive(live.url + "/", [*recognized("ocrren", [("IMG_2231.png", photo("PNG"))]),
        ("click", "#ocr-rename"), ("wait", is_open("#ocr-rename-dialog")),
        ("eval", "field", "document.querySelector('#ocr-rename-dialog [name=name]').value"),
        set_value("#ocr-rename-dialog [name=name]", ""), ("click", "#ocr-rename-dialog-save"),
        ("wait", "document.querySelector('#ocr-rename-dialog .error:not([data-for])').textContent.length > 0"),
        set_value("#ocr-rename-dialog [name=name]", "Счёт за март"), ("click", "#ocr-rename-dialog-save"),
        ("wait", "!document.querySelector('#ocr-rename-dialog')"),
        ("eval", "item", "document.querySelector('.ocr-item').textContent"),
        ("eval", "title", "document.querySelector('.recognition-title').textContent"),
        ("eval", "pages", "!!document.querySelector('.ocr-text td')")], width=390, mobile=True)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["field"] == "IMG_2231" and "Счёт за март.png" in v["item"] and v["title"] == "Счёт за март.png"
    assert v["pages"] is True
    assert not known_refusals(problems(r), 422), problems(r)


def test_ocr_download_and_to_chat(browser, live, ocr_reply):
    """«Скачать ▾» — .txt, .md, .docx, с таблицей — ещё .xlsx и .csv (ссылка на выгрузку); «Копировать» — весь текст по страницам;
    «В чат ▾» — четыре просьбы, нажатие ведёт в #/chat?ocr=<id>&ask=<просьба> (вложение — Task 8 чата)."""
    from scans import photo
    live.add_user("ocrdl")
    r = browser.drive(live.url + "/", [*recognized("ocrdl", [("Счёт.png", photo("PNG"))]),
        ("eval", "sid", "document.querySelector('.ocr-item').dataset.id"),
        ("eval", "pager", "!!document.querySelector('#ocr-page')"),
        ("eval", "copy", COPY_SPY), ("click", "#ocr-copy"), ("wait", "window.copied"),
        ("eval", "copied", "window.copied"),
        ("eval", "spy", CLICKS), ("click", "#ocr-download"),
        ("eval", "formats", "[...document.querySelectorAll('.ocr-formats [data-format]')].map(b => b.dataset.format)"),
        ("click", ".ocr-formats [data-format=md]"),
        ("wait", "window.clicked.length === 1"), ("eval", "clicked", "window.clicked[0]"),
        ("click", "#ocr-chat"),
        ("eval", "asks", "[...document.querySelectorAll('.ocr-chat-menu [data-ask]')].map(b => [b.dataset.ask, b.textContent])"),
        ("eval", "hashes", "(() => { window.hashes = []; addEventListener('hashchange', (e) => window.hashes.push("
                           "new URL(e.newURL).hash)); return true; })()"),
        ("click", ".ocr-chat-menu [data-ask=translate]"), ("wait", "window.hashes.length"),
        ("eval", "went", "window.hashes[0]"),
        ("wait", f"{CHAT_CHIP}?.textContent === 'Счёт.md'"),
        ("eval", "chat", "[location.hash, document.querySelector('#chat-input').value]")])
    assert not r.get("failed"), r
    v = r["values"]
    assert v["pager"] is False                                       # одна страница — без листалки
    assert v["copied"] == f"## Страница 1\n\n{OCR_MARKDOWN}\n"
    assert v["formats"] == ["txt", "md", "docx", "pdf", "xlsx", "csv"]                # в документе таблица — 05:I4
    assert v["clicked"] == [f"/api/ocr/{v['sid']}/export?format=md&lang=ru", True]
    assert v["asks"] == [
        ["discuss", "Обсудить в чате"],
        ["summary", "Кратко пересказать"],
        ["translate", "Перевести"],
        ["handwriting", "Разобрать рукописную запись"],
    ]
    assert v["went"] == f"#/chat?ocr={v['sid']}&ask=translate"
    assert v["chat"] == ["#/chat?new=1", "Переведи этот документ на русский"]
    assert not problems(r), problems(r)


def test_chat_scan_shows_progress_then_answers(browser, live):
    """Скан в чате через сервер: ответ ждёт распознавания — над ним плашка «📄 Распознаю скан · стр. N из M»
    (событие SSE `ocr`); ушли в «Фото» и вернулись — плашка на месте; перезагрузка — плашка из `ocr` сообщения
    (опрос идущего ответа); распознали — ответ модели, плашки нет, модели ушёл распознанный текст."""
    import state
    live.add_user("scanner")
    live.gw.ocr_hold = lambda request: state.DB.execute(
        "SELECT 1 FROM chats WHERE title = 'скан виден'").fetchone() is None
    try:
        r = browser.drive(live.url + "/", [*signin("scanner"), ("wait", READY), add_gateway(),
            *go("settings"), ("wait", "document.querySelector('.settings-nav')"), *open_new_chat(),
            ("wait", "document.querySelector('#model-chip').textContent.includes('local-gemma-abl')"),
            attach(scan_file()), ("wait", "document.querySelector('#composer .att-chip')"),
            ("type", "#chat-input", "О чём документ?"), ("press", "Enter"),
            ("wait", f"{SCAN_BADGE}?.includes('Распознаю скан')"),
            ("eval", "own", f"[{SCAN_BADGE}, !!{LAST_ANSWER}.querySelector('.web-badge .spin'),"
                            f" {LAST_ANSWER}.querySelector('.msg-meta').textContent]"),
            ("eval", "cid", "window.cid = location.hash"),
            *go("photo"), ("wait", "document.querySelector('#photo-feed')"),
            ("eval", "back", "location.hash = window.cid"),
            ("wait", f"{SCAN_BADGE}?.includes('Распознаю скан')"),
            ("eval", "again", SCAN_BADGE),
            ("eval", "reload", "location.reload()"),          # поток SSE открыт — страница не затихнет, ("idle",) нельзя
            ("wait", f"performance.getEntriesByType('navigation')[0].type === 'reload' && {READY}"),
            ("wait", f"{SCAN_BADGE}?.includes('Распознаю скан')"),
            ("eval", "other", SCAN_BADGE),
            ("eval", "seen", MARK % "скан виден"),
            ("wait", f"{ANSWERED} && {LAST_ANSWER}.querySelector('.md').textContent.trim() === 'Здравствуйте!'"),
            ("eval", "after", f"[{LAST_ANSWER}.querySelector('.web-badge').hidden,"
                              " document.querySelector('#messages .msg.user .att').textContent]")])
    finally:
        live.gw.ocr_hold = False
    assert not r.get("failed"), r
    v = r["values"]
    assert v["own"] == ["📄 Распознаю скан · стр. 1 из 2", True, ""]
    assert v["again"] == "📄 Распознаю скан · стр. 1 из 2"
    assert v["other"] == "📄 Распознаю скан · стр. 1 из 2"
    assert v["after"][0] is True and "скан.pdf" in v["after"][1]
    content = live.gw.chat_requests[-1]["messages"][-1]["content"]
    assert content.startswith('<document name="скан.pdf">') and "Текст страницы." in content
    assert content.endswith("О чём документ?")
    assert not problems(r), problems(r)


def test_chat_scan_on_a_direct_connection_waits_in_the_page(browser, live):
    """Прямое подключение: сервер на ход с неготовым сканом отвечает 409 `not_ready` — под полем «скан ещё
    распознаётся — отправлю, когда будет готов», страница повторяет ход сама; распознали — ответ облака по
    распознанному тексту, ход ушёл один раз."""
    import state
    live.add_user("scandirect")
    live.gw.ocr_hold = lambda request: state.DB.execute(
        "SELECT 1 FROM chats WHERE title = 'скан прямой'").fetchone() is None
    sent = len(live.cloud.chat_requests)
    try:
        r = browser.drive(live.url + "/", [*signin("scandirect"), ("wait", READY), add_gateway(), add_cloud(live.cloud),
            *go("settings"), ("wait", "document.querySelector('.settings-nav')"), *open_new_chat(),
            ("click", "#model-chip"), ("wait", "document.querySelector('.model-option[data-model=\"cloud-chat\"]')"),
            ("click", ".model-option[data-model=\"cloud-chat\"]"),
            ("wait", "document.querySelector('#model-chip').textContent.includes('cloud-chat')"),
            attach(scan_file()), ("wait", "document.querySelector('#composer .att-chip')"),
            ("type", "#chat-input", "О чём документ?"), ("press", "Enter"),
            ("wait", "document.querySelector('#chat-error').textContent"),
            ("eval", "waiting", "[document.querySelector('#chat-error').textContent,"
                                " document.querySelector('#chat-input').value,"
                                " document.querySelectorAll('#composer .att-chip').length]"),
            ("eval", "seen", MARK % "скан прямой"),
            ("wait", f"{ANSWERED} && {LAST_ANSWER}.querySelector('.md').textContent.trim() === 'Облако на связи.'"),
            ("eval", "after", "[document.querySelector('#chat-error').textContent,"
                              " document.querySelectorAll('#composer .att-chip').length]")])
    finally:
        live.gw.ocr_hold = False
    assert not r.get("failed"), r
    v = r["values"]
    assert v["waiting"] == ["скан ещё распознаётся — отправлю, когда будет готов", "О чём документ?", 1]
    assert v["after"] == ["", 0]
    assert len(live.cloud.chat_requests) == sent + 1
    content = live.cloud.chat_requests[-1]["messages"][-1]["content"]
    assert content.startswith('<document name="скан.pdf">') and "Текст страницы." in content
    assert not known_refusals(problems(r), 409), problems(r)


def test_direct_chat_scan_deadline_keeps_the_draft(browser, live):
    import ocr
    uid = live.add_user("scandeadline")
    live.gw.ocr_hold = True
    deadline = """(() => {
      const timeout = AbortSignal.timeout;
      AbortSignal.timeout = ms => timeout.call(AbortSignal, ms === 30 * 60 * 1000 ? 0 : ms);
      return true;
    })()"""
    sent = len(live.cloud.chat_requests)
    try:
        r = browser.drive(live.url + "/", [*signin("scandeadline"), ("wait", READY), add_gateway(), add_cloud(live.cloud),
            *go("settings"), ("wait", "document.querySelector('.settings-nav')"), *open_new_chat(),
            ("click", "#model-chip"), ("wait", """document.querySelector('.model-option[data-model="cloud-chat"]')"""),
            ("click", '.model-option[data-model="cloud-chat"]'),
            ("wait", "document.querySelector('#model-chip').textContent.includes('cloud-chat')"),
            attach(scan_file()), ("wait", "document.querySelector('#composer .att-chip')"),
            ("eval", "timeout", deadline), ("type", "#chat-input", "О чём документ?"), ("press", "Enter"),
            ("wait", "document.querySelector('#chat-error').textContent.includes('Ожидание скана завершено')"),
            ("eval", "kept", "[document.querySelector('#chat-input').value,"
                             " document.querySelectorAll('#composer .att-chip').length]")])
    finally:
        live.gw.ocr_hold = False
        # Истечение срока в браузере не отменяет OCR. Обе страницы должны получить
        # свои ответы до того, как следующий тест задаст ошибку в общем шлюзе.
        wait_for(lambda: uid not in ocr.RUNNERS)
    assert not r.get("failed"), r
    assert r["values"]["kept"] == ["О чём документ?", 1]
    assert len(live.cloud.chat_requests) == sent


def test_chat_scan_failure_words_stay_after_a_reload(browser, live):
    """Скан не распознан: под ответом — слова причины, и после перезагрузки тоже, а не «ответ не получен»
    (ревью M1)."""
    import chat
    live.add_user("scanfail")
    live.gw.ocr_replies = [(500, {"error": {"message": "внутренняя ошибка"}})]
    live.gw.ocr_hold = lambda request: not chat.STREAMS          # отказ — когда ход уже ждёт скан
    meta = f"{LAST_ANSWER}?.querySelector('.msg-meta')?.textContent"
    try:
        r = browser.drive(live.url + "/", [*signin("scanfail"), ("wait", READY), add_gateway(),
            *go("settings"), ("wait", "document.querySelector('.settings-nav')"), *open_new_chat(),
            ("wait", "document.querySelector('#model-chip').textContent.includes('local-gemma-abl')"),
            attach(scan_file()), ("wait", "document.querySelector('#composer .att-chip')"),
            ("type", "#chat-input", "О чём документ?"), ("press", "Enter"),
            ("wait", f"{meta}?.startsWith('скан не распознан')"),
            ("eval", "live", meta),
            ("eval", "reload", "location.reload()"),
            ("wait", f"performance.getEntriesByType('navigation')[0].type === 'reload' && {READY}"),
            ("wait", f"{meta}?.startsWith('скан не распознан')"),
            ("eval", "after", f"[{meta}, {LAST_ANSWER}.querySelector('.md').textContent]")])
    finally:
        live.gw.ocr_replies = []
        live.gw.ocr_hold = False
    assert not r.get("failed"), r
    v = r["values"]
    assert v["live"].startswith("скан не распознан: ") and v["after"] == [v["live"], ""]


def test_chat_scan_wait_is_dropped_when_the_field_changes(browser, live):
    """Прямое подключение ждёт скан, а человек дописал вопрос: ожидание снято, «скан ещё распознаётся…»
    убрано, и по готовности скана ход сам не уходит — уходит по «Отправить», с новым текстом (ревью M6)."""
    import state
    live.add_user("scanedit")
    live.gw.ocr_hold = lambda request: state.DB.execute(
        "SELECT 1 FROM chats WHERE title = 'скан правят'").fetchone() is None
    sent = len(live.cloud.chat_requests)
    quiet = (f"(async () => {{ for (;;) {{ const {{ items }} = await {API}.api('GET', '/api/ocr');"
             " if (items[0] && items[0].state === 'done') break; await new Promise(r => setTimeout(r, 50)); }"
             " await new Promise(r => setTimeout(r, 3500));"
             " return [document.querySelectorAll('#messages .msg').length,"
             " document.querySelector('#chat-error').textContent]; })()")
    try:
        r = browser.drive(live.url + "/", [*signin("scanedit"), ("wait", READY), add_gateway(), add_cloud(live.cloud),
            *go("settings"), ("wait", "document.querySelector('.settings-nav')"), *open_new_chat(),
            ("click", "#model-chip"), ("wait", "document.querySelector('.model-option[data-model=\"cloud-chat\"]')"),
            ("click", ".model-option[data-model=\"cloud-chat\"]"),
            ("wait", "document.querySelector('#model-chip').textContent.includes('cloud-chat')"),
            attach(scan_file()), ("wait", "document.querySelector('#composer .att-chip')"),
            ("type", "#chat-input", "О чём документ?"), ("press", "Enter"),
            ("wait", "document.querySelector('#chat-error').textContent"),
            ("type", "#chat-input", " Кратко."),
            ("eval", "edited", "[document.querySelector('#chat-error').textContent,"
                               " document.querySelector('#chat-input').value]"),
            ("eval", "seen", MARK % "скан правят"),
            ("eval", "quiet", quiet),
            ("press", "Enter"),
            ("wait", f"{ANSWERED} && {LAST_ANSWER}.querySelector('.md').textContent.trim() === 'Облако на связи.'")])
    finally:
        live.gw.ocr_hold = False
    assert not r.get("failed"), r
    v = r["values"]
    assert v["edited"] == ["", "О чём документ? Кратко."]
    assert v["quiet"] == [0, ""]                                       # скан готов, а ход сам не ушёл
    assert len(live.cloud.chat_requests) == sent + 1
    content = live.cloud.chat_requests[-1]["messages"][-1]["content"]
    assert "Текст страницы." in content and content.endswith("О чём документ? Кратко.")
    assert not known_refusals(problems(r), 409), problems(r)


def test_chat_retry_waits_for_a_scan_from_the_history(browser, live):
    """Ход через сервер остановили посреди распознавания (скан ещё отменяется), выбрали облако и перечитали
    диалог: у вложения истории — не «0 зн.». «Ответить заново» — 409 `not_ready`: страница опрашивает этот
    документ (только состояние), а не шлёт ход раз в 3 с; набор следующего вопроса ожидание повтора не
    снимает; скан кончился — повтор уходит сам, один раз, поле остаётся."""
    import state
    live.add_user("scanretry")
    live.gw.ocr_hold = lambda request: state.DB.execute(
        "SELECT 1 FROM chats WHERE title = 'скан повтор'").fetchone() is None
    sent = len(live.cloud.chat_requests)
    init = ("window.calls = []; const fetch0 = window.fetch; window.fetch = function (url, opts) {"
            " window.calls.push(`${(opts && opts.method) || 'GET'} ${url}`); return fetch0.apply(this, arguments); };")
    quiet = ("(async () => { const from = window.calls.length; await new Promise(r => setTimeout(r, 3500));"
             " return window.calls.slice(from); })()")
    # страница ушла в шлюз: остановленный раньше документ отменился бы сразу, не дожидаясь шлюза
    sent_page = (f"(async () => {{ for (;;) {{ const {{ items }} = await {API}.api('GET', '/api/ocr');"
                 " if (items[0] && items[0].detail.startsWith('распознаю')) return true;"
                 " await new Promise(r => setTimeout(r, 50)); } })()")
    try:
        r = browser.drive(live.url + "/", [*signin("scanretry"), ("wait", READY), add_gateway(), add_cloud(live.cloud),
            *go("settings"), ("wait", "document.querySelector('.settings-nav')"), *open_new_chat(),
            ("wait", "document.querySelector('#model-chip').textContent.includes('local-gemma-abl')"),
            attach(scan_file()), ("wait", "document.querySelector('#composer .att-chip')"),
            ("type", "#chat-input", "О чём документ?"), ("press", "Enter"),
            ("wait", f"{SCAN_BADGE}?.includes('Распознаю скан')"), ("eval", "page", sent_page),
            ("click", "#stop"), ("wait", ANSWERED),
            ("click", "#model-chip"), ("wait", "document.querySelector('.model-option[data-model=\"cloud-chat\"]')"),
            ("click", ".model-option[data-model=\"cloud-chat\"]"),
            ("wait", "document.querySelector('#model-chip').textContent.includes('cloud-chat')"),
            ("eval", "reload", "location.reload()"),
            ("wait", f"performance.getEntriesByType('navigation')[0].type === 'reload' && {READY} && {ANSWERED}"),
            ("eval", "label", "document.querySelector('#messages .msg.user .att').textContent"),
            ("click", "#messages .msg.assistant:last-child .msg-retry"),
            ("wait", "document.querySelector('#chat-error').textContent"),
            ("type", "#chat-input", "Следующий вопрос"),
            ("eval", "typed", "document.querySelector('#chat-error').textContent"),
            ("eval", "quiet", quiet),
            ("eval", "seen", MARK % "скан повтор"),
            ("wait", f"{ANSWERED} && {LAST_ANSWER}.querySelector('.md').textContent.trim() === 'Облако на связи.'"),
            ("eval", "field", "document.querySelector('#chat-input').value")], init=init)
    finally:
        live.gw.ocr_hold = False
    assert not r.get("failed"), r
    v = r["values"]
    assert "скан.pdf" in v["label"] and "зн." not in v["label"]
    assert v["typed"] == "скан ещё распознаётся — отправлю, когда будет готов"
    assert not [c for c in v["quiet"] if c.startswith("POST") and c.endswith("/turns")], v["quiet"]
    assert [c for c in v["quiet"] if c.startswith("GET /api/ocr/") and c.endswith("?brief=1")], v["quiet"]
    assert v["field"] == "Следующий вопрос"
    assert len(live.cloud.chat_requests) == sent + 1
    content = live.cloud.chat_requests[-1]["messages"][-1]["content"]
    assert content.startswith('<document name="скан.pdf">') and content.endswith("О чём документ?")
    assert not known_refusals(problems(r), 409), problems(r)


@pytest.mark.parametrize("width", [320, 1280])
def test_voice_is_added_in_settings(browser, live, width):
    login = f"voicer{width}"
    live.add_user(login, theme="dark" if width == 320 else "light")
    dialog = "#voice-dialog"
    r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), add_gateway(),
        *go("settings/speech"), ("wait", "document.querySelector('#voice-add')"),
        ("click", "#voice-add"), ("wait", is_open(dialog)),
        ("type", f"{dialog} [name=name]", "Мой голос"),
        put_audio(f"{dialog} input[type=file]", wav_of(6.0), "sample.wav"),
        ("wait", f"document.querySelector('{dialog} [name=text]').value === 'распознано' && "
                 "!document.querySelector('#voice-save').disabled"),
        ("type", f"{dialog} [name=text]", "Привет, это образец моего голоса."),
        ("eval", "fits", NO_OVERFLOW),
        ("click", "#voice-save"), ("wait", f"!{is_open(dialog)} && document.querySelector('.voice')"),
        ("eval", "voice", "document.querySelector('.voice').textContent"),
        ("click", ".voice .voice-delete"), ("wait", is_open("#voice-delete-dialog")),
        ("eval", "confirm", "document.querySelector('#voice-delete-dialog p').textContent"),
        ("click", "#voice-delete-dialog .dialog-close"),
        ("wait", "document.activeElement === document.querySelector('.voice .voice-delete')"),
        ("click", ".voice .voice-delete"), ("click", "#voice-delete-confirm"),
        ("wait", "!document.querySelector('.voice')")],
        width=width, mobile=width == 320)
    assert not r.get("failed"), r
    assert "Мой голос" in r["values"]["voice"] and "0:06" in r["values"]["voice"]
    assert "Мой голос" in r["values"]["confirm"] and "1" in r["values"]["confirm"]
    assert r["values"]["fits"]
    assert not problems(r), problems(r)


@pytest.mark.parametrize("width", [390, 1280])
def test_speech_speaks_with_a_voice_and_plays(browser, live, width):
    import speeches

    login = f"sp{width}"
    live.add_user(login)
    sample = "😀" * speeches.TEXT_MAX + "\n\nКонец."
    r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), add_gateway(),
        *go("settings"), ("wait", "document.querySelector('.settings-nav')"),
        *go("speech"), ("wait", "document.querySelector('.sp-voice-hint') && !document.querySelector('.sp-voice-hint').hidden"),
        ("eval", "hint", "document.querySelector('.sp-voice-hint').textContent"),
        add_voice(), *go("settings"), ("wait", "document.querySelector('.settings-nav')"),
        *go("speech"), ("wait", "document.querySelector('#chip-voice option')"),
        set_value("#speech-text", sample), ("eval", "parts", text_of("#speech-count")),
        set_value("#speech-text", ""),
        ("type", "#speech-text", "Привет. Как дела?"),
        ("eval", "count", "document.querySelector('#speech-count').textContent"),
        ("click", "#speech-go"),
        ("wait", "document.querySelector('.sp-item[data-state=done]')"),
        ("click", ".sp-item[data-state=done]"),
        ("wait", "document.querySelector('.sp-view audio.sp-audio[src^=\"/api/media/\"]')"),
        ("eval", "audio", "document.querySelector('.sp-view audio.sp-audio').getAttribute('src')"),
        ("eval", "text", "document.querySelector('.sp-view .sp-text').textContent"),
        ("eval", "spy", CLICKS), ("click", "#sp-download"), ("wait", "window.clicked.length === 1"),
        ("eval", "clicked", "window.clicked[0]"),
        ("eval", "overflow", f"!({NO_OVERFLOW})")], width=width, mobile=width == 390)
    assert not r.get("failed"), r
    v = r["values"]
    assert "образец голоса" in v["hint"] and v["count"] == "17 / 200 000"
    assert f"будет {len(speeches.split_text(sample, speeches.TEXT_MAX))} части" in v["parts"]
    assert v["audio"].startswith("/api/media/") and v["text"] == "Привет. Как дела?"
    assert v["clicked"][0].endswith("?download=1") and v["clicked"][1] and not v["overflow"]
    assert not problems(r), problems(r)


@pytest.mark.parametrize("width", [320, 390, 1280])
def test_speech_record_leaves_the_composer_draft_and_adds_a_new_generation(browser, live, width):
    login = f"sp-new-{width}"
    uid = live.add_user(login)
    ids = seed_list(live, "speech", uid, 1)
    r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), add_gateway(), add_voice(),
        *go("speech"), ("wait", "document.querySelector('.sp-item') && document.querySelector('#chip-voice option')"),
        ("type", "#speech-text", "Черновик"),
        ("eval", "noChatButton", "!document.querySelector('#sp-new')"),
        ("eval", "choices", "[document.querySelector('#section-mcp-tool-pick').value, document.querySelector('#chip-voice').value]"),
        ("click", f".sp-item[data-id='{ids[0]}']"), ("wait", "document.querySelector('.sp-text')"),
        ("click", "#sp-viewer .dialog-close"),
        ("wait", "!document.querySelector('.sp-text') && !document.querySelector('.sp-item[aria-current]')"),
        ("eval", "fresh", "({text: document.querySelector('#speech-text').value, count: document.querySelector('#speech-count').textContent, choices: [document.querySelector('#section-mcp-tool-pick').value, document.querySelector('#chip-voice').value]})"),
        set_value("#speech-text", ""),
        ("type", "#speech-text", "Новая озвучка"),
        ("eval", "veto", "!document.dispatchEvent(new Event('studio-before-auto-refresh', { cancelable: true }))"),
        ("click", "#speech-go"),
        ("wait", "document.querySelector('.sp-item[data-state=done]')"),
        ("eval", "rows", "document.querySelectorAll('.sp-item').length"),
        ("eval", "fits", NO_OVERFLOW)], width=width, mobile=width < 760)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["fresh"] == {"text": "Черновик", "count": "8 / 200 000", "choices": v["choices"]}
    assert v["veto"] is True
    assert v["rows"] == 2 and v["noChatButton"] and v["fits"]
    assert not problems(r), problems(r)


@pytest.mark.parametrize("section", LISTS)
def test_list_pages_past_sixty_through_a_poll_and_a_delete(browser, live, section):
    """62 записи: первая страница — 60 и «Показать ещё», затем две записи того же времени, что край
    страницы; опрос первой страницы во время подгрузки её не теряет; удаление последней записи
    первой страницы не возвращает «Показать ещё» и не двоит записи."""
    p = LISTS[section][0]
    login = f"pages{section}"
    ids = seed_list(live, section, live.add_user(login), 62, running_newest=True)
    edge = ids[2]                                        # последняя первой страницы
    r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), add_gateway(), *go("settings"),
        ("wait", "document.querySelector('.settings-nav')"), *go(section),
        ("wait", f"{ITEMS}.length === 60 && document.querySelector('#{p}-more')"),
        ("eval", "spy", SLOW_PAGE), ("eval", "first0", "window.lists.first"),
        ("click", f"#{p}-more"),
        ("wait", f"{ITEMS}.length === 62 && !document.querySelector('#{p}-more')"),
        ("eval", "lists", "window.lists"),
        ("eval", "paged", f"{ITEMS}.map(e => e.dataset.id)"),
        ("click", f".tr-item[data-id='{edge}'], .sp-item[data-id='{edge}']"), ("wait", f"document.querySelector('#{p}-delete')"),
        ("click", f"#{p}-delete"), ("wait", is_open(f"#{p}-delete-dialog")), ("click", f"#{p}-delete-confirm"),
        ("wait", f"{ITEMS}.length === 61"),
        ("eval", "left", f"{ITEMS}.map(e => e.dataset.id)"),
        ("eval", "more", f"!!document.querySelector('#{p}-more')")], timeout=20000)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["lists"]["paged"] == 1 and v["lists"]["first"] > v["first0"]
    assert v["paged"] == ids[::-1]
    assert v["left"] == [i for i in ids[::-1] if i != edge] and not v["more"]
    assert not known_refusals(problems(r), 404), problems(r)      # плеер записи без файла (строки — без media)


@pytest.mark.parametrize("section", LISTS)
def test_late_answer_of_an_earlier_pick_does_not_take_the_view(browser, live, section):
    """Выбор A (ответ запаздывает), затем B: остаётся B. Выбор A во время удаления B: запоздалый A
    пустой вид после удаления не занимает."""
    p = LISTS[section][0]
    login = f"pick{section}"
    a, b = seed_list(live, section, live.add_user(login), 2)
    shown = ("document.querySelector('.recognition-title').textContent" if section == "transcribe"
             else "document.querySelector('.sp-text')?.textContent ?? ''")
    current = "document.querySelector(':is(.tr-item, .sp-item)[aria-current=true]')?.dataset.id ?? null"
    item = lambda id: f":is(.tr-item, .sp-item)[data-id='{id}']"
    # Повторное открытие A поверх аудиопросмотра приходит по ссылке записи.
    again = ("click", item(a)) if section == "transcribe" else (
        "eval", "selectAgain", f"location.hash = '#/speech?id={a}'")
    r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), add_gateway(), *go("settings"),
        ("wait", "document.querySelector('.settings-nav')"), *go(section),
        ("wait", f"{ITEMS}.length === 2"), ("eval", "spy", f"{SLOW_READ}({a!r})"),
        ("click", item(a)), ("click", item(b)),
        ("wait", "window.late === 1"),
        ("eval", "picked", f"[{shown}, {current}]"),
        again, ("click", f"#{p}-delete"),
        ("wait", is_open(f"#{p}-delete-dialog")), ("click", f"#{p}-delete-confirm"),
        ("wait", f"{ITEMS}.length === 1 && window.late === 2"),
        ("eval", "after", f"[!!document.querySelector('.tr-empty, #speech-feed:not([hidden])'), {current}]")], timeout=20000)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["picked"] == ["Запись 1", b]
    assert v["after"] == [True, None]
    assert not known_refusals(problems(r), 404), problems(r)      # плеер записи без файла (строки — без media)


@pytest.mark.parametrize("width", [390, 1280])
def test_history_without_a_model_is_read_downloaded_and_deleted(browser, live, ready_clips, width):
    """Подключение удалено — генерации нет, а своя история осталась: прежний диалог читается, фото и ролик
    скачиваются, фото удаляется, расшифровка выгружается, озвучка скачивается и удаляется; вместо полей
    создания — подсказка со ссылкой на настройки раздела."""
    login = f"nomodel{width}"
    live.add_user(login)
    mobile = width == 390
    lists = [("click", "#view .split-toggle")] if mobile else []
    hint = "document.querySelector('#view .hint-bar a')?.getAttribute('href') ?? null"
    r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), add_gateway(), made_history_then_no_connection(),
        ("eval", "spy", CLICKS), *go("settings"), ("wait", "document.querySelector('.settings-nav')"),
        # чат: новый диалог — подсказка без поля ввода, прежний — читается
        *go("chat"), ("wait", "document.querySelector('#messages .hint')"),
        ("eval", "chatNew", "[document.querySelector('#composer').hidden,"
                            " document.querySelector('#messages .hint a').getAttribute('href'),"
                            " document.querySelector('#model-chip').textContent.trim(),"
                            " document.querySelector('#model-chip').classList.contains('off')]"),
        ("eval", "open", "location.hash = '#/chat/' + window.made.chat"),
        ("wait", "document.querySelectorAll('#messages .msg').length === 2"),
        ("eval", "chatOld", "[document.querySelector('#composer').hidden, [...document.querySelectorAll('#messages .msg')]"
                            ".map(m => m.querySelector('.bubble, .md').textContent.trim())]"),
        # видео: ролик в ленте, «Скачать»
        *go("video"), ("wait", f"{VIDEO_FEED_READY} && {clips('done', 1)}"),
        ("eval", "video", f"[!!document.querySelector('#video-composer'), {hint}]"),
        ("click", f"{CLIP} .card-download"), ("wait", "window.clicked.length === 1"),
        # фото: лента, просмотр без «Изменить» и «Повторить», «Скачать», «Удалить»
        *go("photo"), ("wait", f"{FEED_READY} && document.querySelector('{NEWEST_DONE}')"),
        ("eval", "photo", f"[!!document.querySelector('#photo-composer'), {hint}]"),
        ("eval", "overflow", f"!({NO_OVERFLOW})"),
        ("click", NEWEST_DONE), ("wait", is_open("#viewer")),
        *viewer_details(width),
        ("eval", "acts", "[...document.querySelectorAll('#viewer .viewer-actions button')].map(b => b.textContent)"),
        ("click", "#viewer .act-download"), ("wait", "window.clicked.length === 2"),
        ("click", "#viewer .act-delete"), ("wait", is_open("#photo-delete-dialog")), ("click", "#photo-delete-confirm"),
        ("wait", "document.querySelector('#photo-feed .feed-empty')"),
        # расшифровка: без «Загрузить запись», выгрузка прежней
        *go("transcribe"), ("wait", "document.querySelector('.tr-item[data-state=done]')"),
        ("eval", "transcribe", f"[!!document.querySelector('#transcribe-upload')?.getClientRects().length, {hint},"
                               " document.querySelector('.tr-empty').textContent]"),
        *lists, ("click", ".tr-item[data-state=done]"), ("wait", "document.querySelector('#tr-download')"),
        ("click", "#tr-download"), ("click", ".tr-formats [data-format=txt]"), ("wait", "window.clicked.length === 3"),
        ("eval", "export", "fetch(window.clicked[2][0]).then(async r => [r.status, (await r.text()).length > 0])"),
        # озвучка: без поля текста, «Скачать mp3», «Удалить»
        *go("speech"), ("wait", "document.querySelector('.sp-item[data-state=done]')"),
        ("eval", "speech", f"[!!document.querySelector('#speech-composer'), {hint}]"),
        ("click", ".sp-item[data-state=done]"), ("wait", "document.querySelector('#sp-download')"),
        ("click", "#sp-download"), ("wait", "window.clicked.length === 4"),
        ("click", "#sp-delete"), ("wait", is_open("#sp-delete-dialog")), ("click", "#sp-delete-confirm"),
        ("wait", "!document.querySelector('.sp-item')"), ("eval", "clicked", "window.clicked.map(c => c[0])")],
        width=width, mobile=mobile, timeout=20000)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["made"]["caps"] == {s: False for s in v["made"]["caps"]}
    assert v["chatNew"] == [True, "#/settings/chat", "модель не выбрана", True]
    assert v["chatOld"] == [False, ["привет", "Здравствуйте!"]]
    assert v["video"] == [False, "#/settings/video"] and v["photo"] == [False, "#/settings/photo"] and not v["overflow"]
    assert {"Изменить", "Взять за основу", "Повторить с тем же seed"}.isdisjoint(v["acts"])
    assert {"Скачать", "Удалить", "Создать видео"} <= set(v["acts"])
    assert v["transcribe"] == [False, "#/settings/transcribe", "Выберите запись в списке."]
    assert v["export"] == [200, True] and v["speech"] == [False, "#/settings/speech"]
    assert [re.sub(r"[0-9a-f]{32}", "<id>", c) for c in v["clicked"]] == [
        "/api/media/<id>?download=1", "/api/media/<id>?download=1", "/api/transcripts/<id>/export?format=txt&lang=ru",
        "/api/media/<id>?download=1"]
    assert not problems(r), problems(r)


def test_jobs_poll_gives_up_a_hanging_request(browser, live):
    """Запрос опроса висит без ответа (iOS после сна держит fetch минуту): у него срок, и следующий опрос
    (kick) проходит, а не ждёт его вечно."""
    login = "jobs-hang"
    live.add_user(login)
    hang = """(() => { window.asked = []; window.hangJobs = true; const timeout = AbortSignal.timeout.bind(AbortSignal);
      AbortSignal.timeout = (ms) => { window.asked.push(ms); return timeout(100); };
      const real = window.fetch;
      window.fetch = (u, o) => !(window.hangJobs && String(u).startsWith('/api/jobs')) ? real(u, o) : new Promise((_, no) => {
        if (o && o.signal) o.signal.addEventListener('abort', () => no(o.signal.reason)); });
      return true; })()"""
    r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), ("wait", JOBS_POLLED),
        ("eval", "hang", hang),
        ("eval", "kicks", f"""(async () => {{ delete document.querySelector('#jobs').dataset.polled; {KICK};
          await new Promise((r) => setTimeout(r, 30)); window.hangJobs = false; {KICK}; return true; }})()"""),
        ("wait", JOBS_POLLED), ("eval", "asked", "window.asked")], timeout=8000)
    assert not r.get("failed"), r
    assert 20000 in r["values"]["asked"]
    assert not problems(r), problems(r)


def test_jobs_open_keeps_the_open_section(browser, live):
    """«Открыть» (и адрес ?id) в раздел, который уже открыт, его не пересобирает: набранный промпт и
    текст остаются в том же поле, запись открыта или выбрана, ?id из адреса убран."""
    login = "jobs-same"
    uid = live.add_user(login)
    now = time.time()
    live_sql(live, "INSERT INTO speeches(id, user_id, model, voice, text, state, detail, created, finished)"
                   " VALUES ('sp-keep', ?, 'qwen3-tts', 'v', 'Привет', 'error', 'не вышло', ?, ?)",
             (uid, now - 60, now - 20))
    live_sql(live, "INSERT INTO videos(id, user_id, connection_id, source_media_id, prompt, seconds, quality, smooth,"
                   " state, progress, detail, created, finished) VALUES ('vd-keep', ?, 1, 'nope', '', 5, 'standard',"
                   " 1, 'failed', 0, 'ролик не получился', ?, ?)", (uid, now - 60, now - 10))
    kept = "(() => {{ const f = document.querySelector('{0}'); return [f === window.field, f.value, location.hash]; }})()"
    mark = "(() => {{ window.field = document.querySelector('{0}'); return true; }})()"
    r = browser.drive(live.url + "/", [*photo_screen(login, cards=1), ("wait", JOBS_POLLED),
        ("type", "#photo-prompt", "черновик промпта"), ("eval", "m1", mark.format("#photo-prompt")),
        ("click", "#jobs"), ("wait", is_open("#jobs-panel")),
        ("wait", "document.querySelector('#jobs-finished .jobs-row[data-section=photo] .jobs-open')"),
        ("click", "#jobs-finished .jobs-row[data-section=photo] .jobs-open"), ("wait", is_open("#viewer")),
        ("eval", "photo", kept.format("#photo-prompt")),
        *go("video"), ("wait", VIDEO_FEED_READY),
        ("type", "#video-prompt", "черновик ролика"), ("eval", "m2", mark.format("#video-prompt")),
        *go("video?id=vd-keep"), ("wait", "document.querySelector('.video-card[data-id=\"vd-keep\"].jobs-focus')"),
        ("eval", "video", kept.format("#video-prompt")),
        *go("speech"), ("wait", "document.querySelector('#speech-text')"),
        ("type", "#speech-text", "черновик озвучки"), ("eval", "m3", mark.format("#speech-text")),
        *go("speech?id=sp-keep"), ("wait", "document.querySelector('.sp-item[data-id=\"sp-keep\"][aria-current=true]')"),
        ("eval", "speech", kept.format("#speech-text"))])
    assert not r.get("failed"), r
    v = r["values"]
    assert v["photo"] == [True, "черновик промпта", "#/photo"]
    assert v["video"] == [True, "черновик ролика", "#/video"]
    assert v["speech"] == [True, "черновик озвучки", "#/speech"]
    assert not known_refusals(problems(r), 404), problems(r)


def test_jobs_open_keeps_the_transcript_draft(browser, live):
    """Правка расшифровки не сохранена, а пришёл адрес той же записи (?id, «Открыть»): черновик цел."""
    login = "jobs-draft"
    live.add_user(login)
    area = "document.querySelector(\".tr-turn[data-index='1'] .tr-edit-text\")"
    r = browser.drive(live.url + "/", [*transcribed(login),
        ("click", "#tr-edit"), ("wait", "document.querySelectorAll('.tr-edit-text').length === 2"),
        set_value(".tr-turn[data-index='1'] .tr-edit-text", "Черновик правки"),
        ("eval", "nav", "location.hash = '#/transcribe?id=' + document.querySelector('.tr-item[aria-current=true]').dataset.id"),
        ("wait", "location.hash === '#/transcribe'"),
        ("eval", "draft", settled(f"{area}?.value ?? null", 1000))])
    assert not r.get("failed"), r
    assert r["values"]["draft"] == "Черновик правки"
    assert not problems(r), problems(r)


@pytest.mark.parametrize("width", [390, 1280])
def test_search_finds_a_word_filters_by_section_and_opens_the_record(browser, live, width):
    """Лупа → «Поиск»; «кот» находит картинку (промпт «кот 0») и расшифровку («Кот в сапогах») с выделенным
    словом, моделями под именами разделов и числом найденного; чип «Расшифровка» сужает выдачу; слова — не в адресе; вернувшись, поиск на месте; нажатие на
    картинку открывает её просмотр в «Фото»."""
    login = f"searcher{width}"
    uid = live.add_user(login)
    live_sql(live, "INSERT INTO transcripts(id, user_id, model, name, source_media_id, state, detail, created,"
                   " finished) VALUES (?, ?, 'whisperx', 'Кот в сапогах.m4a', 'nope', 'error', 'не вышло', ?, ?)",
             (f"tr-find{width}", uid, time.time() - 600, time.time() - 590))
    r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), add_gateway(), make_images(1),
        ("eval", "placed", SEARCH_PLACED),
        ("click", "#search-open"), ("wait", "location.hash === '#/search' && document.querySelector('#search-q')"),
        ("eval", "current", "document.querySelector('#search-open').getAttribute('aria-current')"),
        ("eval", "idle", "document.querySelector('#search-status').textContent"),
        ("type", "#search-q", "кот"), ("wait", search_ready(2)),
        ("wait", "document.querySelector('.search-row[data-section=photo] .search-thumb')?.naturalWidth > 0"),
        ("eval", "rows", SEARCH_ROWS), ("eval", "hash", "location.hash"),
        ("wait", "document.querySelectorAll('#search-model option').length === 3"),
        ("eval", "labels", "[[...document.querySelectorAll('#search-results .search-meta')].map((m) => m.textContent.split(' · ')[0]),"
                           " [...document.querySelectorAll('#search-model option')].map((o) => [o.value, o.textContent]),"
                           " document.querySelector('#search-status').textContent]"),
        ("click", "#view .search-chips .chip[data-section=transcribe]"), ("wait", search_ready(1)),
        ("eval", "narrowed", SEARCH_ROWS),
        ("type", "#search-q", "ы"), ("wait", "document.querySelector('#search-status').textContent === 'Ничего не нашлось'"),
        *go("chat"), ("wait", "document.querySelector('#composer')"),
        *go("search"), ("wait", search_ready(0)),
        ("eval", "kept", "[document.querySelector('#search-q').value,"
                         " document.querySelector('.search-chips [aria-pressed=true]').dataset.section]"),
        ("click", "#view .search-chips .chip[data-section='']"),
        set_value("#search-q", "кот"), ("wait", search_ready(2)),
        ("eval", "overflow", f"!({NO_OVERFLOW})"),
        ("click", "#search-results .search-row[data-section=photo]"),
        ("wait", is_open("#viewer")), ("eval", "opened", "location.hash")],
        width=width, mobile=width == 390)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["placed"] and v["current"] == "page"
    assert v["idle"] == "Введите слова или выберите раздел, модель или период"
    assert v["rows"] == [["photo", "кот 0", ["кот"]], ["transcribe", "Кот в сапогах.m4a", ["Кот"]]]
    assert v["hash"] == "#/search" and v["narrowed"] == [["transcribe", "Кот в сапогах.m4a", ["Кот"]]]
    assert v["labels"] == [["SNOFS Krea 2", "WhisperX"],
                           [["", "Все модели"], ["snofs", "SNOFS Krea 2"], ["whisperx", "WhisperX"]], "Найдено: 2"]
    assert v["kept"] == ["коты", "transcribe"] and not v["overflow"]
    assert v["opened"] == "#/photo"
    assert not problems(r), problems(r)


@pytest.mark.parametrize("width", [320, 1280])
def test_search_opens_a_long_chat_at_the_found_message(browser, live, width):
    """Идея 2026-11-09: найденное в документе середины длинного диалога — переход прямо к сообщению (`?m=` — id,
    не слова), верх его — у верха ленты и с подсветкой, хотя длинные ответы выше дорисовываются кадрами после
    перехода; имя документа — своей строкой выдачи."""
    login = f"search-jump{width}"
    cid, target = long_chat(live, live.add_user(login))
    r = browser.drive(live.url + "/", [*signin(login), ("wait", READY),
        *go("search"), ("wait", "document.querySelector('#search-q')"),
        ("type", "#search-q", "спальник"), ("wait", search_ready(1)),
        ("eval", "doc", "document.querySelector('#search-results .search-doc').textContent"),
        ("eval", "overflow", f"!({NO_OVERFLOW})"),
        # без привязки прокрутки (Safari до 18): место держит chat.js, а не браузер
        ("eval", "anchor", "document.styleSheets[0].insertRule('#messages { overflow-anchor: none; }'); true"),
        ("click", "#search-results .search-row[data-section=chat]"),
        ("wait", "document.querySelector('.msg.msg-found')"), ("eval", "hash", "location.hash"),
        ("eval", "place", settled(FOUND_PLACE, 1500))],
        width=width, mobile=width == 320)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["doc"] == "📄 снаряжение.txt" and not v["overflow"]
    assert v["hash"] == f"#/chat/{cid}?m={target}"
    assert v["place"]["id"] == target and v["place"]["lazy"] and not v["place"]["end"], v["place"]
    assert 0 <= v["place"]["top"] <= 40, v["place"]
    assert not known_refusals(problems(r), 404), problems(r)


def test_search_more_right_after_typing_starts_the_new_query(browser, live):
    """«Показать ещё» в паузе после ввода: новый запрос ещё не ушёл — кнопка начинает его заново, а не
    дописывает его страницу курсором прежнего к прежнему списку."""
    login = "search-more"
    uid = live.add_user(login)
    for word, at in (("кот", time.time() - 7200), ("пёс", time.time() - 3600)):
        live_sql(live, "WITH RECURSIVE n(i) AS (SELECT 0 UNION ALL SELECT i + 1 FROM n WHERE i < 30)"
                       " INSERT INTO images(id, user_id, kind, model, prompt, size, seed, state, detail, created)"
                       " SELECT ? || i, ?, 'generation', 'flux', ? || ' ' || i, '1024x1024', 1, 'done', 'готово', ? + i"
                       " FROM n", (f"{word}-{uid}-", uid, word, at))
    titles = "[...document.querySelectorAll('#search-results .search-title')].map((t) => t.textContent)"
    r = browser.drive(live.url + "/", [*signin(login), ("wait", READY),
        *go("search"), ("wait", "document.querySelector('#search-q')"),
        set_value("#search-q", "кот"),
        ("wait", f"{search_ready(30)} && !document.querySelector('#search-more').hidden"),
        ("eval", "typed", "(() => { const q = document.querySelector('#search-q'); q.value = 'пёс';"
                          " q.dispatchEvent(new Event('input', {bubbles: true}));"
                          " document.querySelector('#search-more').click();"
                          " return document.querySelector('#search-results').dataset.state; })()"),
        ("wait", "document.querySelector('#search-results').dataset.state === 'ready'"),
        ("eval", "titles", settled(titles, 500))])
    assert not r.get("failed"), r
    v = r["values"]
    assert v["typed"] == "loading"
    assert len(v["titles"]) == 30 and all(t.startswith("пёс ") for t in v["titles"]), v["titles"]
    assert not problems(r), problems(r)


def test_search_back_restores_third_page_and_focus(browser, live):
    login = "search-restore-page"
    uid = live.add_user(login)
    live_sql(live, "WITH RECURSIVE n(i) AS (SELECT 0 UNION ALL SELECT i + 1 FROM n WHERE i < 69)"
                   " INSERT INTO images(id, user_id, kind, model, prompt, size, seed, state, detail, created)"
                   " SELECT 'restore-' || i, ?, 'generation', 'flux', 'река ' || i, '1024x1024', 1, 'done', '', ? + i"
                   " FROM n", (uid, fake_bridge.T0))
    selected = '#search-results .search-row[data-id="restore-9"]'
    r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *go("search"),
        ("wait", "document.querySelector('#search-q')"), set_value("#search-q", "река"),
        ("wait", search_ready(30)), ("click", "#search-more"), ("wait", search_ready(60)),
        ("click", "#search-more"), ("wait", search_ready(70)), ("click", selected),
        # «Фото» смонтировано: иначе его hashchange приходит уже после back, и роутер монтирует поиск дважды —
        # второй монтаж стирает восстановленную выдачу
        ("wait", "location.hash.startsWith('#/photo') && document.querySelector('#view .photo')"),
        ("eval", "back", "history.back(); true"),
        ("wait", search_ready(70)),
        ("eval", "restored", f"document.activeElement.matches({json.dumps(selected)})"
                             " && document.querySelector('#view').scrollTop > 0")])
    assert not r.get("failed"), r
    assert r["values"]["restored"] is True


@pytest.mark.parametrize("width", [320, 1280])
def test_translate_text_goes_right_and_into_history(browser, live, translator, width):
    """«Hello» → «Перевести»: справа «Привет», строка истории «EN → RU», слева «Определить язык · английский».
    Модель — умолчание раздела (локальная — без пометки, облачная — « · облако»).
    Результат и история над закреплённым вводом, без горизонтальной прокрутки."""
    login = f"tl-text{width}"
    live.add_user(login)
    translator.chat_script = [["При", "вет"]]
    r = browser.drive(live.url + "/", [*translating(login),
        ("eval", "models", "[...document.querySelectorAll('#tl-model option')].map(o => o.textContent)"),
        ("eval", "group", "document.querySelector('#tl-model optgroup').label"),
        ("eval", "model", "document.querySelector('#tl-model').selectedOptions[0].textContent"),
        ("eval", "langs", TL_LANGS),
        ("eval", "swap", "document.querySelector('#tl-swap').disabled"),
        ("type", "#tl-input", "Hello"),
        ("eval", "count", "document.querySelector('#tl-count').textContent"),
        ("click", "#tl-go"),
        ("wait", f"{TL_DONE} && {TL_OUTPUT} === 'Привет'"),
        ("eval", "pair", f"{TL_DONE}.querySelector('.tl-pair').textContent"),
        ("eval", "row", f"[{TL_DONE}.querySelector('.tl-from').textContent, {TL_DONE}.querySelector('.tl-to').textContent,"
                        f" {TL_DONE}.getAttribute('aria-current')]"),
        ("eval", "auto", "document.querySelector('#tl-source').selectedOptions[0].textContent"),
        ("eval", "placed", """(() => { const l = document.querySelector('.tl-left').getBoundingClientRect();
          const r = document.querySelector('.tl-right').getBoundingClientRect();
          return r.top < l.top; })()"""),
        ("eval", "fits", NO_OVERFLOW)],
        width=width, mobile=width < 760)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["models"] == ["local-gemma-abl", "Gemma 4 · облако"]
    assert v["group"] == "API (личное): Шлюз"
    assert v["model"] == "local-gemma-abl" and v["langs"] == ["auto", "ru"] and v["swap"] is True
    assert v["count"] == "5 / 300 000"
    assert v["pair"] == "EN → RU" and v["row"] == ["Hello", "Привет", "true"]
    assert v["auto"] == "Определить язык · английский"
    assert v["placed"] is True
    assert v["fits"] is True
    sent = [b for b in translator.chat_requests if b.get("stream")][-1]
    assert sent["model"] == "local-gemma-abl" and sent["messages"][-1]["content"] == "Hello"
    assert not problems(r), problems(r)


@pytest.mark.parametrize("width", [320, 1280])
def test_new_translation_clears_an_open_record_and_keeps_languages(browser, live, translator, width):
    login = f"tl-new-{width}"
    live.add_user(login)
    translator.chat_script = [["Привет"], ["Второй перевод"]]
    r = browser.drive(live.url + "/", [*translating(login),
        ("type", "#tl-input", "Hello"), ("click", "#tl-go"),
        ("wait", f"{TL_DONE} && {TL_OUTPUT} === 'Привет'"),
        ("eval", "langs", TL_LANGS),
        ("eval", "model", "document.querySelector('#tl-model').value"),
        ("click", "#tl-new"),
        ("eval", "fresh", f"[document.querySelector('#tl-input').value, {TL_OUTPUT}, !!document.querySelector('.tl-row[aria-current=true]'), document.activeElement.id]"),
        ("eval", "kept", f"[...{TL_LANGS}, document.querySelector('#tl-model').value]"),
        ("type", "#tl-input", "Another text"), ("click", "#tl-go"),
        ("wait", f"document.querySelectorAll('.tl-row[data-state=done]').length === 2 && {TL_OUTPUT} === 'Второй перевод'"),
        ("eval", "fits", NO_OVERFLOW)], width=width, mobile=width < 760)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["fresh"] == ["", "", False, "tl-input"]
    assert v["kept"] == [*v["langs"], v["model"]] and v["fits"]
    assert not problems(r), problems(r)


def test_translate_swap_uses_the_detected_language(browser, live, translator):
    """Облачная модель из шапки — следующий перевод идёт через неё. После перевода с «Определить язык» ⇄ берёт
    определённый язык: «русский → английский», окна меняются текстом. Пара по умолчанию при следующем входе в
    раздел — языки последней записи, а не выбор, который не перевели."""
    live.add_user("tl-swap")
    translator.chat_script = [["Привет"]]
    pick_cloud = """(() => { const s = document.querySelector('#tl-model');
      const o = [...s.options].find(o => o.textContent.endsWith(' · облако')); s.value = o.value;
      s.dispatchEvent(new Event('change', { bubbles: true })); return o.textContent; })()"""
    r = browser.drive(live.url + "/", [*translating("tl-swap"),
        ("eval", "cloud", pick_cloud),
        ("type", "#tl-input", "Hello"), ("click", "#tl-go"),
        ("wait", f"{TL_DONE} && {TL_OUTPUT} === 'Привет'"),
        ("eval", "before", "document.querySelector('#tl-swap').disabled"),
        ("click", "#tl-swap"),
        ("eval", "after", f"[...{TL_LANGS}, document.querySelector('#tl-input').value, {TL_OUTPUT}]"),
        ("click", "#tl-swap"),                                            # второй ⇄ — тексты обратно вместе с языками
        ("eval", "back", f"[...{TL_LANGS}, document.querySelector('#tl-input').value, {TL_OUTPUT}]"),
        set_value("#tl-target", "de"),
        *go("chat"), ("wait", "document.querySelector('#chat-input')"),
        *go("translate"), ("wait", f"{TL_DONE} && document.querySelectorAll('#tl-target option').length > 10"),
        ("wait", f"{TL_LANGS}.join() === 'auto,ru'"),
        ("eval", "again", TL_LANGS)])
    assert not r.get("failed"), r
    v = r["values"]
    assert v["cloud"] == "Gemma 4 · облако"
    assert v["before"] is False
    assert v["after"] == ["ru", "en", "Привет", "Hello"]
    assert v["back"] == ["en", "ru", "Hello", "Привет"]
    assert v["again"] == ["auto", "ru"]
    assert [b["model"] for b in translator.chat_requests[-2:]] == ["gemma4-abl", "gemma4-abl"]   # язык и перевод
    assert not problems(r), problems(r)


@pytest.mark.parametrize("section, picker, error, control", [
    ("photo", "#photo-file", "#photo-error", "#photo-go"),
    ("photo", "#describe-file", "#photo-error", "#describe-file"),
    ("translate", "#tl-photo-input", ".tl-error", "#tl-go"),
])
def test_image_preparation_failure_leaves_the_picker_usable(browser, live, translator, section, picker, error, control):
    login = "resize-failure-" + picker[1:]
    live.add_user(login)
    start = photo_screen(login) if section == "photo" else translating(login)
    original = """(() => {
      const create = URL.createObjectURL;
      URL.createObjectURL = (file) => {
        if (file.name === 'failed.png') throw new Error('Не удалось подготовить фото');
        return create(file);
      };
    })()"""
    r = browser.drive(live.url + "/", [*start, ("eval", "setup", original),
        put_files(picker, [("failed.png", PNG_REAL)]),
        ("wait", f"document.querySelector('{control}') && !document.querySelector('{control}').disabled", 2000),
        ("eval", "error", f"document.querySelector('{error}').textContent")])
    assert not r.get("failed"), r
    assert r["values"]["error"] == "Не удалось подготовить фото"
    assert not problems(r), problems(r)


def test_translate_file_shows_source_and_translation(browser, live, translator):
    """Word в «Файл» — плашка с именем вместо поля; «Перевести» — слева текст документа и ссылка на исходник,
    справа перевод; «Скачать ▾» — .txt и .docx перевода; крестик плашки — снова пустое поле."""
    from test_documents import docx
    live.add_user("tl-file")
    translator.chat_script = [["Привет, мир."]]
    r = browser.drive(live.url + "/", [*translating("tl-file"),
        put_files("#tl-file-input", [("Записка.docx", docx(["Hello world."]))], DOCX_MIME),
        ("wait", "!document.querySelector('#tl-chip').hidden"),
        ("eval", "chosen", "[document.querySelector('#tl-chip').textContent,"
                           " document.querySelector('#tl-input').hidden]"),
        ("click", "#tl-go"),
        ("wait", f"{TL_DONE} && {TL_OUTPUT} === 'Привет, мир.'"),
        ("eval", "tid", f"{TL_DONE}.dataset.id"),
        ("eval", "left", "[document.querySelector('.tl-source-text').textContent,"
                         " document.querySelector('#tl-chip a').getAttribute('href').startsWith('/api/media/'),"
                         " document.querySelector('#tl-chip a').textContent]"),
        ("eval", "kind", f"{TL_DONE}.querySelector('.tl-meta').textContent.includes('Word')"),
        ("eval", "spy", CLICKS), ("click", "#tl-export"),
        ("eval", "formats", "[...document.querySelectorAll('.tl-formats [data-format]:not([hidden])')].map(b => b.dataset.format)"),
        ("click", ".tl-formats [data-format=txt]"),
        ("wait", "window.clicked.length === 1"), ("eval", "clicked", "window.clicked[0]"),
        ("eval", "body", f"fetch('/api/translate/' + {TL_DONE}.dataset.id + '/export?format=txt').then(r => r.text())"),
        ("click", "#tl-chip-x"),
        ("eval", "cleared", f"[document.querySelector('#tl-chip').hidden, document.querySelector('#tl-input').value,"
                            f" {TL_OUTPUT}]")])
    assert not r.get("failed"), r
    v = r["values"]
    assert "Записка.docx" in v["chosen"][0] and v["chosen"][1] is True
    assert v["left"] == ["Hello world.", True, "Записка.docx"] and v["kind"] is True
    assert v["formats"] == ["txt", "docx", "bilingual", "layout"]
    assert v["clicked"] == [f"/api/translate/{v['tid']}/export?format=txt&lang=ru", True]
    assert v["body"] == "Привет, мир."
    assert v["cleared"] == [True, "", ""]
    assert not problems(r), problems(r)


def test_translate_continue_after_an_error(browser, live, translator):
    """Второй кусок — отказ шлюза 400: запись — ошибка «кусок 2 из 2», первый кусок виден, «Продолжить» —
    переводится только второй, готово."""
    from fakes import FakeGateway
    live.add_user("tl-cont")
    gw = translator
    gw.chat_script = [["Первый"], ["Второй"]]
    real, streams = FakeGateway._chat.__get__(gw), []

    def failing(request):
        body = json.loads(request.content)
        if body.get("stream"):
            streams.append(body)
            if len(streams) == 2:
                return httpx.Response(400, json={"error": {"message": "bad request"}})
        return real(request)

    gw._chat = failing
    paragraph = ("Hello world. " * 160).strip()
    r = browser.drive(live.url + "/", [*translating("tl-cont"),
        set_value("#tl-source", "en"),
        set_value("#tl-input", f"{paragraph}\n\n{paragraph}"),
        ("click", "#tl-go"),
        ("wait", "document.querySelector('.tl-row[data-state=error]') && !document.querySelector('#tl-continue').hidden"),
        ("eval", "failed", f"[document.querySelector('#tl-status').textContent, {TL_OUTPUT}]"),
        ("click", "#tl-continue"),
        ("wait", f"{TL_DONE} && {TL_OUTPUT} === 'Первый\\n\\nВторой'"),
        ("eval", "after", "[document.querySelector('#tl-continue').hidden, document.querySelector('#tl-status').textContent]")])
    assert not r.get("failed"), r
    v = r["values"]
    assert v["failed"][0].startswith("кусок 2 из 2") and v["failed"][1] == "Первый"
    assert v["after"] == [True, ""]
    assert len(streams) == 3 and streams[2]["messages"][-1]["content"] == streams[1]["messages"][-1]["content"]
    assert not problems(r), problems(r)


def test_translate_continue_without_connection_says_why(browser, live, translator):
    """«Продолжить», когда подключение записи удалено, — 409 `no_connection`: слова под окном, запись на месте
    (перевод, строка истории, «Продолжить»)."""
    from fakes import FakeGateway
    live.add_user("tl-noconn")
    gw = translator
    gw.chat_script = [["Первый"]]
    real, streams = FakeGateway._chat.__get__(gw), []

    def failing(request):
        body = json.loads(request.content)
        if body.get("stream"):
            streams.append(body)
            if len(streams) == 2:
                return httpx.Response(400, json={"error": {"message": "bad request"}})
        return real(request)

    gw._chat = failing
    paragraph = ("Hello world. " * 160).strip()
    drop = f"""(async () => {{ const m = {API};
      const id = (await m.api('GET', '/api/sections')).sections.find(s => s.id === 'translate').links[0].connection.id;
      await m.api('DELETE', '/api/connections/' + id); return true; }})()"""
    r = browser.drive(live.url + "/", [*translating("tl-noconn"),
        set_value("#tl-source", "en"),
        set_value("#tl-input", f"{paragraph}\n\n{paragraph}"),
        ("click", "#tl-go"),
        ("wait", "document.querySelector('.tl-row[data-state=error]') && !document.querySelector('#tl-continue').hidden"),
        ("eval", "drop", drop),
        ("click", "#tl-continue"),
        ("wait", "document.querySelector('#tl-status').textContent.startsWith('Подключение')"),
        ("eval", "after", f"[document.querySelector('#tl-status').textContent,"
                          " document.querySelector('#tl-status').classList.contains('error'),"
                          f" {TL_OUTPUT}, document.querySelector('.tl-row[aria-current=true]')?.dataset.state,"
                          " document.querySelector('#tl-continue').hidden, document.querySelector('#tl-continue').disabled]")])
    assert not r.get("failed"), r
    assert r["values"]["after"] == ["Подключение перевода удалено — переведите заново", True, "Первый", "error",
                                    False, False]
    assert len(streams) == 2                                         # «Продолжить» модель не звал
    assert not [p for p in problems(r) if "409 (Conflict)" not in p or not p.endswith("/continue)")], problems(r)


def test_translate_running_record_grows_in_place_and_stops(browser, live, translator):
    """Идущая запись: справа — готовый кусок и `live` идущего, слова состояния; опрос раз в секунду не
    пересобирает строки истории и перевод (фокус на строке остаётся, текстовый узел тот же), aria-live — у
    состояния, не у перевода; сбой опроса — слова, следующий удачный их убирает. Ушли из раздела — опросов нет;
    вернулись и открыли — «Остановить»: «остановлено», готовый кусок на месте, «Продолжить»."""
    import state
    live.add_user("tl-stop")
    gw = translator
    gw.chat_script = [["Первый"], ["Вто", "рой"]]
    base = sum(1 for b in gw.chat_requests if b.get("stream"))
    gw.chat_hold = lambda: (sum(1 for b in gw.chat_requests if b.get("stream")) >= base + 2
                            and state.DB.execute("SELECT 1 FROM translations t JOIN users u ON u.id = t.user_id"
                                                 " WHERE u.login = 'tl-stop' AND t.state = 'cancelling'").fetchone() is None)
    spy = r"""(() => { window.polls = 0; window.lists = 0; window.failPolls = 0; const real = window.fetch;
      window.fetch = (url, opts) => {
        if (/\/api\/translate\/[^/?]+\?from=/.test(url)) {
          window.polls += 1;
          if (window.failPolls > 0) { window.failPolls -= 1; return Promise.reject(new TypeError('Failed to fetch')); }
        }
        if (/\/api\/translate\?limit=/.test(url)) window.lists += 1;
        return real(url, opts); };
      return true; })()"""
    growing = f"{TL_OUTPUT} === 'Первый\\n\\nВто' && !document.querySelector('#tl-stop').hidden"
    paragraph = ("Hello world. " * 160).strip()
    try:
        r = browser.drive(live.url + "/", [*translating("tl-stop"),
            ("eval", "spy", spy),
            set_value("#tl-source", "en"),
            set_value("#tl-input", f"{paragraph}\n\n{paragraph}"),
            ("click", "#tl-go"),
            ("wait", growing),
            ("eval", "running", "[document.querySelector('#tl-status').textContent,"
                                " document.querySelector('#tl-output').getAttribute('aria-live'),"
                                " document.querySelector('#tl-status').getAttribute('aria-live'),"
                                " document.querySelector('.tl-row[aria-current=true]').dataset.state]"),
            ("eval", "mark", """(() => { const b = document.querySelector('.tl-row[aria-current=true] .tl-open');
              window.keep = [b, document.querySelector('#tl-output').firstChild, window.polls, window.lists];
              b.focus(); window.t0 = Date.now(); return true; })()"""),
            ("wait", "Date.now() - window.t0 > 3500"),
            ("eval", "kept", """[window.keep[0].isConnected, document.activeElement === window.keep[0],
              window.keep[1] === document.querySelector('#tl-output').firstChild,
              window.polls - window.keep[2] >= 2, window.lists - window.keep[3] >= 1]"""),
            ("eval", "fail", "window.failPolls = 2"),
            ("wait", "document.querySelector('.tl-error').textContent === 'Нет связи с сервером'"),
            ("wait", "window.failPolls === 0 && document.querySelector('.tl-error').textContent === ''"),
            *go("chat"), ("wait", "document.querySelector('#chat-input')"),
            ("eval", "left", "window.left = [window.polls, window.lists, Date.now()]"),
            ("wait", "Date.now() - window.left[2] > 3500"),
            ("eval", "quiet", "[window.polls - window.left[0], window.lists - window.left[1]]"),
            *go("translate"), ("wait", "document.querySelector('.tl-row[data-state=working]')"),
            ("click", ".tl-row[data-state=working] .tl-open"),
            ("wait", growing),
            ("click", "#tl-stop"),
            ("wait", "document.querySelector('.tl-row[data-state=cancelled]')"
                     " && document.querySelector('#tl-status').textContent === 'остановлено'"),
            ("eval", "stopped", f"[{TL_OUTPUT}, document.querySelector('#tl-stop').hidden,"
                                " document.querySelector('#tl-continue').hidden]")])
    finally:
        gw.chat_hold = False
    assert not r.get("failed"), r
    v = r["values"]
    assert v["running"] == ["перевожу · 2 из 2", None, "polite", "working"]
    assert v["kept"] == [True, True, True, True, True]
    assert v["quiet"] == [0, 0]
    assert v["stopped"] == ["Первый", True, False]
    assert not problems(r), problems(r)


@pytest.mark.parametrize("width", [320, 1280])
def test_translate_waiting_row_keeps_its_node_and_open_clears_poll_error(browser, live, translator, monkeypatch, width):
    """Запись ждёт карту. Меняются время и место в очереди, а строка истории — тот же узел через два
    обновления ленты (слова — на месте, фокус на строке остаётся). Опрос открытой записи не удался — слова под
    окнами; нажатие на её строку (свежая копия той же записи) их снимает, хоть опрос и не наладился."""
    from itertools import count
    import card
    ahead = count(1)
    monkeypatch.setattr(card, "info", lambda section, job_id: {"busy": "image", "minutes": None, "ahead": next(ahead)})
    login = f"tl-wait{width}"
    live.add_user(login)
    gw = translator
    gw.chat_error = (503, {"error": {"message": "карта занята"}})
    spy = r"""(() => { window.lists = 0; window.failPolls = 0; const real = window.fetch;
      window.fetch = (url, opts) => {
        if (/\/api\/translate\/[^/?]+\?from=/.test(url) && window.failPolls > 0) {
          return Promise.reject(new TypeError('Failed to fetch'));
        }
        if (/\/api\/translate\?limit=/.test(url)) window.lists += 1;
        return real(url, opts); };
      return true; })()"""
    meta = "document.querySelector('.tl-row[aria-current=true] .tl-meta').textContent"
    try:
        r = browser.drive(live.url + "/", [*translating(login),
            ("eval", "spy", spy),
            set_value("#tl-source", "en"),
            ("type", "#tl-input", "Hello"), ("click", "#tl-go"),
            ("wait", f"document.querySelector('.tl-row[aria-current=true][data-state=working]')"
                     f" && {meta}.includes('жду карту')"),
            ("eval", "mark", f"""(() => {{ const row = document.querySelector('.tl-row[aria-current=true]');
              window.keep = [row, {meta}, window.lists]; row.querySelector('.tl-open').focus(); return true; }})()"""),
            ("wait", f"window.lists - window.keep[2] >= 2 && {meta} !== window.keep[1]"),
            ("eval", "kept", f"""[window.keep[0] === document.querySelector('.tl-row[aria-current=true]'),
              window.keep[0].isConnected, document.activeElement === window.keep[0].querySelector('.tl-open'),
              {meta}.includes('жду карту') && {meta}.includes('перед вами заданий')]"""),
            ("eval", "fail", "window.failPolls = 1"),
            ("wait", "document.querySelector('.tl-error').textContent === 'Нет связи с сервером'"),
            ("click", ".tl-row[aria-current=true] .tl-open"),
            ("wait", "document.querySelector('.tl-error').textContent === '' && window.failPolls > 0"),
            ("eval", "heal", "window.failPolls = 0"),
            ("click", "#tl-stop"),
            ("wait", "document.querySelector('.tl-row[data-state=cancelled]')"
                     " && document.querySelector('#tl-status').textContent === 'остановлено'")],
            width=width, mobile=width == 320, touch=width == 320)
    finally:
        gw.chat_error = None
    assert not r.get("failed"), r
    v = r["values"]
    assert v["kept"] == [True, True, True, True]
    assert not problems(r), problems(r)


def test_translate_delete_from_history(browser, live, translator):
    """Крестик строки истории — окно «Удалить перевод?»; «Удалить» — строки нет, показанная запись убрана из окон,
    сервер записи не знает."""
    live.add_user("tl-del")
    translator.chat_script = [["Bonjour"]]
    r = browser.drive(live.url + "/", [*signin("tl-del"), ("wait", READY), add_translator(), finished_record(),
        *go("translate"), ("wait", TL_DONE),
        ("click", ".tl-row[data-state=done] .tl-open"), ("wait", f"{TL_OUTPUT} === 'Bonjour'"),
        ("click", ".tl-row[data-state=done] .tl-delete"),
        ("wait", "document.querySelector('#tl-delete-dialog')?.open"),
        ("eval", "asked", "document.querySelector('#tl-delete-dialog').textContent.includes('Удалить перевод?')"),
        ("click", "#tl-delete-confirm"),
        ("wait", "!document.querySelector('.tl-row') && !document.querySelector('#tl-delete-dialog')?.open"),
        ("eval", "after", f"[{TL_OUTPUT}, document.querySelector('#tl-history').textContent,"
                          " document.querySelector('.tl-acts').hidden]"),
        ("eval", "gone", "fetch('/api/translate/' + window.tid).then(r => r.status)")])
    assert not r.get("failed"), r
    v = r["values"]
    assert v["asked"] is True
    assert v["after"] == ["", "Здесь появятся ваши переводы", True]
    assert v["gone"] == 404
    own = f"404 (Not Found) ({live.url}/api/translate/{v['tid']})"     # сам тест спросил удалённую запись
    assert not [p for p in problems(r) if not p.endswith(own)], problems(r)


def test_translate_keeps_typed_text_while_a_record_is_open(browser, live, translator):
    """05:F12: открытая запись и черновик переживают смену раздела. «Новый перевод» возвращает
    черновик с защитой от автоперезагрузки. Повторное нажатие очищает поле и снимает защиту."""
    live.add_user("tl-typed")
    translator.chat_script = [["Bonjour"]]
    field = "document.querySelector('#tl-input').value"
    open_row = [("click", ".tl-row[data-state=done] .tl-open"), ("wait", f"{TL_OUTPUT} === 'Bonjour'")]
    r = browser.drive(live.url + "/", [*signin("tl-typed"), ("wait", READY), add_translator(), finished_record(),
        *go("translate"), ("wait", TL_DONE),
        set_value("#tl-input", "Мой черновик"),
        *open_row,
        ("eval", "opened", f"[{field}, {REFRESH_VETO}]"),
        *go("chat"), ("wait", "document.querySelector('#chat-input')"),
        *go("translate"), ("wait", f"{TL_DONE} && {TL_OUTPUT} === 'Bonjour' && {field} === 'Привет'"),
        ("click", "#tl-new"),
        ("eval", "fresh", f"[{field}, {TL_OUTPUT}, {REFRESH_VETO}]"),
        ("click", "#tl-new"),
        ("eval", "cleared", f"[{field}, {REFRESH_VETO}]"),
        # удалённая открытая запись: её исходник уходит из поля, возвращается свой черновик
        set_value("#tl-input", "Ещё черновик"), *open_row,
        ("click", ".tl-row[data-state=done] .tl-delete"), ("wait", "document.querySelector('#tl-delete-dialog')?.open"),
        ("click", "#tl-delete-confirm"),
        ("wait", "!document.querySelector('.tl-row') && !document.querySelector('#tl-delete-dialog')?.open"),
        ("eval", "deleted", f"[{field}, {REFRESH_VETO}]")])
    assert not r.get("failed"), r
    v = r["values"]
    assert v["opened"] == ["Привет", True]
    assert v["fresh"] == ["Мой черновик", "", True]
    assert v["cleared"] == ["", False]
    assert v["deleted"] == ["Ещё черновик", True]
    assert not problems(r), problems(r)


def test_translate_redirect_keeps_the_chosen_target(browser, live, translator):
    """05:F17: цель — русский, текст — русский: перевод ушёл на английский. Правый выбор остаётся «русский» (следующий
    текст уйдёт на русский), о перенаправлении говорит состояние, строка истории — «RU → EN»."""
    live.add_user("tl-redirect")
    translator.chat_reply, translator.chat_script = ["ru"], [["Hello"]]
    r = browser.drive(live.url + "/", [*translating("tl-redirect"),
        set_value("#tl-input", "Привет"), ("click", "#tl-go"),
        ("wait", f"{TL_DONE} && {TL_OUTPUT} === 'Hello'"),
        ("eval", "after", f"[...{TL_LANGS}, document.querySelector('#tl-status').textContent,"
                          f" {TL_DONE}.querySelector('.tl-pair').textContent]"),
        ("click", "#tl-swap"),                         # ⇄ — языки перевода на деле: английский → русский
        ("eval", "swapped", f"[...{TL_LANGS}, document.querySelector('#tl-input').value, {TL_OUTPUT}]")])
    assert not r.get("failed"), r
    assert r["values"]["after"] == ["auto", "ru", "Исходник уже на языке перевода — переведено на английский", "RU → EN"]
    assert r["values"]["swapped"] == ["en", "ru", "Hello", "Привет"]
    assert not problems(r), problems(r)


def test_translate_into_arabic_reads_right_to_left(browser, live, translator):
    """05:F13: перевод на арабский — окно перевода справа налево (и при начале латиницей), поле и строки истории —
    `dir="auto"`: арабский текст в поле тоже справа налево."""
    live.add_user("tl-rtl")
    translator.chat_script = [["PDF مرحبا بالعالم."]]
    r = browser.drive(live.url + "/", [*signin("tl-rtl"), ("wait", READY), add_translator(),
        finished_record("Привет, мир.", "ar"),
        *go("translate"), ("wait", TL_DONE),
        ("click", ".tl-row[data-state=done] .tl-open"), ("wait", f"{TL_OUTPUT} === 'PDF مرحبا بالعالم.'"),
        ("eval", "output", "getComputedStyle(document.querySelector('#tl-output')).direction"),
        ("eval", "row", f"{TL_DONE}.querySelector('.tl-to').getAttribute('dir')"),
        ("click", "#tl-new"), set_value("#tl-input", "سلام دنیا"),
        ("eval", "input", "[document.querySelector('#tl-input').matches(':dir(rtl)'),"
                          " getComputedStyle(document.querySelector('#tl-output')).direction]")])
    assert not r.get("failed"), r
    v = r["values"]
    assert v["output"] == "rtl" and v["row"] == "auto"
    assert v["input"] == [True, "ltr"]                 # без записи окно перевода — по своему тексту (пусто — ltr)
    assert not problems(r), problems(r)


def test_translate_delete_window_says_whether_the_scan_stays(browser, live, translator):
    """Ревью: перевод скана и его повтор держат один документ «Сканов» — окно удаления первой записи говорит, что
    скан останется; удалили её — окно оставшейся говорит, что скан уйдёт в корзину и вернётся вместе с переводом."""
    from scans import scan_pdf
    live.add_user("tl-delscan")
    translator.chat_script = [["Страница."], ["Seite."]]
    repeat = f"""(async () => {{ const m = {API}; window.first = {TL_DONE}.dataset.id;
      const job = await m.api('POST', '/api/translate/' + window.first + '/repeat', {{ source_lang: 'en', target_lang: 'de' }});
      for (let t = 0; t < 200; t++) {{
        if ((await m.api('GET', '/api/translate/' + job.id)).state === 'done') return job.id;
        await new Promise((ok) => setTimeout(ok, 50));
      }}
      return null; }})()"""
    row = "document.querySelector(`.tl-row[data-id='${window.first}']`)"
    notes = "[...document.querySelectorAll('#tl-delete-dialog p:not(.error)')].map(p => p.textContent)"
    r = browser.drive(live.url + "/", [*translating("tl-delscan"),
        put_files("#tl-file-input", [("Скан.pdf", scan_pdf("ink"))], "application/pdf"),
        ("wait", "!document.querySelector('#tl-chip').hidden"),
        ("click", "#tl-go"),
        ("wait", TL_DONE),
        ("eval", "again", repeat),
        *go("chat"), ("wait", "document.querySelector('#chat-input')"),
        *go("translate"), ("wait", "document.querySelectorAll('.tl-row[data-state=done]').length === 2"),
        ("eval", "open", f"{row}.querySelector('.tl-delete').click()"),
        ("wait", "document.querySelector('#tl-delete-dialog')?.open"),
        ("eval", "shared", notes),
        ("click", "#tl-delete-confirm"),
        ("wait", "document.querySelectorAll('.tl-row').length === 1 && !document.querySelector('#tl-delete-dialog')"),
        ("click", ".tl-row .tl-delete"),
        ("wait", "document.querySelector('#tl-delete-dialog')?.open"),
        ("eval", "alone", notes)])
    assert not r.get("failed"), r
    v = r["values"]
    assert v["again"] is not None
    assert v["shared"][-1] == "Распознанный документ останется в «Сканах»: его использует повтор этого перевода."
    assert v["alone"][-1] == "Распознанный документ уйдёт из «Сканов» в корзину вместе с переводом и вернётся вместе с ним."
    assert not problems(r), problems(r)


def test_translate_scan_with_an_unread_page_says_so_and_links_to_scans(browser, live, translator):
    """05:F1: перевод скана, где страница не распознана, — «готово», но над переводом и в строке истории — «не
    распознано страниц: 1 из 2» цветом предупреждения, рядом — «Открыть в „Сканах“» на документ записи."""
    from scans import scan_pdf
    live.add_user("tl-unread")
    translator.chat_script = [["Страница."]]
    live.gw.ocr_replies = [(200, {"choices": [{"message": {"content": "# Дог"}, "finish_reason": "length"}]})]
    try:
        r = browser.drive(live.url + "/", [*translating("tl-unread"),
            put_files("#tl-file-input", [("Скан.pdf", scan_pdf("ink", "ink"))], "application/pdf"),
            ("wait", "!document.querySelector('#tl-chip').hidden"),
            ("click", "#tl-go"),
            ("wait", f"{TL_DONE} && !document.querySelector('#tl-scan').hidden"),
            ("eval", "status", "[document.querySelector('#tl-status').textContent,"
                               " document.querySelector('#tl-status').classList.contains('warn')]"),
            ("eval", "link", "document.querySelector('#tl-scan').getAttribute('href')"),
            ("eval", "meta", f"[{TL_DONE}.querySelector('.tl-meta').textContent,"
                             f" {TL_DONE}.querySelector('.tl-meta').classList.contains('warn')]"),
            ("eval", "scan", f"""(async () => (await {API}.api('GET', '/api/translate/' + {TL_DONE}.dataset.id)).scan_id)()""")])
    finally:
        live.gw.ocr_replies = []
    assert not r.get("failed"), r
    v = r["values"]
    assert v["status"] == ["не распознано страниц: 1 из 2", True]
    assert v["link"] == f"#/ocr?id={v['scan']}"
    assert v["meta"][0].endswith(" · не распознано страниц: 1 из 2") and v["meta"][1] is True
    assert not problems(r), problems(r)


def test_translate_scan_shows_markdown_as_a_table(browser, live, translator):
    """05:F7: готовый перевод скана справа — разметкой, как в «Сканах»: таблица HTML — таблицей, `sup` — индексом,
    скрипт — нет; «Скачать ▾» — ещё и .md, а .txt — ячейками через табуляцию; «Копировать» — Markdown."""
    from scans import scan_pdf
    live.add_user("tl-scanmd")
    reply = "# Счёт\n\n<table><tr><td>Площадь</td><td>12 m<sup>2</sup></td></tr></table>\n\n<script>window.pwned = 1</script>"
    translator.chat_script = [[reply]]
    r = browser.drive(live.url + "/", [*translating("tl-scanmd"),
        put_files("#tl-file-input", [("Скан.pdf", scan_pdf("ink"))], "application/pdf"),
        ("wait", "!document.querySelector('#tl-chip').hidden"),
        ("click", "#tl-go"),
        ("wait", f"{TL_DONE} && document.querySelector('#tl-output td')"),
        ("eval", "shown", "[[...document.querySelectorAll('#tl-output td')].map(e => e.textContent),"
                          " document.querySelector('#tl-output h1')?.textContent,"
                          " !!document.querySelector('#tl-output sup'), document.querySelectorAll('#tl-output script').length,"
                          " window.pwned || 0]"),
        ("eval", "formats", "[...document.querySelectorAll('.tl-formats [data-format]:not([hidden])')].map(b => b.dataset.format)"),
        ("eval", "txt", f"fetch('/api/translate/' + {TL_DONE}.dataset.id + '/export?format=txt').then(r => r.text())"),
        ("eval", "clip", "navigator.clipboard.writeText = (t) => { window.copied = t; return Promise.resolve(); }"),
        ("click", "#tl-copy"), ("wait", "window.copied !== undefined"),
        ("eval", "copied", "window.copied"),
        ("eval", "fits", NO_OVERFLOW)], width=320, mobile=True)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["shown"] == [["Площадь", "12 m2"], "Счёт", True, 0, 0]
    assert v["formats"] == ["txt", "md", "docx", "bilingual"]
    assert v["txt"].startswith("Счёт\n\nПлощадь\t12 m²\n")
    assert v["copied"] == reply and v["fits"] is True
    assert not problems(r), problems(r)


def test_translate_without_model_reads_history(browser, live, translator):
    """Раздел без модели: вместо «Перевести», «Файл» и «Фото» — подсказка со ссылкой на настройки; история
    открывается в окнах и скачивается."""
    live.add_user("tl-nomodel")
    translator.chat_script = [["Bonjour"]]
    unlink = f"""(async () => {{ const m = {API};
      const id = (await m.api('GET', '/api/sections')).sections.find(s => s.id === 'translate').links[0].connection.id;
      await m.api('DELETE', '/api/sections/translate/links/' + id); await m.loadMe(); return true; }})()"""
    r = browser.drive(live.url + "/", [*signin("tl-nomodel"), ("wait", READY), add_translator(), finished_record(),
        ("eval", "unlink", unlink),
        *go("translate"), ("wait", f"document.querySelector('#view .hint-bar') && {TL_DONE}"),
        ("eval", "bare", "[!!document.querySelector('#tl-go')?.getClientRects().length, !!document.querySelector('#tl-attach')?.getClientRects().length,"
                         " !!document.querySelector('#tl-attach-menu')?.getClientRects().length,"
                         " document.querySelector('#view .hint-bar a').getAttribute('href')]"),
        ("click", ".tl-row[data-state=done] .tl-open"), ("wait", f"{TL_OUTPUT} === 'Bonjour'"),
        ("eval", "shown", "[document.querySelector('.tl-acts').hidden, document.querySelector('#tl-export').hidden,"
                          " document.querySelector('#tl-continue').hidden]")])
    assert not r.get("failed"), r
    v = r["values"]
    assert v["bare"] == [False, False, False, "#/settings/translate"]
    assert v["shown"] == [False, False, True]
    assert not problems(r), problems(r)


def test_translate_opens_a_record_by_id(browser, live, translator):
    """#/translate?id=<id> («В работе», уведомление, «Поиск»): запись в окнах, её языки, ?id из адреса ушёл;
    адрес записи перевода проходит HREF jobs.js."""
    live.add_user("tl-open")
    translator.chat_script = [["Bonjour"]]
    make = f"""(async () => {{ const m = {API};
      const job = await m.api('POST', '/api/translate', {{ text: 'Привет', source_lang: 'ru', target_lang: 'fr' }});
      for (let t = 0; t < 200; t++) {{
        const item = await m.api('GET', '/api/translate/' + job.id);
        if (item.state === 'done') {{ window.tid = job.id; return job.id; }}
        await new Promise((ok) => setTimeout(ok, 50));
      }}
      return null; }})()"""
    r = browser.drive(live.url + "/", [*signin("tl-open"), ("wait", READY), add_translator(),
        ("eval", "tid", make),
        ("eval", "href", "(async () => (await import('/static/js/jobs.js')).HREF.test('translate?id=a1-b2'))()"),
        ("eval", "go", "location.hash = '#/translate?id=' + window.tid"),
        ("wait", f"{TL_OUTPUT} === 'Bonjour'"),
        ("eval", "shown", f"[location.hash, document.querySelector('#tl-input').value, ...{TL_LANGS},"
                          " document.querySelector('.tl-row[aria-current=true]')?.dataset.id]")])
    assert not r.get("failed"), r
    v = r["values"]
    assert v["tid"] and v["href"] is True
    assert v["shown"] == ["#/translate", "Привет", "ru", "fr", v["tid"]]
    assert not problems(r), problems(r)


@pytest.mark.parametrize("width", [320, 1280])
def test_translate_photo_overlay_and_text_modes(browser, live, spotted, width):
    """Снимок — по умолчанию «Поверх снимка»: блок перевода в рамке своего исходного блока (left = x1 / 10 %),
    шрифт подогнан под рамку, подложка белая и текст тёмный в обеих темах. «Исходник» прячет слой; «Текстом» —
    слева распознанный текст, справа перевод; переключение не распознаёт заново. На 320 px — без прокрутки вбок."""
    login = f"tl-photo{width}"
    live.add_user(login)
    asked = len(live.gw.ocr_requests)
    block = f"{TL_BLOCKS}[0]"
    r = browser.drive(live.url + "/", [*photo_translated(login),
        ("eval", "blocks", f"[...{TL_BLOCKS}].map(b => [b.textContent, b.style.left, b.style.top, b.style.width])"),
        ("eval", "placed", f"""(() => {{ const i = document.querySelector('#tl-photo img').getBoundingClientRect();
          const b = {block}.getBoundingClientRect();
          return [Math.abs(b.left - (i.left + .093 * i.width)) < 1, Math.abs(b.top - (i.top + .146 * i.height)) < 1,
                  Math.abs(b.width - .398 * i.width) < 1, Math.abs(b.height - .068 * i.height) < 1]; }})()"""),
        ("eval", "fitted", f"""(() => {{ const b = {block}; const size = parseFloat(b.style.fontSize);
          const fits = b.scrollWidth <= b.clientWidth && b.scrollHeight <= b.clientHeight;
          b.style.fontSize = (size + 1) + 'px';
          const bigger = b.scrollWidth <= b.clientWidth && b.scrollHeight <= b.clientHeight;
          b.style.fontSize = size + 'px';
          return [size >= 8, size <= b.clientHeight, fits || size === 8, bigger && size < b.clientHeight]; }})()"""),
        ("eval", "light", f"[getComputedStyle({block}).backgroundColor, getComputedStyle({block}).color]"),
        ("eval", "dark", f"""(() => {{ document.documentElement.dataset.theme = 'dark';
          const s = getComputedStyle({block}); const out = [s.backgroundColor, s.color];
          delete document.documentElement.dataset.theme; return out; }})()"""),
        ("eval", "modes", "[document.querySelector('#tl-mode-overlay').getAttribute('aria-pressed'),"
                          " document.querySelector('#tl-mode-text').getAttribute('aria-pressed'),"
                          " document.querySelector('#tl-output').hidden, document.querySelector('.tl-source-text').hidden,"
                          " document.querySelector('#tl-original').getAttribute('aria-pressed')]"),
        ("eval", "fits", NO_OVERFLOW),
        ("click", "#tl-original"),
        ("eval", "original", "[document.querySelector('#tl-original').getAttribute('aria-pressed'),"
                             " document.querySelector('#tl-photo .tl-layer').hidden,"
                             " !document.querySelector('#tl-photo').hidden]"),
        ("click", "#tl-mode-text"),
        ("eval", "text", f"[{TL_OUTPUT}, document.querySelector('#tl-output').hidden,"
                         " document.querySelector('.tl-source-text').textContent, document.querySelector('.tl-source-text').hidden,"
                         " document.querySelector('#tl-photo').hidden, document.querySelector('#tl-save').closest('[hidden]') !== null]"),
        ("click", "#tl-mode-overlay"),
        ("eval", "back", "[document.querySelector('#tl-output').hidden, document.querySelector('#tl-photo').hidden]")],
        width=width, mobile=width < 760)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["blocks"] == [["Выход", "9.3%", "14.6%", "39.8%"], ["Только персонал", "19.3%", "64%", "18.6%"]]
    assert v["placed"] == [True, True, True, True]
    assert v["fitted"] == [True, True, True, False], v["fitted"]   # наибольший помещающийся кегль
    white, ink = "rgba(255, 255, 255, 0.92)", "rgb(17, 17, 17)"
    assert v["light"] == [white, ink] and v["dark"] == [white, ink]
    assert v["modes"] == ["true", "false", True, True, "false"]
    assert v["fits"] is True
    assert v["original"] == ["true", True, True]
    assert v["text"] == ["Выход\nТолько персонал", False, "Exit\nStaff only", False, True, True]
    assert v["back"] == [True, False]
    assert len(live.gw.ocr_requests) == asked + 1                    # переключение не распознаёт заново
    assert not problems(r), problems(r)


@pytest.mark.parametrize("width", [320, 1280])
def test_translate_photo_save_gives_a_png(browser, live, spotted, width):
    """«Сохранить снимок» — PNG в натуральном размере: снимок, на месте блока — белая подложка с тёмным текстом,
    вне блоков — исходные пиксели; имя «<имя>.<язык>.png». На iPhone — меню «Поделиться» с тем же PNG.
    Кегль блока на PNG подогнан под рамку в натуральном размере, а не перенят с экрана: на 320 px рамка «Только
    персонал» на экране ниже 8 px, а на PNG текст блока нарисован весь и не выходит за рамку."""
    login = f"tl-save{width}"
    live.add_user(login)
    spy = """(() => { window.clicked = []; window.made = []; window.drawn = [];
      HTMLAnchorElement.prototype.click = function () {
        window.clicked.push([this.getAttribute('href').slice(0, 5), this.getAttribute('download')]); };
      const real = URL.createObjectURL; URL.createObjectURL = (b) => { window.made.push(b); return real.call(URL, b); };
      const fill = CanvasRenderingContext2D.prototype.fillText;
      CanvasRenderingContext2D.prototype.fillText = function (text, x, y) {
        window.drawn.push([text, x, y, parseFloat(this.font), this.measureText(text).width, this.canvas.width]);
        return fill.apply(this, arguments); };
      return true; })()"""
    png = """(async () => { const b = window.made[0]; const u = new Uint8Array(await b.arrayBuffer()); let s = '';
      for (const x of u) s += String.fromCharCode(x); return [b.type, btoa(s)]; })()"""
    r = browser.drive(live.url + "/", [*photo_translated(login),
        *go("chat"), ("wait", "document.querySelector('#chat-input')"),          # снова — из истории
        *go("translate"), ("wait", TL_DONE), ("click", ".tl-row[data-state=done] .tl-open"), ("wait", TL_FITTED),
        ("eval", "screen", f"{TL_BLOCKS}[1].clientHeight"),
        ("eval", "spy", spy),
        ("click", "#tl-save"),
        ("wait", "window.clicked.length === 1 && !document.querySelector('#tl-save').disabled"),
        ("eval", "clicked", "window.clicked[0]"),
        ("eval", "drawn", "window.drawn"),
        ("eval", "png", png),
        iphone(),
        ("click", "#tl-save"),
        ("wait", "window.shared.length === 1"),
        ("eval", "shared", "window.shared[0]")],
        width=width, mobile=width < 760)
    assert not r.get("failed"), r
    v = r["values"]
    if width == 320:
        assert v["screen"] < 16, v["screen"]                         # на экране блок мельче, чем в PNG
    # Каждая строка, что canvas нарисовал в рамке блока (по вертикали — с запасом на обрезанные строки ниже
    # рамки): текст блока целиком, кегль не меньше 8, строка не выходит за рамку ни вправо, ни вниз.
    width_px, height_px = TL_SIGN[:2]
    for text, (x1, y1, x2, y2) in [("Выход", (93, 146, 491, 214)), ("Только персонал", (193, 640, 379, 706))]:
        left, top = x1 * width_px / 1000, y1 * height_px / 1000
        right, bottom = x2 * width_px / 1000, y2 * height_px / 1000
        lines = [d for d in v["drawn"] if d[5] == width_px and left <= d[1] < right
                 and top <= d[2] < bottom + 2 * (bottom - top)]
        assert " ".join(d[0] for d in lines) == text, (text, lines)
        for line, x, y, size, measured, _ in lines:
            assert size >= 8 and x + measured <= right + 0.5 and y + size <= bottom + 0.5, (text, lines)
    assert v["clicked"] == ["blob:", "Вывеска.ru.png"]
    assert v["png"][0] == "image/png"
    with Image.open(io.BytesIO(base64.b64decode(v["png"][1]))) as im:
        rgb = im.convert("RGB")
        assert rgb.size == TL_SIGN[:2]
        assert rgb.getpixel((10, 10)) == TL_SIGN[2]                  # вне блоков — снимок как есть
        assert all(c > 225 for c in rgb.getpixel((95, 89)))           # угол рамки «Выход» — подложка
        assert all(c > 225 for c in rgb.getpixel((489, 127)))
        assert rgb.getpixel((88, 140)) == TL_SIGN[2]                  # рядом, но вне рамки
        darkest = min(sum(rgb.getpixel((x, y))) for x in range(93, 491, 3) for y in range(88, 128, 2))
        assert darkest < 200                                         # текст перевода нарисован
    assert v["shared"] == [[".png", "image/png", True]]
    assert not problems(r), problems(r)
