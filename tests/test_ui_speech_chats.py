"""Лента озвучек, просмотр и правка на телефоне и компьютере."""
import pytest

import media
from conftest import T0
from fakes import WAV_FAKE
from test_ui_browser import (API, ARCHIVED, CLICKS, NO_OVERFLOW, READY, add_gateway, add_voice, browser, go,  # noqa: F401
                             is_open, live, live_sql, long_press, problems, signin)

pytestmark = [pytest.mark.integration, pytest.mark.timeout(120)]


@pytest.mark.parametrize('width', [320, 1280])
def test_audio_selection_downloads_and_trashes_only_selected_records(browser, live, width):
    login = f'audio-select-{width}'
    uid = live.add_user(login)
    media_ids = [media.save(uid, WAV_FAKE, 'audio/wav', f'{n}.wav') for n in range(2)]
    ids = [f'{uid:08x}{n:024x}' for n in range(3)]
    for n, (sid, mid) in enumerate(zip(ids, [*media_ids, None])):
        live_sql(live, "INSERT INTO speeches(id,user_id,model,voice,text,media_id,state,detail,created)"
                 " VALUES (?,?,'tts','v',?,?,?,'',?)",
                 (sid, uid, f'Озвучка {n}', mid, 'done' if mid else 'error', T0 - n))
    def row(n):
        return f'.sp-feed-card[data-id="{ids[n]}"]'
    enter = [long_press(f'{row(0)} .sp-item')] if width == 320 else [('click', '#speech-select'), ('click', row(0))]
    result = browser.drive(live.url + '/', [*signin(login), ('wait', READY), *go('speech'),
        ('wait', "document.querySelectorAll('.sp-feed-card').length === 3"),
        ('eval', 'clickSpy', CLICKS), ('eval', 'archiveSpy', ARCHIVED),
        *enter, ('click', row(1)),
        ('eval', 'selected', "document.querySelector('#speech-select-count').textContent"),
        ('eval', 'noViewer', "!document.querySelector('#sp-viewer')"),
        ('eval', 'fits', NO_OVERFLOW),
        ('click', '#speech-select-download'), ('wait', "window.clicked.length === 1 && !document.querySelector('.speech[data-selecting]')"),
        ('eval', 'archive', "window.archived"),
        ('eval', 'zip', "fetch(window.clicked[0][0]).then(async r => [r.headers.get('content-type'), ...(new Uint8Array(await r.arrayBuffer())).slice(0,2)])"),
        ('click', '#speech-select'), ('click', '.speech-feed .day-pick'), ('click', row(2)),
        ('click', '#speech-select-delete'), ('wait', is_open('#speech-select-delete-dialog')),
        ('click', '#speech-select-delete-confirm'),
        ('wait', "document.querySelectorAll('.sp-feed-card').length === 1 && !document.querySelector('.speech[data-selecting]')"),
        ('eval', 'remaining', "document.querySelector('.sp-feed-card').dataset.id")],
        width=width, mobile=width == 320)
    assert not result.get('failed') and not problems(result), result
    values = result['values']
    assert values['selected'] == 'Выбрано 2' and values['noViewer'] and values['fits']
    assert values['archive'] == [media_ids] and values['zip'] == ['application/zip', 80, 75]
    assert values['remaining'] == ids[2] and [s for s in result['sent'] if s.startswith('DELETE ')] == [
        f'DELETE /api/speeches/{sid}' for sid in ids[:2]]


