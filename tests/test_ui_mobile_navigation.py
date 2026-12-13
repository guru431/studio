"""Контраст, увеличенный текст и сохранение оформления в настоящем браузере."""
import pytest

from test_ui_browser import READY, add_translator, browser, go, live, signin

pytestmark = [pytest.mark.integration, pytest.mark.timeout(120)]


def large_font(back='chat'):
    """Размер шрифта 150% — в «Настройки → Оформление» (настройка этого устройства), затем раздел `back`."""
    return [*go('settings/appearance'), ('wait', "document.querySelector('#appearance-font')"),
            ('eval', 'font', "document.querySelector('#appearance-font').value = '150';"
                             "document.querySelector('#appearance-font').dispatchEvent(new Event('input'))"),
            *go(back), ('wait', f"document.querySelector('#rail [data-section={back}][aria-current=page]')")]


NAV_GEOMETRY = """(() => {
  const tabs = [...document.querySelectorAll('#rail .tab, #mobile-more')].filter(e => e.getBoundingClientRect().width);
  const labels = tabs.filter(e => e.querySelector(':scope > span:last-child').getClientRects().length).map(e => {
    const node = e.querySelector(':scope > span:last-child');
    const range = document.createRange(); range.selectNodeContents(node);
    const r = range.getBoundingClientRect(), b = e.getBoundingClientRect();
    return {label: node.textContent, left:r.left, right:r.right, top:r.top, bottom:r.bottom,
      inside:r.left >= b.left - 1 && r.right <= b.right + 1 && r.bottom <= b.bottom + 1,
      hit:b.width >= 44 && b.height >= 44};
  });
  return {labels, overlaps: labels.some((a,i) => labels.some((b,j) => i < j
    && a.left < b.right && a.right > b.left && a.top < b.bottom && a.bottom > b.top))};
})()"""


def test_mobile_labels_do_not_overlap_at_large_font(browser, live):
    r = browser.drive(live.url + '/', [*signin(), ('wait', READY), *large_font(),
        ('idle',), ('eval', 'geometry', NAV_GEOMETRY)], width=320, mobile=True)
    assert not r.get('failed'), r
    geometry = r['values']['geometry']
    assert not geometry['overlaps'], geometry
    assert all(label['inside'] and label['hit'] for label in geometry['labels']), geometry


@pytest.mark.parametrize('width', [320, 393, 440])
def test_section_controls_share_first_row_with_studio_buttons(browser, live, width):
    login = f'section-header-{width}'
    live.add_user(login)
    steps = [*signin(login), ('wait', READY), add_translator()]
    sections = []
    for section, selector in [
        ('chat', '#chats-toggle'), ('photo', '.photo .head-tools button'),
        ('video', '.video .head-tools button'), ('speech', '.speech .head-tools button'),
        ('transcribe', '.head [aria-controls=tr-aside]'), ('ocr', '.head :is([aria-controls=ocr-aside], #pdf-tools-link)'),
        ('ocr?pdf=info', '#pdf-tools-link[href="#/ocr"]'),
        ('media', '.media-tabs .section-tabs a'), ('translate', '#tl-new'),
        ('cleaner', '.head .split-toggle'), ('owui', '#owui-panel-toggle'),
    ]:
        sections.append(section)
        steps += [*go(section), ('wait', f"document.querySelector({selector!r}) && !document.querySelector('#view').inert"),
                  ('eval', section, f"""(() => {{
                    const toolbar = document.querySelector('.refresh-toggle').getBoundingClientRect();
                    return [...document.querySelectorAll({selector!r})].filter(node => node.getClientRects().length).map(node => {{
                      const r = node.getBoundingClientRect();
                      const x = r.x + r.width / 2, y = r.y + r.height / 2;
                      const hit = document.elementFromPoint(x, y);
                      const fits = r.left >= 0 && node.contains(hit) && (node.closest('.media-tabs')
                        ? r.right <= innerWidth && r.top >= toolbar.bottom
                        : r.right <= toolbar.left + 1 && y >= toolbar.top && y <= toolbar.bottom);
                      if (fits) return null;
                      return [node.id || node.getAttribute('aria-label'), x, y, r.right, toolbar.left, hit?.id];
                    }});
                  }})()""")]
    result = browser.drive(live.url + '/', steps, width=width, height=956, mobile=True, touch=True)
    assert not result.get('failed'), result
    for section in sections:
        assert result['values'][section] and not any(result['values'][section]), (section, result['values'][section])


