"""Основные поля разделов: единый вид, нижнее положение и настоящие действия вложений."""
import pytest

from fake_bridge import pid
from fakes import PNG_REAL
from test_codex import CATALOG
from test_ui_browser import (CODE_CHAT_A, add_gateway, add_translator, code_free_machine,
    code_online, code_session, live)
from test_ui_design_tokens import cookie_for, engine, shell
from test_ui_webkit import pw

pytestmark = [pytest.mark.integration, pytest.mark.timeout(120)]


UPLOADS = [{'name': 'shot.png', 'mimeType': 'image/png', 'buffer': PNG_REAL},
           {'name': 'notes.txt', 'mimeType': 'text/plain', 'buffer': b'notes for the model'}]


def assert_message_action_icons(message, count):
    row = message.locator('.msg-user-actions')
    pw.expect(row.locator('button:visible > svg')).to_have_count(count)
    pw.expect(row.get_by_role('button', name='Копировать', exact=True)).to_be_visible()
    pw.expect(row.get_by_role('button', name='Изменить', exact=True)).to_be_visible()
    pw.expect(row.get_by_role('button', name='Удалить', exact=True)).to_be_visible()
    layout = row.evaluate("""row => {
      const date = row.querySelector('.msg-time').getBoundingClientRect();
      const copy = row.querySelector('.msg-copy').getBoundingClientRect();
      const remove = row.querySelector('.msg-delete-turn').getBoundingClientRect();
      const message = row.parentElement;
      const bounds = message.getBoundingClientRect();
      const style = getComputedStyle(message);
      return {
        rowStart: date.left - row.getBoundingClientRect().left,
        messageStart: date.left - bounds.left - parseFloat(style.paddingLeft),
        messageEnd: remove.right - bounds.right + parseFloat(style.paddingRight),
        inline: date.right < copy.left && date.top < copy.bottom && copy.top < date.bottom,
        rowWidth: row.getBoundingClientRect().width, timeWidth: date.width, buttonWidth: remove.width,
      };
    }""")
    assert all(abs(layout[edge]) <= 1 for edge in ('rowStart', 'messageStart', 'messageEnd')), layout
    assert layout['inline'], layout


def copy_and_paste(page, message, field, *, menu=False):
    # ClipboardItem и paste настоящие, системный буфер компьютера тест не меняет.
    page.evaluate("""() => {
      Object.defineProperty(navigator, 'clipboard', {configurable: true, value: {
        write: async ([item]) => {
          const transfer = new DataTransfer();
          for (const type of ['text/plain', 'text/html']) transfer.setData(type, await (await item.getType(type)).text());
          const png = await item.getType('image/png');
          transfer.items.add(new File([png], 'screen.png', {type: png.type}));
          window.transfer = transfer;
        }
      }});
    }""")
    if menu:
        message.locator('.bubble').click(button='right')
        page.locator('#msg-menu').get_by_text('Копировать', exact=True).click()
    else:
        message.locator('.msg-copy').click()
    pw.expect(message.locator('.msg-copy')).to_have_text('Скопировано')
    assert page.evaluate("window.transfer.files[0].size > 0 && window.transfer.files[0].type === 'image/png'")
    assert 'notes.txt' in page.evaluate("window.transfer.getData('text/plain')")
    field.evaluate("""el => {
      el.focus();
      el.dispatchEvent(new ClipboardEvent('paste', {clipboardData: window.transfer, bubbles: true, cancelable: true}));
    }""")