def test_drop_text_into_speech_uses_the_composer_draft(browser, live):
    login = 'speech-drop'
    live.add_user(login)
    drop = """(() => {
      const data = new DataTransfer();
      const target = document.querySelector('#speech-feed');
      const event = (type) => new DragEvent(type, {bubbles: true, cancelable: true, dataTransfer: data});
      data.items.add(new File(['Вторая строка.'], 'speech.txt', {type: 'text/plain'}));
      target.dispatchEvent(event('dragover'));
      const highlighted = document.querySelector('.speech.file-drop-active') !== null;
      return highlighted && !target.dispatchEvent(event('drop'));
    })()"""
    result = browser.drive(live.url + '/', [*signin(login), ('wait', READY), add_gateway(),
        *go('speech'), ('wait', "document.querySelector('#speech-attach:not([disabled])')"),
        ('type', '#speech-text', 'Черновик.'), ('eval', 'drop', drop),
        ('wait', "document.querySelector('#speech-text').value === 'Черновик.\\n\\nВторая строка.'"),
        ('eval', 'cleared', "!document.querySelector('.speech.file-drop-active')")], width=1280)
    assert not result.get('failed') and not problems(result), result
    assert result['values']['drop'] and result['values']['cleared']


@pytest.mark.parametrize('width', [320, 1280])
def test_generation_tabs_and_audio_feed_views(browser, live, width, tmp_path):
    login = f'audio-layout-{width}'
    live.add_user(login)
    result = browser.drive(live.url + '/', [*signin(login), ('wait', READY), add_gateway(), add_voice(),
        ('click', '#rail a[data-section=generation]'),
        ('wait', "document.querySelector('.section-tabs [data-section=photo][aria-current]')"),
        ('click', '.section-tabs a[data-section=speech]'), ('wait', "document.querySelector('#chip-voice option')"),
        ('type', '#speech-text', 'Проверка ленты аудио.'), ('click', '#speech-go'),
        ('wait', "document.querySelector('#speech-feed[data-view=table] .sp-feed-download[href]')"),
        ('eval', 'columns', "getComputedStyle(document.querySelector('.sp-feed-card')).gridTemplateColumns.split(' ').map(parseFloat)"),
        ('eval', 'noNewChat', "!document.querySelector('#sp-new')"),
        ('eval', 'download', "document.querySelector('.sp-feed-download').getAttribute('href')"),
        ('click', '.sp-feed-card .cell-prompt'), ('wait', "document.querySelector('.sp-record audio[src]')"),
        ('click', '#sp-viewer .dialog-close'),
        ('click', '#speech-view'), ('click', '#speech-view-tiles'),
        ('eval', 'tiles', "getComputedStyle(document.querySelector('#speech-feed .feed-grid')).display"),
        ('click', '#speech-view'), ('click', '#speech-view-preview'),
        ('wait', "document.querySelector('#speech-feed[data-view=preview] audio[src]')?.getBoundingClientRect().width > 0"),
        ('screenshot', str(tmp_path / f'audio-preview-{width}.png')),
        ('wait', "fetch('/api/me').then(r=>r.json()).then(m=>m.views.speech === 'preview')"),
        ('eval', 'reload', 'location.reload(); true'), ('wait', READY),
        ('wait', "document.querySelector('#speech-feed[data-view=preview] .sp-item')"),
        ('click', '.sp-item'), ('wait', "document.querySelector('.sp-record audio[src]')"),
        ('click', '.sp-record .sp-repeat'),
        ('wait', "document.querySelectorAll('.sp-item[data-state=done]').length === 2 && !document.querySelector('#sp-viewer')"),
        *go('settings/speech'), ('wait', "document.querySelector('#voice-add')"),
        ('eval', 'tabs', "[...document.querySelectorAll('.settings-pane .section-tabs a')].map(a => a.textContent)"),
        ('click', '.settings-pane .section-tabs a[data-section=video]'),
        ('wait', "document.querySelector('.section-panel[data-section=video]')"),
        ('eval', 'fits', NO_OVERFLOW)], width=width, mobile=width < 760)
    assert not result.get('failed') and not problems(result), result
    values = result['values']
    assert values['tiles'] == 'grid' and values['fits'] and values['noNewChat']
    assert values['download'].startswith('/api/media/') and values['download'].endswith('?download=1')
    assert values['tabs'] == ['Фото', 'Видео', 'Аудио']
    if width > 760:
        _, text, voice, time, download = values['columns']
        assert text > voice + time + download and time < voice, values['columns']