CONTRAST = """(() => {
  const s = getComputedStyle(document.documentElement);
  function rgb(token) {
    const node = document.createElement('span'); node.style.color = s.getPropertyValue(token);
    document.body.append(node);
    const color = getComputedStyle(node).color.match(/[\\d.]+/g).slice(0,3).map(Number); node.remove();
    return color.map(c => c / 255).map(c => c <= .04045 ? c / 12.92 : ((c + .055) / 1.055) ** 2.4)
      .reduce((sum,c,i) => sum + c * [.2126,.7152,.0722][i], 0);
  }
  return [['--accent-text','--accent'], ...['--bg','--side','--rail','--panel','--panel-2','--bubble']
    .flatMap(bg => ['--text','--muted','--accent','--danger','--ok','--git-modified'].map(fg => [fg,bg]))]
    .map(([fg,bg]) => { const a = rgb(fg), b = rgb(bg); return {fg,bg,ratio:(Math.max(a,b)+.05)/(Math.min(a,b)+.05)}; });
})()"""


@pytest.mark.parametrize('theme', ['light', 'dark'])
def test_palette_text_has_minimum_contrast(browser, live, theme):
    r = browser.drive(live.url + '/', [*signin(), ('wait', READY),
        ('eval', 'theme', f"document.documentElement.dataset.theme = '{theme}'"),
        ('eval', 'contrast', CONTRAST)])
    assert not r.get('failed'), r
    assert all(pair['ratio'] >= 4.5 for pair in r['values']['contrast']), r['values']['contrast']


@pytest.mark.parametrize('failure', ['server', 'network'])
def test_failed_theme_save_survives_profile_refresh(browser, live, failure):
    login = f'theme-save-failure-{failure}'
    live.add_user(login, theme='light')
    refusal = ("Promise.resolve(new Response('{}', {status:500, headers:{'Content-Type':'application/json'}}))"
               if failure == 'server' else "Promise.reject(new TypeError('Synthetic network failure'))")
    r = browser.drive(live.url + '/', [*signin(login), ('wait', READY),
        ('eval', 'inject', "window.realFetch = window.fetch; window.fetch = (url, opts) =>"
            " url === '/api/me' && opts?.method === 'PATCH'"
            f" ? {refusal} : window.realFetch(url, opts)"),
        ('click', '#avatar'), ('click', '#menu-theme label:has(> #menu-theme-dark)'), ('idle',),
        ('eval', 'changed', "document.documentElement.dataset.theme"),
        ('eval', 'status', "document.querySelector('#theme-save-status')?.textContent || ''"),
        ('eval', 'refresh', "document.dispatchEvent(new Event('visibilitychange'))"), ('idle',),
        ('eval', 'afterRefresh', "document.documentElement.dataset.theme"),
        ('eval', 'restore', 'window.fetch = window.realFetch'), ('click', '#theme-save-retry'),
        ('wait', "document.querySelector('#theme-save-status').textContent.includes('сохранено')"),
        ('eval', 'saved', "fetch('/api/me').then(r => r.json()).then(m => m.theme)"),
        ('click', '#menu-theme label:has(> #menu-theme-auto)'),
        ('wait', "!document.documentElement.hasAttribute('data-theme')"
                 " && document.querySelector('#theme-save-status').textContent.includes('сохранено')"),
        ('eval', 'savedAuto', "fetch('/api/me').then(r => r.json()).then(m => m.theme)"),
        ('eval', 'reload', 'location.reload()'), ('wait', READY),
        ('eval', 'restoredAuto', "document.querySelector('#menu-theme-auto').checked"
                               " && !document.documentElement.hasAttribute('data-theme')"
                               " && localStorage.getItem('studio-theme') === 'auto'")], width=320, mobile=True)
    assert not r.get('failed'), r
    assert r['values']['changed'] == r['values']['afterRefresh'] == 'dark', r['values']
    assert 'Не удалось' in r['values']['status'], r['values']
    assert r['values']['saved'] == 'dark' and r['values']['savedAuto'] == 'auto'
    assert r['values']['restoredAuto']