@pytest.mark.parametrize('cli', ['claude', 'codex'])
def test_stopped_agent_prompt_with_image_and_document(engine, live, cli):
    login = f'stop-{cli}-{engine.browser_type.name}'
    cookie = cookie_for(live, login)
    machine = code_free_machine({CODE_CHAT_A: {**code_session('Задание'), 'engine': cli}})
    if cli == 'codex':
        machine.codex = CATALOG
    machine.attachments = machine.chat_fork = machine.chat_control = True
    aid, channel = code_online(live, login, machine)
    try:
        context, page = shell(engine, live, cookie, width=320, touch=True,
                              route=f'#/code/{aid}/{pid("alpha")}/{CODE_CHAT_A}')
        with context:
            field = page.locator('#code-text')
            files = page.locator('#code-images .code-image')
            field.fill('Проверь')
            page.locator('#code-image-input').set_input_files(UPLOADS)
            pw.expect(files).to_have_count(2)
            page.locator('#code-send').tap()
            page.locator('#code-stop').tap()
            pw.expect(page.locator('#code-stop')).to_be_hidden()
            user = page.locator('#code-feed .code-msg.user').first
            pw.expect(user.locator('.msg-user-actions button')).to_have_count(3)
            user.locator('.code-user-text').evaluate("""async (text) => {
              const { LONG_PRESS_MS } = await import('/static/js/message-menu.js');
              const rect = text.getBoundingClientRect();
              const start = new Event('touchstart', {bubbles: true});
              Object.defineProperty(start, 'touches', {value: [{clientX: rect.x + 1, clientY: rect.y + 1}]});
              text.dispatchEvent(start);
              await new Promise(resolve => setTimeout(resolve, LONG_PRESS_MS + 25));
              text.dispatchEvent(new Event('touchend', {bubbles: true, cancelable: true}));
            }""")
            page.locator('#msg-menu').get_by_role('menuitem', name='Вернуть в поле').tap()
            pw.expect(field).to_have_value('Проверь')
            pw.expect(files).to_have_count(2)
            field.fill('Исправь')
            machine.script = [{'k': 'done', 'status': 'done'}]
            page.locator('#code-send').tap()
            pw.expect(files).to_have_count(0)
            turns = [r for r in machine.requests if r['op'] == 'turn']
            assert [r['text'] for r in turns] == ['Проверь', 'Исправь']
            for key in ('images', 'attachments'):
                assert turns[0][key] == turns[1][key]
            copy_and_paste(page, user, field)
            pw.expect(field).to_have_value('Проверь')
            pw.expect(files).to_have_count(2)
            # В истории моста исходное имя документа сопровождается уже недействующим временным путём.
            history = machine.projects['alpha']['chats'][CODE_CHAT_A]['messages']
            history[0]['text'] += ('\n\nAttached files are available on this computer until the task finishes. '
                                   'Read the files you need at the given paths; the names below are file metadata.\n'
                                   '[{"name":"notes.txt","mime":"text/plain","path":"tmp/file-1.txt"}]')
            user.locator('.code-user-text').dispatch_event('contextmenu')
            page.locator('#msg-menu').get_by_role('menuitem', name='Создать ветку до этого сообщения').tap()
            page.locator(f'#code-chat[data-loaded="1"]:not([data-chat="{CODE_CHAT_A}"])').wait_for()
            pw.expect(field).to_have_value('Проверь')
            pw.expect(files).to_have_count(2)
            assert page.locator('#code-feed .code-msg').count() == 0
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            page.evaluate("hash => location.hash = hash", f'#/code/{aid}/{pid("alpha")}/{CODE_CHAT_A}')
            page.locator(f'#code-chat[data-loaded="1"][data-chat="{CODE_CHAT_A}"]').wait_for()
            pw.expect(user.locator('.code-user-text')).to_have_text('Проверь')
            pw.expect(user.locator('.code-sent-file')).to_have_text('notes.txt')
    finally:
        channel.stop()


