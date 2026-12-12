import pytest

from test_ui_browser import READY, browser, live, problems, signin

pytestmark = [pytest.mark.integration, pytest.mark.timeout(300)]


@pytest.mark.parametrize("width", [320, 1280])
def test_media_tabs_keep_the_download_queue_and_submit_an_edit(browser, live, width, tmp_path):
    mock = """
      (() => {
        const request = window.fetch.bind(window);
        const prefix = '/api/media-workbench';
        window.mediaRequests = [];
        window.completeEdit = false;
        window.fetch = async (url, options) => {
          if (typeof url !== 'string' || !url.startsWith(prefix)) return request(url, options);
          const path = url.slice(prefix.length);
          const payload = (value, status = 200) => new Response(JSON.stringify(value), {
            status, headers: {'content-type': 'application/json'},
          });
          const body = typeof options.body === 'string' ? JSON.parse(options.body) : null;
          window.mediaRequests.push([path, options.method, body]);
          if (!path) return payload({ ready: true, versions: {'yt-dlp': 'test', ffmpeg: 'test'},
            gpu: [], upload_max: 1024 });
          if (path === '/budget') return payload({found: true, count: 1, size: 1048576, free: 2146435072});
          if (path === '/presets') return payload({items: [{id: 'edit-preset', name: 'Fast preview',
            params: {destination: 'Examples', edit: {threads: 2}}}]});
          if (path === '/jobs' && options.method === 'GET') return payload({
            items: window.mediaRequests.filter(([route, method]) => route === '/jobs' && method === 'POST')
              .map(([, , body]) => ({id: body.kind === 'edit' ? 'edit-test' : 'test', kind: body.kind,
                state: 'done', created: body.kind === 'edit' ? 1796036400 : null,
                destination: body.destination})),
          });
          if (path === '/jobs') return payload({
            id: body.kind === 'edit' ? 'edit-test' : 'test', state: 'uploading',
          }, 201);
          if (path.endsWith('/input')) return new Response(null, { status: 204 });
          const edit = path.startsWith('/jobs/edit-test');
          if (edit && !window.completeEdit)
            return payload({id: 'edit-test', state: 'running', progress: 24, file_progress: 46});
          return payload({id: edit ? 'edit-test' : 'test', state: 'done', progress: 100, files: ['result.mp4'], transcribable: [0],
            log: edit ? '[ffmpeg] 100%' : '[download] 100%',
            command: edit ? 'ffmpeg -i sample.mp4 result.mp4' : 'yt-dlp --no-playlist https://example.com/video'});
        };
        return true;
      })()
    """
    pick_file = """
      (() => {
        const files = new DataTransfer();
        files.items.add(new File(['sample'], 'sample.mp4'));
        const input = document.querySelector('#media-edit input[type=file]');
        input.files = files.files;
        input.dispatchEvent(new Event('change', {bubbles: true}));
        return document.querySelector('#media-edit .media-source-status').textContent;
      })()
    """
    layout = "[...document.querySelectorAll('#view, .media-workbench')].every(e => e.scrollWidth <= e.clientWidth)"
    advanced = '#media-download form details'
    start = '#media-download .media-form-footer .btn-accent'
    edit_start = '#media-edit .media-form-footer .btn-accent'
    encoding = '#media-edit form details:has([name=threads])'
    r = browser.drive(live.url + '/', [*signin(), ('wait', READY), ('eval', 'mock', mock),
        ('eval', 'open', "location.hash = '#/media'; true"), ('wait', "document.querySelector('#media-url')"),
        ('eval', 'tabSize', """[...document.querySelectorAll('.media-tabs [role=tab]')].map(tab => {
          const {x, y, width, height} = tab.getBoundingClientRect();
          const label = tab.querySelector('span');
          return {width, height, single: label.offsetHeight <= parseFloat(getComputedStyle(label).lineHeight) + 1,
            clear: tab.contains(document.elementFromPoint(x + width / 2, y + height / 2))};
        })"""),
        ('eval', 'compact', f"!document.querySelector('{advanced}').open && ({layout})"),
        ('screenshot', str(tmp_path / f'media-empty-{width}.png')),
        ('type', '#media-url', 'https://example.com/video'), ('click', '#media-download form button'),
        ('wait', f"document.querySelector('{start}')?.disabled === false"),
        ('click', f'{advanced} summary'),
        ('eval', 'proxy', """(() => {
          const proxy = document.querySelector('#media-download select[name=proxy]');
          proxy.value = 'http';
          proxy.dispatchEvent(new Event('change', {bubbles: true}));
          return document.querySelector('#media-download input[name=proxy_host]').required;
        })()"""),
        ('click', f'{advanced} summary'), ('click', start),
        ('eval', 'invalid', f"""document.querySelector('{advanced}').open
          && !mediaRequests.some(([path, method]) => path === '/jobs' && method === 'POST')"""),
        ('type', '#media-download input[name=proxy_host]', 'proxy.example'),
        ('eval', 'optionsFit', layout),
        ('click', f'{advanced} summary'), ('click', start),
        ('wait', "document.querySelector('#media-download a[download]')"),
        ('eval', 'download', "mediaRequests.find(([path, method]) => path === '/jobs' && method === 'POST')[2]"),
        ('eval', 'done', """document.querySelector('#media-download .media-status').textContent === 'Готово'
          && document.querySelector('#media-download progress').value === 100
          && document.querySelector('#media-download a[download]').textContent === 'result.mp4'"""),
        ('wait', "document.querySelector('#media-download select[aria-label=Задания]').value === 'test'"),
        ('eval', 'downloadLabel', "document.querySelector('#media-download option[value=test]').textContent"),
        ('eval', 'top', "document.querySelector('.media-workbench').scrollTop = 0; true"),
        ('screenshot', str(tmp_path / f'media-done-{width}.png')),
        ('click', '#media-download .media-activity summary'), ('eval', 'logFits', layout),
        ('click', '#media-tab-edit'), ('wait', "document.querySelector('#media-tab-edit[aria-selected=true]')"),
        ('wait', f"document.querySelector('{edit_start}')?.disabled === false"),
        ('wait', "document.querySelector('#media-edit option[value=edit-preset]')"),
        ('eval', 'preset', """(() => {
          const option = document.querySelector('#media-edit option[value=edit-preset]');
          option.parentElement.value = option.value;
          option.parentElement.dispatchEvent(new Event('change'));
          const form = document.querySelector('#media-edit form');
          return form.elements.namedItem('destination').value === 'Examples'
            && form.elements.namedItem('threads').value === '2';
        })()"""),
        ('wait', "document.querySelector('#media-edit .media-form-footer').textContent.includes('2047 МиБ')"),
        ('eval', 'editColumns', """(() => {
          const form = document.querySelector('#media-edit form').getBoundingClientRect();
          const jobs = document.querySelector('#media-edit .media-activity').getBoundingClientRect();
          return form.x < jobs.x && form.y === jobs.y;
        })()"""),
        ('eval', 'top', "document.querySelector('.media-workbench').scrollTop = 0; true"),
        ('screenshot', str(tmp_path / f'editor-empty-{width}.png')),
        ('click', edit_start),
        ('eval', 'editMissing', """document.querySelector('#media-edit .media-form-error').textContent
          === 'Загрузите исходные файлы'"""),
        ('eval', 'choose', pick_file),
        ('eval', 'editInvalidInput', "document.querySelector('#media-edit input[name=threads]').value = '0'"),
        ('click', edit_start),
        ('eval', 'editInvalid', f"""document.querySelector('{encoding}').open
          && !mediaRequests.some(([path, method, body]) => path === '/jobs' && method === 'POST' && body?.kind === 'edit')"""),
        ('eval', 'editEncodingFits', layout),
        ('eval', 'editValidInput', "document.querySelector('#media-edit input[name=threads]').value = '4'"),
        ('click', f'{encoding} summary'),
        ('click', '#media-edit input[name=copy_codecs]'), ('click', edit_start),
        ('wait', "document.querySelector('#media-edit .media-job-status label progress').value === 46"),
        ('eval', 'editProgress', """(() => {
          const status = document.querySelector('#media-edit .media-job-status');
          return status.querySelector(':scope > progress').value === 24 && !status.querySelector('label').hidden;
        })()"""),
        ('eval', 'finishEdit', 'window.completeEdit = true'),
        ('wait', "document.querySelector('#media-edit a[download]')"),
        ('eval', 'editDone', "document.querySelector('#media-edit .media-job-status label').hidden"),
        ('eval', 'handoff', "document.querySelector('#media-edit .media-results button').textContent === 'В «Звук»'"),
        ('eval', 'top', "document.querySelector('.media-workbench').scrollTop = 0; true"),
        ('screenshot', str(tmp_path / f'editor-done-{width}.png')),
        ('eval', 'sent', "mediaRequests.find(([path, method, body]) => path === '/jobs' && method === 'POST' && body?.kind === 'edit')[2]"),
        ('eval', 'uploaded', "mediaRequests.some(([path, method]) => path === '/jobs/edit-test/input' && method === 'PUT')"),
        ('eval', 'layout', layout),
        ('click', '#media-tab-download'), ('wait', "document.querySelector('#media-tab-download[aria-selected=true]')"),
        ('eval', 'queue', "document.querySelector('#media-download select[multiple]').options[0].value"),
    ], width=width, mobile=width < 760)
    assert not r.get('failed'), r
    assert not problems(r), problems(r)
    assert all(r['values'][key] for key in ('compact', 'proxy', 'invalid', 'optionsFit', 'done', 'logFits')), r['values']
    assert r['values']['download']['download']['urls'] == ['https://example.com/video']
    assert r['values']['download']['download']['proxy_url'] == 'http://proxy.example'
    assert r['values']['downloadLabel'] == r['values']['download']['destination'] + ' · Готово'
    assert r['values']['sent']['edit']['copy_codecs'] is True
    assert r['values']['preset'] and r['values']['handoff']
    assert r['values']['editColumns'] == (width == 1280)
    assert r['values']['choose'] == 'Выбрано файлов: 1'
    assert all(r['values'][key] for key in ('editMissing', 'editInvalid', 'editEncodingFits', 'editProgress', 'editDone')), r['values']
    assert r['values']['layout'] and r['values']['uploaded'], r['values']
    assert r['values']['queue'] == 'https://example.com/video'
    assert all(tab['single'] and tab['clear'] and tab['width'] >= 44 for tab in r['values']['tabSize'])
    if width < 760:
        assert all(tab['height'] >= 44 for tab in r['values']['tabSize'])