@pytest.mark.parametrize('width', [320, 393, 1280])
@pytest.mark.parametrize('theme', ['light', 'dark'])
def test_mobile_navigation_preferences_and_geometry(browser, live, width, theme, tmp_path):
    login = f'nav-{width}-{theme}'
    uid = live.add_user(login, theme=theme)
    steps = [*signin(login), ('wait', READY), *large_font()]
    if width < 760:
        steps += [('click', '#mobile-more'),
            ('eval', 'remaining', "[...document.querySelectorAll('#mobile-section-links a')].map(e => e.dataset.section)"),
            ('click', '#mobile-section-links a[data-section=recognition]'),
            ('wait', "document.querySelector('#mobile-more').getAttribute('aria-current') === 'page'"),
            ('eval', 'activeLabel', "document.querySelector('#mobile-more-label').textContent"),
            ('idle',), ('eval', 'activeGeometry', NAV_GEOMETRY),
            ('click', '#mobile-more'), ('click', '#mobile-nav-edit')]
        for section in ['chat', 'generation', 'code', 'recognition', 'media', 'translate', 'owui']:
            steps.append(('click', f'#mobile-nav-editor input[value={section}]'))
        steps += [('click', '#mobile-nav-save'), ('click', '#mobile-sections-close'), ('idle',),
            ('eval', 'geometry', NAV_GEOMETRY),
            ('eval', 'stored', f"JSON.parse(localStorage.getItem('studio-mobile-nav:{uid}'))"),
            ('screenshot', str(tmp_path / f'navigation-{width}-{theme}.png')),
            ('eval', 'reload', 'location.reload()'), ('wait', READY),
            ('eval', 'kept', "[...document.querySelectorAll('#rail a.tab:not(.mobile-secondary)')].map(e => e.dataset.section)"),
            ('click', '#mobile-more'), ('click', '#mobile-nav-edit'), ('click', '#mobile-nav-reset'),
            ('click', '#mobile-sections-close'),
            ('eval', 'reset', "[...document.querySelectorAll('#rail a.tab:not(.mobile-secondary)')].map(e => e.dataset.section)")]
    else:
        steps += [('eval', 'desktop', "[...document.querySelectorAll('#rail a.tab')].filter(e => e.getBoundingClientRect().width).length"),
            ('eval', 'moreHidden', "document.querySelector('#mobile-more').getBoundingClientRect().width === 0"),
            ('screenshot', str(tmp_path / f'navigation-{width}-{theme}.png'))]
    steps += [('eval', 'services', "['#search-open','#myfiles-open','#jobs','#avatar'].every(s => document.querySelector(s).getBoundingClientRect().width > 0)"),
        ('eval', 'overflow', 'document.documentElement.scrollWidth > innerWidth')]
    r = browser.drive(live.url + '/', steps, width=width, mobile=width < 760)
    assert not r.get('failed'), r
    values = r['values']
    assert values['services'] and not values['overflow'], values
    if width < 760:
        assert values['remaining'] == ['recognition', 'media', 'translate', 'cleaner', 'owui']
        assert values['activeLabel'] == 'Ещё: Распознавание'
        assert not values['activeGeometry']['overlaps'] and all(
            label['inside'] and label['hit'] for label in values['activeGeometry']['labels']), values['activeGeometry']
        assert values['stored'] == values['kept'] == ['recognition', 'media', 'translate', 'owui']
        assert values['reset'] == ['chat', 'generation', 'code']
        geometry = values['geometry']
        assert not geometry['overlaps'] and all(label['inside'] and label['hit'] for label in geometry['labels']), geometry
    else:
        assert values['desktop'] == 8 and values['moreHidden']