@pytest.mark.parametrize('width', [320, 1280])
def test_codex_edits_and_deletes_the_last_prompt_and_previews_its_image(engine, live, width):
    login = f'message-actions-{engine.browser_type.name}-{width}'
    cookie = cookie_for(live, login)
    previous = {'id': 'first', 'role': 'user', 'text': 'Предыдущее задание'}
    session = {**code_session('Правка', messages=[previous, {'id': 'answer', 'role': 'assistant', 'text': 'Первый ответ'}]),
               'engine': 'codex'}
    machine = code_free_machine({CODE_CHAT_A: session})
    machine.codex = CATALOG
    machine.images = machine.history_images = machine.chat_control = machine.codex_prompt_revert = True
    machine.script = [{'k': 'text', 'text': 'Ответ на ошибочное задание'}]
    aid, channel = code_online(live, login, machine)
    route = f'#/code/{aid}/{pid("alpha")}/{CODE_CHAT_A}'
    try:
        context, page = shell(engine, live, cookie, width=width, touch=width == 320, route=route)
        with context:
            page.locator('#code-text').fill('Ошибочное задание')
            page.locator('#code-image-input').set_input_files(UPLOADS[:1])
            page.locator('#code-send').click()
            tail = page.locator('#code-feed .code-msg.user').last
            preview = page.locator('#code-result-preview')
            tail.get_by_role('button', name='Открыть изображение').click()
            pw.expect(preview.locator('img')).to_be_visible()
            preview.get_by_role('button', name='Закрыть').click()
            page.locator('#code-stop').click()
            pw.expect(tail.locator('.msg-edit')).to_be_enabled()
            tail.get_by_role('button', name='Открыть изображение').click()
            pw.expect(preview.locator('img')).to_be_visible()
            preview.get_by_role('button', name='Закрыть').click()
            assert_message_action_icons(tail, 3)
            pw.expect(page.locator('#code-feed .code-msg.user').first.locator('.msg-delete-turn')).to_be_disabled()
            page.locator('#code-text').fill('Отдельный черновик')
            tail.locator('.msg-edit').click()
            editor = page.locator('#code-prompt-editor')
            pw.expect(editor.locator('textarea')).to_have_value('Ошибочное задание')
            editor.locator('textarea').fill('Исправленное задание')
            machine.script = [{'k': 'text', 'text': 'Новый ответ'}, {'k': 'done', 'status': 'done'}]
            editor.get_by_role('button', name='Отправить изменённое сообщение').click()
            pw.expect(editor).to_have_count(0)
            pw.expect(page.locator('#code-feed .code-msg.user')).to_have_count(2)
            pw.expect(tail.locator('.code-user-text')).to_have_text('Исправленное задание')
            pw.expect(page.locator('#code-feed .code-msg.assistant').last).to_contain_text('Новый ответ')
            pw.expect(page.locator('#code-text')).to_have_value('Отдельный черновик')
            pw.expect(tail.locator('.msg-delete-turn')).to_be_enabled()
            turns = [r for r in machine.requests if r['op'] == 'turn']
            assert len(turns) == 2 and all(r['chat'] == CODE_CHAT_A for r in turns)
            assert turns[1]['replace_message_id'] == 'm-2' and turns[1]['images'] == turns[0]['images']
            tail.locator('.msg-delete-turn').click()
            editor.get_by_role('button', name='Удалить', exact=True).click()
            pw.expect(page.locator('#code-feed .code-msg.user')).to_have_count(1)
            page.reload()
            pw.expect(tail.locator('.code-user-text')).to_have_text('Предыдущее задание')
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    finally:
        channel.stop()