@pytest.mark.parametrize('width', [320, 1280])
def test_generate_and_edit_separate_speech_records(browser, live, width):
    login = f'speech-chat-{width}'
    live.add_user(login)
    choose_other = "document.querySelector('#chip-voice').value = [...document.querySelector('#chip-voice').options].find(o => o.textContent === 'Другой голос').value; true"
    r = browser.drive(live.url + '/', [*signin(login), ('wait', READY), add_gateway(), add_voice(), add_voice(),
        ('eval', 'rename', f"(async () => {{ const m = {API}; const v = (await m.api('GET','/api/voices')).items; return m.api('PATCH', '/api/voices/' + v[1].id, {{name:'Другой голос'}}); }})()"),
        *go('settings'), ('wait', "document.querySelector('.settings-nav')"),
        *go('speech'), ('wait', "document.querySelectorAll('#chip-voice option').length === 2"),
        ('eval', 'choose', "document.querySelector('#chip-voice').value = [...document.querySelector('#chip-voice').options].find(o => o.textContent === 'Мой голос').value; true"),
        ('type', '#speech-text', 'Первая запись.'), ('click', '#speech-go'),
        ('wait', "document.querySelector('.sp-item[data-state=done]') && !document.querySelector('#speech-go').disabled"),
        ('eval', 'first', "window.firstId = document.querySelector('.sp-item').dataset.id"),
        ('eval', 'time', f"(async () => {{ const m = {API}; const c = (await m.api('GET','/api/speeches')).items[0]; const t = await import('/static/js/time.js'); return [document.querySelector('.sp-feed-card .tr-state').textContent, t.timeOnly(c.created)]; }})()"),
        ('eval', 'other', choose_other), ('type', '#speech-text', 'Продолжение.'), ('click', '#speech-go'),
        ('wait', "document.querySelectorAll('.sp-item[data-state=done]').length === 2 && !document.querySelector('#speech-go').disabled"),
        ('eval', 'separate', f"(async () => {{ const m = {API}; const rows=(await m.api('GET','/api/speeches')).items; return [rows[0].chat_id !== rows[1].chat_id, rows.map(r => r.voice_name)]; }})()"),
        ('type', '#speech-text', 'Мой черновик'), ('click', '.sp-feed-card:last-child .sp-item'), ('click', '.sp-record .sp-edit'),
        ('wait', "!document.querySelector('#speech-edit-cancel').hidden"),
        ('eval', 'editing', "[document.querySelector('#speech-text').value, document.querySelector('#chip-voice').selectedOptions[0].textContent]"),
        ('click', '#speech-edit-cancel'), ('eval', 'draft', "document.querySelector('#speech-text').value"),
        ('click', '.sp-feed-card:last-child .sp-item'), ('click', '.sp-record .sp-edit'), ('wait', "!document.querySelector('#speech-edit-cancel').hidden"),
        ('eval', 'replace', "(() => { const t = document.querySelector('#speech-text'); t.value='Исправленная запись.'; t.dispatchEvent(new Event('input', {bubbles:true})); return true; })()"),
        ('eval', 'voice', choose_other), ('click', '#speech-go'),
        ('wait', "document.querySelectorAll('.sp-item[data-state=done]').length === 2 && !document.querySelector('#speech-go').disabled"),
        ('eval', 'edited', f"(async () => {{ const m = {API}; const rows=(await m.api('GET','/api/speeches')).items; return {{texts:rows.map(r=>r.text), voices:rows.map(r=>r.voice_name), id:rows[1].id, draft:document.querySelector('#speech-text').value}}; }})()"),
        ('eval', 'fits', NO_OVERFLOW)], width=width, height=900, mobile=width == 320)
    assert not r.get('failed'), r
    v = r['values']
    assert v['time'][0] == v['time'][1]
    assert v['separate'] == [True, ['Другой голос', 'Мой голос']]
    assert v['editing'] == ['Первая запись.', 'Мой голос'] and v['draft'] == 'Мой черновик'
    assert v['edited']['texts'] == ['Продолжение.', 'Исправленная запись.']
    assert v['edited']['voices'] == ['Другой голос'] * 2
    assert v['edited']['id'] == v['first'] and v['edited']['draft'] == 'Мой черновик'
    assert v['fits'] and not problems(r), problems(r)