@pytest.mark.parametrize('width', [320, 393])
@pytest.mark.parametrize('theme', ['light', 'dark'])
def test_mobile_navigation_switches_between_all_icons_and_more(browser, live, width, theme, tmp_path):
    login = f'all-tabs-{width}-{theme}'
    uid = live.add_user(login, theme=theme)
    visible = "[...document.querySelectorAll('#rail a.tab')].filter(t => t.getBoundingClientRect().width).map(t => t.dataset.section)"
    r = browser.drive(live.url + '/', [*signin(login), ('wait', READY),
        ('click', '#mobile-more'), ('click', '#mobile-nav-edit'),
        *[('click', f'#mobile-nav-editor input[value={section}]')
          for section in ('chat', 'generation', 'recognition', 'media', 'cleaner')],
        ('click', '#mobile-nav-save'), ('click', '#mobile-nav-edit'),
        ('click', '#mobile-nav-mode-all'), ('click', '#mobile-nav-save'), ('idle',),
        ('eval', 'allTabs', visible),
        ('eval', 'mode', f"localStorage.getItem('studio-mobile-nav-mode:{uid}')"),
        ('eval', 'moreHidden', "document.querySelector('#mobile-more').getBoundingClientRect().width === 0"),
        *large_font(), ('idle',), ('eval', 'geometry', NAV_GEOMETRY),
        ('eval', 'names', "[...document.querySelectorAll('#rail a.tab')].map(t => [t.getAttribute('aria-label'),"
                          " t.querySelector(':scope > span:last-child').getClientRects().length > 0])"),
        ('eval', 'buttonRow', """[...document.querySelectorAll('#rail a.tab')].map(t => {
          const b = t.getBoundingClientRect(), label = t.lastElementChild;
          return {top:b.top, width:b.width, height:b.height, iconTop:t.querySelector('svg').getBoundingClientRect().top,
            fits: label.textContent.trim() && label.scrollWidth <= label.clientWidth + 1
              && label.offsetHeight <= Math.ceil(parseFloat(getComputedStyle(label).lineHeight))};
        })"""),
        ('eval', 'overflow', 'document.documentElement.scrollWidth > innerWidth'),
        ('screenshot', str(tmp_path / f'all-tabs-{width}-{theme}.png')),
        ('click', '#rail a[data-section=translate]'),
        ('wait', "document.querySelector('#rail a[data-section=translate]').getAttribute('aria-current') === 'page'"),
        ('eval', 'reload', 'location.reload()'),
        ('wait', f"performance.getEntriesByType('navigation')[0].type === 'reload' && {READY}"),
        ('eval', 'kept', visible),
        *go('settings/appearance'), ('click', '#appearance-mobile-nav-open'),
        # редактор из настроек: «Сохранить» закрывает окно целиком, а не показывает лист «Ещё»
        ('click', '#mobile-nav-mode-compact'), ('click', '#mobile-nav-save'),
        ('wait', "!document.querySelector('#mobile-sections').open"),
        ('eval', 'focusBack', "document.activeElement.id"), *go('translate'),
        ('wait', "document.querySelector('#mobile-more').getAttribute('aria-current') === 'page'"),
        ('eval', 'compact', visible),
        ('eval', 'moreActive', "document.querySelector('#mobile-more-label').textContent"),
        ('eval', 'compactGeometry', NAV_GEOMETRY),
        ('eval', 'savedCompact', f"localStorage.getItem('studio-mobile-nav-mode:{uid}')")], width=width, mobile=True)
    assert not r.get('failed'), (r.get('failed'), list(r.get('values', {})), r.get('log'))
    values = r['values']
    assert values['allTabs'] == values['kept'] == [
        'chat', 'generation', 'recognition', 'media', 'translate', 'cleaner', 'owui', 'code',
    ]
    assert values['mode'] == 'all' and values['moreHidden'] and not values['overflow'], values
    geometry = values['geometry']
    assert not geometry['overlaps'] and all(label['inside'] for label in geometry['labels']), geometry
    assert [name for name, _ in values['names']] == [
        'Проекты', 'Генерация', 'Распознавание', 'Медиа', 'Перевод', 'Очистка', 'Open WebUI', 'Агенты',
    ]
    assert all(shown for _, shown in values['names']), values['names']
    tops = {round(button['top']) for button in values['buttonRow']}
    assert len(tops) == (2 if width < 8 * 44 else 1)
    assert all(button['fits'] for button in values['buttonRow']), values['buttonRow']
    assert all(sum(round(button['top']) == top for button in values['buttonRow']) == 8 // len(tops) for top in tops)
    assert len({round(button['iconTop']) for button in values['buttonRow']}) == len(tops)
    assert all(button['width'] >= 44 and button['height'] >= 44
               for button in values['buttonRow'])
    assert values['compact'] == ['code', 'recognition', 'media', 'cleaner'] and values['savedCompact'] == 'compact'
    assert values['focusBack'] == 'appearance-mobile-nav-open'
    assert values['moreActive'] == 'Ещё: Перевод'
    assert all(label['hit'] for label in values['compactGeometry']['labels'])


def test_address_change_closes_more_sheet_and_jobs_panel(browser, live):
    """Жест «назад» на iPhone меняет адрес под открытым окном: лист «Ещё» и «В работе» закрываются."""
    r = browser.drive(live.url + '/', [*signin(), ('wait', READY),
        ('click', '#mobile-more'), ('wait', "document.querySelector('#mobile-sections').open"),
        ('eval', 'back1', "location.hash = '#/photo'"),
        ('wait', "!document.querySelector('#mobile-sections').open"),
        ('click', '#jobs'), ('wait', "document.querySelector('#jobs-panel').open"),
        ('eval', 'back2', "location.hash = '#/chat'"),
        ('wait', "!document.querySelector('#jobs-panel').open")], width=320, mobile=True)
    assert not r.get('failed'), r


@pytest.mark.parametrize('width', [320, 1280])
def test_theme_menu_targets_remain_usable_at_small_scale(browser, live, width):
    r = browser.drive(live.url + '/', [*signin(), ('wait', READY), *go('settings/appearance'),
        ('wait', "document.querySelector('#appearance-scale')"),
        ('eval', 'scale', "const scale = document.querySelector('#appearance-scale');"
                          "scale.value = '50'; scale.dispatchEvent(new Event('change'))"), ('idle',),
        ('eval', 'device', "[...document.querySelectorAll('#appearance-controls .btn-link, .segment-option, .accent-choice')]"
            ".filter(e => e.getBoundingClientRect().width).map(e => ({label:e.textContent.trim(),"
            "height:e.getBoundingClientRect().height}))"),
        ('click', '#avatar'), ('wait', "!document.querySelector('#menu').hidden"),
        ('eval', 'targets', "[...document.querySelectorAll('#menu .menu-item, #menu .segment-option')]"
            ".filter(e => e.getBoundingClientRect().width).map(e => ({label:e.textContent.trim(),"
            "height:e.getBoundingClientRect().height}))"),
        ('eval', 'inside', "(() => { const b = document.querySelector('#menu').getBoundingClientRect();"
            "return b.left >= 0 && b.top >= 0 && b.right <= innerWidth && b.bottom <= innerHeight; })()")],
        width=width, mobile=width < 760)
    assert not r.get('failed'), r
    assert r['values']['inside'] and all(target['height'] >= 44 for target in r['values']['targets']), r['values']
    assert len(r['values']['targets']) >= 5 and all(target['height'] >= 44 for target in r['values']['device']), r['values']


def test_profile_read_started_during_theme_save_cannot_roll_back_success(browser, live):
    """Старый GET отвечает после успешного PATCH; сохранённый выбор уже не pending."""
    live.add_user('theme-save-refresh-race', theme='light')
    inject = """(async () => {
      const stale = await fetch('/api/me').then(r => r.json());
      window.originalFetch = window.fetch;
      window.fetch = (url, opts) => {
        if (url === '/api/me' && opts?.method === 'PATCH') return new Promise(resolve => {
          window.releaseThemePatch = () => window.originalFetch(url, opts).then(resolve);
        });
        if (url === '/api/me' && opts?.method === 'GET') return new Promise(resolve => {
          window.releaseThemeGet = () => resolve(new Response(JSON.stringify(stale),
            {headers:{'Content-Type':'application/json'}}));
        });
        return window.originalFetch(url, opts);
      };
      return true;
    })()"""
    r = browser.drive(live.url + '/', [*signin('theme-save-refresh-race'), ('wait', READY),
        ('eval', 'inject', inject), ('click', '#avatar'), ('click', '#menu-theme label:has(> #menu-theme-dark)'),
        ('eval', 'refresh', "document.dispatchEvent(new Event('visibilitychange'))"),
        ('wait', '!!window.releaseThemeGet'), ('eval', 'save', 'window.releaseThemePatch()'),
        ('wait', "document.querySelector('#theme-save-status').textContent.includes('сохранено')"),
        ('eval', 'lateRead', 'window.releaseThemeGet()'), ('idle',),
        ('eval', 'theme', 'document.documentElement.dataset.theme'),
        ('eval', 'serverTheme', "window.originalFetch('/api/me').then(r => r.json()).then(m => m.theme)")])
    assert not r.get('failed'), r
    assert r['values']['theme'] == r['values']['serverTheme'] == 'dark', r['values']


def test_preview_restores_device_values_and_toolbar_targets_do_not_overlap(browser, live):
    settings = """(font, scale) => {
        const f = document.querySelector('#appearance-font'), s = document.querySelector('#appearance-scale');
        f.value = font; f.dispatchEvent(new Event('input'));
        s.value = scale; s.dispatchEvent(new Event('change'));
    }"""
    values = """[document.querySelector('#appearance-font').value, document.querySelector('#appearance-scale').value,
                 document.documentElement.dataset.density || 'normal', document.documentElement.dataset.feed || 'normal',
                 localStorage.getItem('studio-feed-width')]"""
    targets = """(() => [...document.querySelectorAll('#refresh-app,#search-open,#myfiles-open,#jobs,#avatar')].map(node => {
        const rect = node.getBoundingClientRect(), x = rect.left + rect.width / 2, y = rect.top + rect.height / 2;
        const points = [-21, 21].map(delta => document.elementFromPoint(x + delta, y)?.closest('button,a')?.id);
        return {id: node.id, center: x, width: rect.width, hit: points, coarse: matchMedia('(pointer:coarse)').matches};
    }))()"""
    r = browser.drive(live.url + '/', [*signin(), ('wait', READY), *go('settings/appearance'),
        ('wait', "document.querySelector('#appearance-font')"), ('eval', 'initial', f"({settings})(110,85)"),
        ('click', '#appearance-try'),
        ('eval', 'trial', f"({settings})(145,75)"), ('click', 'label:has(#appearance-density-compact)'),
        ('click', 'label:has(#appearance-feed-full)'),
        ('eval', 'targets', targets),
        ('click', '#appearance-revert'), ('eval', 'values', values)],
        width=320, mobile=True)
    assert not r.get('failed'), r
    assert r['values']['values'] == ['110', '85', 'normal', 'normal', None]
    assert all(t['hit'] == [t['id']] * 2 for t in r['values']['targets']), r['values']['targets']


def test_settings_search_opens_the_action_in_the_correct_group(browser, live):
    login = "settings-action-search"
    live.add_user(login)
    search = '.settings-nav input[type=search]'
    links = ".settings-results a"
    r = browser.drive(live.url + '/', [*signin(login), ('wait', READY), *go('settings'),
        ('wait', f"document.querySelector('{search}')"),
        ('type', search, 'расшифровать'), ('eval', 'asr', f"document.querySelector('{links}').hash"),
        ('eval', 'voice', f"const q=document.querySelector('{search}'); q.value='speak'; q.dispatchEvent(new Event('input'));"
                          f"document.querySelector('{links}').hash"),
        ('eval', 'colour', "q.value='цвет'; q.dispatchEvent(new Event('input'))"),
        ('click', links), ('wait', "document.activeElement?.name==='appearance-accent'"),
        ('eval', 'url', 'location.hash')], width=320, mobile=True)
    assert not r.get('failed'), r
    assert (r['values']['asr'], r['values']['voice'], r['values']['url']) == (
        '#/settings/transcribe', '#/settings/speech', '#/settings/appearance')