@pytest.mark.parametrize('width', [320, 1280])
def test_project_stop_during_send_and_reuse_attachments(engine, live, width):
    cookie = cookie_for(live, f'stop-chat-{engine.browser_type.name}-{width}')
    context, page = shell(engine, live, cookie, width=width, touch=width == 320, route='#/photo')
    with context:
        page.evaluate(add_gateway()[2])
        page.evaluate("""async () => {
          const {api} = await import('/static/js/api.js');
          const project = await api('POST', '/api/chat-projects', {name: 'Вложения'});
          location.hash = '#/chat?p=' + project.id + '&new=1';
        }""")
        field = page.locator('#chat-input')
        files = page.locator('#composer .att-chip')
        field.fill('Проверь')
        page.locator('#attach').set_input_files(UPLOADS)
        pw.expect(files).to_have_count(2)
        # Нажатие «Остановить» до получения сервером POST /turns.
        page.evaluate("""() => {
          const send = window.fetch;
          window.fetch = async (url, opts) => {
            if (String(url).endsWith('/turns')) {
              window.fetch = send;
              await new Promise(resolve => { window.releaseTurn = resolve; });
            }
            return send(url, opts);
          };
        }""")
        live.gw.chat_hold = True
        try:
            page.locator('#send').click()
            pw.expect(page.locator('.msg.assistant')).to_be_visible()
            pw.expect(page.locator('.msg.assistant .msg-time')).to_be_hidden()
            pw.expect(page.locator('.msg.assistant .msg-model')).to_be_hidden()
            page.locator('#stop').click()
            page.evaluate("window.releaseTurn()")
            pw.expect(page.locator('#stop')).to_be_hidden(timeout=4000)
            pw.expect(page.locator('.msg.assistant .msg-meta')).to_contain_text('остановлено')
            pw.expect(page.locator('.msg.assistant .msg-time')).to_be_visible()
        finally:
            live.gw.chat_hold = False
        user = page.locator('#messages .msg.user')
        assert_message_action_icons(user, 3)
        user.locator('.att-thumb').click()
        pw.expect(page.locator('#att-photo-dialog img')).to_be_visible()
        page.locator('#att-photo-dialog').get_by_role('button', name='Закрыть').click()
        user.locator('.msg-edit').click()
        pw.expect(page.locator('#send')).to_have_accessible_name('Отправить изменённое сообщение')
        pw.expect(field).to_have_value('Проверь')
        pw.expect(files).to_have_count(2)
        files.last.locator('.att-remove').click()
        page.locator('.chat-edit-cancel').click()
        pw.expect(files).to_have_count(0)
        copy_and_paste(page, user, field, menu=True)
        pw.expect(field).to_have_value('Проверь')
        pw.expect(files).to_have_count(2)
        assert page.locator('#messages .msg.user .att').count() == 2
        # У правки свои файлы. Удаляем один, отправляем, прежняя вставка остаётся в черновике.
        user.locator('.msg-edit').click()
        files.last.locator('.att-remove').click()
        field.fill('Исправь')
        page.locator('#send').click()
        pw.expect(user.locator('.bubble')).to_have_text('Исправь')
        pw.expect(user.locator('.att')).to_have_count(1)
        pw.expect(page.locator('#send')).to_be_visible()
        pw.expect(page.locator('#send')).to_have_accessible_name('Отправить')
        pw.expect(field).to_have_value('Проверь')
        pw.expect(files).to_have_count(2)
        parts = live.gw.chat_requests[-1]['messages'][-1]['content']
        assert any(p.get('type') == 'image_url' for p in parts)
        assert not any('notes for the model' in p.get('text', '') for p in parts)


@pytest.mark.parametrize('width', [320, 1280])
def test_fork_from_open_menu_survives_history_refresh(engine, live, width):
    cookie = cookie_for(live, f'fork-refresh-{engine.browser_type.name}-{width}')
    context, page = shell(engine, live, cookie, width=width, touch=width == 320, route='#/photo')
    with context:
        page.evaluate(add_gateway()[2])
        page.evaluate("location.hash = '#/chat?new=1'")
        field = page.locator('#chat-input')
        field.fill('Продолжим отсюда')
        # Удерживаем ответ истории до открытия меню на локальном сообщении.
        page.evaluate("""() => {
          const send = window.fetch;
          window.fetch = async (url, opts) => {
            const response = await send(url, opts);
            if (opts?.method === 'GET' && url.startsWith('/api/chats/') && url.includes('since=')) {
              window.fetch = send;
              await new Promise(resolve => { window.releaseHistory = resolve; });
            }
            return response;
          };
        }""")
        page.locator('#send').click()
        page.wait_for_function('() => !!window.releaseHistory')
        chat = page.url.rsplit('/', 1)[-1]
        user = page.locator('#messages .msg.user')
        original = user.element_handle()
        message = original.get_attribute('data-id')
        user.dispatch_event('contextmenu')
        fork = page.locator('#msg-menu .msg-fork')
        pw.expect(fork).to_have_text('Создать ветку до этого сообщения')
        page.evaluate('window.releaseHistory()')
        page.wait_for_function('node => !node.isConnected', arg=original)
        pw.expect(user).to_have_attribute('data-id', message)
        with page.expect_request(f'**/api/chats/{chat}/fork') as request:
            if width == 320:
                fork.tap()
            else:
                fork.click()
        assert request.value.post_data_json == {'message_id': message}
        pw.expect(field).to_have_value('Продолжим отсюда')
        pw.expect(user).to_have_count(0)
        assert page.url.rsplit('/', 1)[-1] != chat