LONG_MAX = 200_000          # speeches.LONG_MAX
FILL = "(() => {{ const t = document.querySelector('#speech-text'); t.value = {0!r}; t.dispatchEvent(new Event('input', {{bubbles:true}})); return true; }})()"


@pytest.mark.parametrize('width', [320, 1280])
def test_failed_revoice_long_text_and_record_delete(browser, live, width):
    """Отказ «Озвучить заново» оставляет прежний звук. Удаление записи сохраняет черновик."""
    login = f'speech-tidy-{width}'
    live.add_user(login)
    gw = live.gw
    gw.tts_replies = [(200, WAV_FAKE)] * (len(gw.tts_requests) + 1) + [(500, {'detail': 'сбой'})]
    try:
        r = browser.drive(live.url + '/', [*signin(login), ('wait', READY), add_gateway(), add_voice(),
            *go('settings'), ('wait', "document.querySelector('.settings-nav')"),
            *go('speech'), ('wait', "document.querySelector('#chip-voice option')"),
            ('type', '#speech-text', 'Первая запись.'), ('click', '#speech-go'),
            ('wait', "document.querySelector('.sp-item[data-state=done]') && !document.querySelector('#speech-go').disabled"),
            ('click', '.sp-item'), ('wait', "document.querySelector('.sp-record audio[src]')"),
            ('eval', 'first', "document.querySelector('.sp-record audio').src"),
            ('click', '.sp-record .sp-edit'), ('wait', "!document.querySelector('#speech-edit-cancel').hidden"),
            ('eval', 'replace', FILL.format('Правка записи.')), ('click', '#speech-go'),
            ('wait', "document.querySelector('.sp-item[data-state=error]')"),
            ('click', '.sp-item'), ('wait', "document.querySelector('.sp-record p.error')"),
            ('eval', 'failed', "({text: document.querySelector('.sp-text').textContent, src: document.querySelector('.sp-record audio')?.src,"
                               " state: document.querySelector('.sp-feed-card .tr-state').textContent.includes(' · ')})"),
            ('click', '#sp-viewer .dialog-close'),
            ('eval', 'long', FILL.format('я' * (LONG_MAX + 1))),
            ('eval', 'over', "({length: document.querySelector('#speech-text').value.length, go: document.querySelector('#speech-go').disabled,"
                             " words: !document.querySelector('#speech-over').hidden,"
                             " red: document.querySelector('#speech-count').classList.contains('error')})"),
            ('eval', 'short', FILL.format('Набранное')),
            ('click', '.sp-item'),
            ('wait', "document.querySelector('.sp-record')"),
            ('eval', 'fits', NO_OVERFLOW),
            ('click', '#sp-delete'), ('wait', is_open('#sp-delete-dialog')),
            ('click', '#sp-delete-confirm'),
            ('wait', "!document.querySelector('.sp-item') && !document.querySelector('.sp-record')"),
            ('eval', 'kept', "document.querySelector('#speech-text').value")],
            width=width, height=900, mobile=width == 320)
    finally:
        gw.tts_replies = [(200, WAV_FAKE)]
    assert not r.get('failed'), r
    v = r['values']
    assert v['failed'] == {'text': 'Первая запись.', 'src': v['first'], 'state': True}
    assert v['over'] == {'length': LONG_MAX + 1, 'go': True, 'words': True, 'red': True}
    assert v['kept'] == 'Набранное' and v['fits']
    assert any(s.startswith('DELETE /api/speeches/') for s in r['sent'])
    assert not problems(r), problems(r)