@pytest.mark.parametrize('width', [320, 390, 1280])
def test_voice_hint_keeps_speech_field_under_finger(engine, live, width):
    """Пользователь нацелился на поле до загрузки голосов, а коснулся экрана после неё."""
    cookie = cookie_for(live, f'voice-hint-{engine.browser_type.name}-{width}')
    context, page = shell(engine, live, cookie, width=width, height=760, touch=True, service_workers='block')
    with context:
        page.evaluate(add_gateway()[2])
        field = page.locator('#speech-text')
        initial = []

        def load_voices(route):
            initial.append(field.bounding_box())
            route.continue_()

        page.route('**/api/voices', load_voices)
        page.evaluate("location.hash = '#/speech'")
        page.locator('#speech-voice-hint').wait_for()
        box, = initial
        x, y = box['x'] + box['width'] / 2, box['y'] + box['height'] / 2
        assert page.evaluate('([x,y]) => document.elementFromPoint(x,y)?.id', [x, y]) == 'speech-text'
        page.touchscreen.tap(x, y)
        pw.expect(field).to_be_focused()
        page.keyboard.insert_text('кот')
        count = page.locator('#speech-count')
        pw.expect(field).to_have_value('кот')
        pw.expect(count).to_have_text('3 / 200 000')
        page.locator('#speech-composer .field-clear').tap()
        pw.expect(field).to_have_value('')
        pw.expect(count).to_have_text('0 / 200 000')


@pytest.mark.parametrize('width', [320, 393, 1280])
def test_main_composers_share_styles_and_remain_below_scrolling_content(engine, live, width, tmp_path):
    login = f'composer-{engine.browser_type.name}-{width}'
    cookie = cookie_for(live, login)
    machine = code_free_machine({CODE_CHAT_A: code_session('Поле ввода')})
    aid, channel = code_online(live, login, machine)
    try:
        context, page = shell(engine, live, cookie, width=width, touch=width < 760, route='#/photo')
        with context:
            page.evaluate(add_gateway()[2])
            page.evaluate(add_translator()[2])
            common = None
            for section, field, upload in [
                ('chat', '#chat-input', '.attach'), ('photo', '#photo-prompt', '#chip-photo'),
                ('video', '#video-prompt', '#video-pick'), ('speech', '#speech-text', None),
                ('translate', '#tl-input', '#tl-attach'),
                (f'code/{aid}/{pid("alpha")}/{CODE_CHAT_A}', '#code-text', '#code-attach'),
            ]:
                route = 'chat?new=1' if section == 'chat' else section
                page.evaluate('route => {location.hash="#/"+route}', route)
                input_field = page.locator(field)
                pw.expect(input_field).to_be_visible()
                form = input_field.locator('xpath=ancestor::*[contains(concat(" ",normalize-space(@class)," ")," composer ")]')
                styles = input_field.evaluate('e => {const s=getComputedStyle(e),f=getComputedStyle(e.closest(".composer"));'
                    'return [s.fontFamily,s.fontSize,s.lineHeight,s.paddingTop,s.paddingBottom,s.minHeight,f.padding,f.borderRadius];}')
                if common is None:
                    common = styles
                assert styles == common, (section, styles, common)
                input_field.fill('Строка\nСтрока\nСтрока')
                three = input_field.evaluate('e=>{const s=getComputedStyle(e),f=e.closest(".composer"),c=getComputedStyle(f);'
                    'return {height:e.clientHeight,line:parseFloat(s.lineHeight),padding:parseFloat(s.paddingTop)+parseFloat(s.paddingBottom),'
                    'form:f.getBoundingClientRect().height,top:parseFloat(c.paddingTop),side:parseFloat(c.paddingLeft),gap:parseFloat(c.rowGap)};}')
                assert abs(three['height'] - (3 * three['line'] + three['padding'])) <= 2, (section, three)
                assert three['top'] <= 6 and three['side'] <= 8 and three['gap'] <= 4, (section, three)
                if section.startswith('code/'):
                    form.screenshot(path=str(tmp_path / f'composer-three-lines-{width}.png'))
                input_field.fill('Строка\nСтрока\nСтрока\nСтрока')
                assert form.evaluate('f=>f.getBoundingClientRect().height') >= three['form'] + three['line'] - 3, section
                input_field.fill('')
                assert input_field.evaluate('e=>e.clientHeight') <= three['height'] + 1, section
                input_field.fill('Проверка')
                assert form.evaluate('f => {const t=f.querySelector(".field-tools"),c=[...t.children].filter(e=>!e.hidden);'
                    'return getComputedStyle(t).flexDirection==="column" && c.every((e,i)=>!i || '
                    'e.getBoundingClientRect().top>=c[i-1].getBoundingClientRect().bottom-1);}')
                if upload:
                    trigger = form.locator(upload)
                    if section == 'chat':
                        form.locator('.add-source').click()
                    if section == 'translate':
                        trigger.click()
                        trigger = page.locator('#tl-attach-menu').get_by_role('menuitem', name='Файл', exact=True)
                    with page.expect_file_chooser():
                        trigger.click()
                form.locator('.field-clear').click()
                pw.expect(input_field).to_have_value('')
                # A long result must scroll above the composer, preserving its position.
                page.evaluate('()=>{const s=document.querySelector(".messages,.photo-feed,.video-feed,.speech-feed,.tl-view,.code-chat-scroll");'
                    'const n=document.createElement("div");n.style.height="2000px";n.style.flex="none";s.append(n);s.scrollTop=1000;}')
                for height, font, scale in [(852, 1, 1), (580, 1.25, 1), (580, 1.5, .75)]:
                    page.set_viewport_size({'width': width, 'height': height})
                    page.evaluate('({font,scale})=>{const r=document.documentElement;r.style.zoom=scale;'
                        'r.style.setProperty("--ui-scale",scale);r.style.setProperty("--font-scale",font);}',
                        {'font': font, 'scale': scale})
                    input_field.fill('Длинный текст запроса.\n' * 30)
                    page.evaluate('() => new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)))')
                    bounds = form.evaluate('f=>{const r=f.getBoundingClientRect(),rail=document.querySelector("#rail").getBoundingClientRect();'
                        'return {left:r.left,right:r.right,bottom:r.bottom,nav:rail.top,width:innerWidth,height:innerHeight,'
                        'scroll:f.scrollWidth,client:f.clientWidth};}')
                    assert bounds['left'] >= 0 and bounds['right'] <= bounds['width'] + 1 and bounds['bottom'] <= (
                        bounds['nav'] if width <= 760 else bounds['height']) + 1 and bounds['scroll'] <= bounds['client'] + 1, f'{section} {height} {font} {scale} {bounds}'
                    assert form.evaluate('f=>{const r=f.getBoundingClientRect(),p=f.parentElement.getBoundingClientRect();'
                        'return Math.abs(r.bottom-p.bottom)<28;}'), (section, height)
                page.screenshot(path=str(tmp_path / f'composer-{section.split("/")[0]}-{width}.png'))
                page.evaluate('()=>{const r=document.documentElement;r.style.zoom=1;r.style.setProperty("--ui-scale",1);'
                    'r.style.setProperty("--font-scale",1);}')
                page.set_viewport_size({'width': width, 'height': 852})
    finally:
        channel.stop()


def test_translate_attachment_picker_and_clear_keep_source_actions(engine, live):
    cookie = cookie_for(live, f'composer-files-{engine.browser_type.name}')
    context, page = shell(engine, live, cookie, width=393, touch=True)
    with context:
        page.evaluate(add_translator()[2])
        page.evaluate('location.hash="#/translate"')
        page.locator('#tl-attach').wait_for()
        page.locator('#tl-photo-input').set_input_files({'name': 'source.png', 'mimeType': 'image/png', 'buffer': PNG_REAL})
        pw.expect(page.locator('#tl-chip')).to_contain_text('source.png')
        pw.expect(page.locator('#tl-attach')).to_be_visible()
        page.locator('#tl-chip-x').click()
        pw.expect(page.locator('#tl-input')).to_be_visible()
        pw.expect(page.locator('#tl-input')).to_have_value('')
