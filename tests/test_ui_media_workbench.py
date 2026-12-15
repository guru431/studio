import shutil
import subprocess
from types import SimpleNamespace

import pytest

import media_library
import media_spool
import media_workbench
from fakes import PNG_REAL

from test_ui_browser import READY, browser, live, problems, signin, wav_of

pytestmark = [pytest.mark.integration, pytest.mark.timeout(300)]


@pytest.mark.parametrize("width", [320, 1280])
def test_media_library_opens_downloaded_video_and_processed_audio(browser, live, width, tmp_path, monkeypatch):
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("ffmpeg is required to generate a playable video")
    login = f"library-preview-{width}"
    uid = live.add_user(login)
    root = tmp_path / "jobs"
    monkeypatch.setenv("STUDIO_MEDIA_WORKBENCH", str(root))
    downloaded = root / ("1" * 32)
    edited = root / ("2" * 32)
    for path in (downloaded, edited):
        (path / "output").mkdir(parents=True)
    clip = downloaded / "output" / "Клип.mp4"
    subprocess.run([ffmpeg, "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=160x90:d=3",
                    "-c:v", "libx264", "-threads", "1", "-pix_fmt", "yuv420p", str(clip)], check=True, timeout=15)
    (downloaded / "output" / "Кадр.png").write_bytes(PNG_REAL)
    (edited / "output" / "Звук.wav").write_bytes(wav_of(3))
    (edited / "output" / "Повреждён.mp4").write_bytes(b"not a video")
    media_library.publish(downloaded, {"owner": uid, "kind": "download", "created": 10}, [clip.name, "Кадр.png"])
    media_library.publish(edited, {"owner": uid, "kind": "edit", "created": 20}, ["Звук.wav", "Повреждён.mp4"])

    dialog = "#myfiles-preview"
    result = browser.drive(live.url + "/", [*signin(login), ("wait", READY),
        ("eval", "open", "location.hash = '#/media'; true"),
        ("wait", "document.querySelectorAll('.media-entry a').length === 4"),
        ("click", '.media-entry a[title="Открыть Клип.mp4"]'),
        ("wait", f"document.querySelector('{dialog} video')?.videoWidth === 160"),
        ("eval", "video", f"window.player = document.querySelector('{dialog} video'); player.controls && player.playsInline"),
        ("eval", "seek", "player.currentTime = 2; player.muted = true; player.play()"),
        ("wait", "window.player.currentTime > 2"),
        ("eval", "fits", f"(() => {{const d = document.querySelector('{dialog}'); return d.scrollWidth <= d.clientWidth;}})()"),
        ("press", "Escape"),
        ("wait", f"!document.querySelector('{dialog}') && !player.hasAttribute('src') && player.paused"),
        ("click", '.media-entry a[title="Открыть Звук.wav"]'),
        ("wait", f"document.querySelector('{dialog} audio')?.duration === 3"),
        ("eval", "audio", f"window.player = document.querySelector('{dialog} audio'); player.controls"),
        ("eval", "play", "player.muted = true; player.play()"),
        ("wait", "window.player.currentTime > 0"),
        ("click", f"{dialog} .dialog-close"),
        ("wait", f"!document.querySelector('{dialog}') && !player.hasAttribute('src') && player.paused"),
        ("click", '.media-entry a[title="Открыть Кадр.png"]'),
        ("wait", f"document.querySelector('{dialog} img')?.naturalWidth === 64"),
        ("click", f"{dialog} .dialog-close"),
        ("click", '.media-entry a[title="Открыть Повреждён.mp4"]'),
        ("wait", f"document.querySelector('{dialog} [role=status]')?.textContent.includes('Не удалось открыть файл')"),
        ("eval", "download", f"document.querySelector('{dialog} a[download]').getAttribute('href')"),
        ("click", f"{dialog} .dialog-close"),
        ("eval", "frame", """(() => {
          const key = document.querySelector('.media-entry a[title="Открыть Клип.mp4"]').closest('tr').querySelector('input').value;
          const create = URL.createObjectURL.bind(URL), downloads = new Map();
          URL.createObjectURL = blob => { const url = create(blob); downloads.set(url, blob); return url; };
          HTMLAnchorElement.prototype.click = function() { window.framePng = downloads.get(this.href); };
          location.hash = '#/media/edit?action=frame&source=' + key;
        })()"""),
        ("wait", "document.querySelector('.media-frame video')?.videoWidth === 160"),
        ("eval", "seekFrame", "document.querySelector('.media-frame video').currentTime = 1.25"),
        ("wait", "document.querySelector('.media-frame video').readyState >= 2 && !document.querySelector('.media-frame video').seeking"),
        ("click", "#media-edit .media-form-footer .btn-accent"), ("wait", "window.framePng"),
        ("eval", "captured", """(async () => {
          const png = window.framePng;
          const bitmap = await createImageBitmap(png);
          return [png.type, bitmap.width, bitmap.height];
        })()""")],
        width=width, mobile=width == 320, touch=width == 320, timeout=8000)
    assert not result.get("failed"), result
    assert not problems(result), problems(result)
    assert all(result["values"][key] for key in ("video", "audio", "fits"))
    assert result["values"]["captured"] == ["image/png", 160, 90]
    [_, bad_id] = media_spool.read(edited / "assets.json")
    assert result["values"]["download"] == f"/api/media-workbench/library/{bad_id}"


@pytest.mark.parametrize("width", [320, 1280])
def test_media_editor_picker_adds_a_folder_and_file_to_device_inputs(browser, live, width, tmp_path, monkeypatch):
    login = f"library-picker-{width}"
    uid = live.add_user(login)
    root = tmp_path / "jobs"
    monkeypatch.setenv("STUDIO_MEDIA_WORKBENCH", str(root))
    monkeypatch.setattr(media_workbench, "time", SimpleNamespace(time=lambda: 1235))
    original = root / ("1" * 32)
    names = ["Подборка/Сезон/Первый.mp4", "Подборка/Второй.mp4", "Вступление.mp4"]
    for name in names:
        target = original / "output" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"library clip")
    media_library.publish(original, {"owner": uid, "kind": "download", "created": 1234}, names)
    media_spool.write(root / "worker.json", {"seen": 1235, "ready": True, "versions": {}, "gpu": []})

    dialog = "#media-source-picker"
    open_picker = "#media-edit .media-file-picker-library"
    result = browser.drive(live.url + "/", [*signin(login), ("wait", READY),
        ("eval", "open", "location.hash = '#/media/edit'; true"),
        ("wait", "document.querySelector('#media-edit:not([hidden]) .media-file-picker-library')"),
        ("eval", "device", """(() => {
          const input = document.querySelector('#media-edit input[type=file]');
          const transfer = new DataTransfer();
          transfer.items.add(new File(['device clip'], 'device.mp4', {type:'video/mp4'}));
          input.files = transfer.files;
          input.dispatchEvent(new Event('change', {bubbles:true}));
        })()"""),
        ("click", open_picker),
        ("wait", f"document.querySelectorAll('{dialog} .media-entry').length === 2"),
        ("eval", "fits", f"(() => {{const d = document.querySelector('{dialog}'); return d.scrollWidth <= d.clientWidth;}})()"),
        ("click", f'{dialog} input[aria-label="Подборка"]'),
        ("click", f'{dialog} input[aria-label="Вступление.mp4"]'),
        ("click", f"{dialog} > .actions .btn-accent"),
        ("wait", "document.querySelector('#media-edit .media-source-status').textContent.includes('4')"),
        ("click", open_picker),
        ("click", f'{dialog} input[aria-label="Вступление.mp4"]'),
        ("click", f"{dialog} > .actions .btn-accent"),
        ("wait", f"!document.querySelector('{dialog}')"),
        ("eval", "stillFour", "document.querySelector('#media-edit .media-source-status').textContent.includes('4')"),
        ("click", "#media-edit .media-form-footer button"),
        ("wait", "document.querySelector('#media-edit .media-status').dataset.state === 'queued'")],
        width=width, mobile=width == 320, touch=width == 320, timeout=8000)
    assert not result.get("failed"), result
    assert not problems(result), problems(result)
    assert result["values"]["fits"] and result["values"]["stillFour"]
    [queued] = [path for path in media_spool.jobs(root) if media_spool.status(path).get("state") == "queued"]
    assert set(media_spool.read(queued / "job.json")["sources"]) == set(media_spool.read(original / "assets.json"))
    assert (queued / "inputs" / "device.mp4").read_bytes() == b"device clip"


@pytest.mark.parametrize("width", [320, 1280])
def test_media_editor_keeps_inputs_and_order_across_sections(browser, live, tmp_path, monkeypatch, width):
    login = f"media-draft-{width}"
    uid = live.add_user(login)
    root = tmp_path / "jobs"
    monkeypatch.setenv("STUDIO_MEDIA_WORKBENCH", str(root))
    monkeypatch.setattr(media_workbench, "time", SimpleNamespace(time=lambda: 1235))
    original = root / ("2" * 32)
    (original / "output").mkdir(parents=True)
    (original / "output" / "dub.wav").write_bytes(b"sound")
    media_library.publish(original, {"owner": uid, "kind": "edit", "created": 1234}, ["dub.wav"])
    media_spool.write(root / "worker.json", {"seen": 1235, "ready": True, "versions": {}, "gpu": []})
    choose = """(() => { const f = document.querySelector('#media-edit input[type=file]');
      const dt = new DataTransfer(); dt.items.add(new File(['clip'], 'clip.mp4'));
      f.files = dt.files; f.dispatchEvent(new Event('change', {bubbles:true})); })()"""
    result = browser.drive(live.url + "/", [*signin(login), ("wait", READY),
        ("eval", "edit", "location.hash = '#/media/edit?action=track'"),
        ("wait", "document.querySelector('#media-edit .media-file-picker-library')"),
        ("eval", "pick", choose), ("click", "#media-edit .media-file-picker-library"),
        ("click", '#media-source-picker input[aria-label="dub.wav"]'), ("click", "#media-source-picker > .actions .btn-accent"),
        ("wait", "document.querySelector('#media-edit .media-source-status').textContent.includes('dub.wav')"),
        ("eval", "leave", "location.hash = '#/settings'"), ("wait", "document.querySelector('.settings-nav')"),
        ("eval", "guard", "!document.dispatchEvent(new CustomEvent('studio-before-auto-refresh', {cancelable:true}))"),
        ("eval", "back", "location.hash = '#/media/edit'"),
        ("wait", "document.querySelector('#media-edit .media-form-footer button:not(:disabled)')"),
        ("eval", "order", "document.querySelector('#media-edit .media-source-status').textContent"),
        ("click", "#media-edit .media-form-footer .btn-accent"),
        ("wait", "document.querySelector('#media-edit .media-status').dataset.state === 'queued'")],
        width=width, mobile=width == 320, timeout=12000)
    assert not result.get("failed"), result
    assert result["values"]["guard"]
    order = result["values"]["order"]
    assert order.index("clip.mp4") < order.index("dub.wav")
    [job] = [path for path in media_spool.jobs(root) if media_spool.status(path).get("state") == "queued"]
    config = media_spool.read(job / "job.json")
    assert config["library_audio"] and config["edit"]["operation"] == "replace"
    import media_worker
    media_worker.prepare_sources(job, config)
    assert sorted(p.name for p in (job / "inputs").iterdir()) == ["0-clip.mp4", "1-dub.wav"]


@pytest.mark.parametrize("width", [320, 1280])
def test_queue_split_progress_and_editor_use_same_media_library(browser, live, width, tmp_path, monkeypatch):
    login = f"library-{width}"
    uid = live.add_user(login)
    root = tmp_path / "jobs"
    monkeypatch.setenv("STUDIO_MEDIA_WORKBENCH", str(root))
    monkeypatch.setattr(media_workbench, "time", SimpleNamespace(time=lambda: 1235))
    running = root / ("1" * 32)
    running.mkdir(parents=True)
    job = {"owner": uid, "destination": "Видео", "kind": "download", "created": 1234}
    media_spool.write(running / "job.json", job)
    media_spool.write(running / "status.json", {"state": "running", "progress": 43.5,
                      "transfers": [{"name": "Урок 1", "file": 100},
                                    {"name": "Урок 2", "audio": 30.5, "video": 100, "merge": 0}]})
    old = root / ("2" * 32)
    names = ["Канал/Плейлист/Длинное название первого ролика.mp4", "Канал/Плейлист/Звук.mp3"]
    for name in names:
        target = old / "output" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"old")
    media_library.publish(old, job, names)
    media_spool.write(root / "worker.json", {"seen": 1235, "ready": True, "versions": {}, "gpu": []})
    node = "document.querySelector"
    result = browser.drive(live.url + "/", [*signin(login), ("wait", READY),
        ("eval", "open", "location.hash = '#/media'; true"),
        ("wait", "document.querySelectorAll('.media-transfer progress').length === 4"),
        ("eval", "values", "[...document.querySelectorAll('.media-stages strong')].map(e => e.textContent)"),
        ("eval", "fits", "[...document.querySelectorAll('#view, .media-workbench, .media-transfers')]"
         ".every(e=>e.scrollWidth<=e.clientWidth)"),
        ("screenshot", str(tmp_path / "running.png")),
        ("type", "#media-url", "https://example.com/next"), ("click", ".media-url-row button"),
        ("wait", "document.querySelectorAll('.media-queue-item').length === 2"),
        ("click", ".media-queue-item"),
        ("wait", f"{node}('.media-transfer')"),
        ("click", ".media-job-status button"),
        ("wait", f"{node}('.media-status').dataset.state === 'stopping'"),
        ("click", ".media-folder"), ("wait", f"{node}('.media-folder')?.textContent === 'Канал'"),
        ("click", ".media-folder"), ("wait", f"{node}('.media-folder')?.textContent === 'Плейлист'"),
        ("click", ".media-folder"), ("wait", f"{node}('.media-entry a')"),
        ("click", ".media-library > label input"),
        ("eval", "zip", f"{node}('.media-selected a').href"),
        ("eval", "bottom", f"{node}('.media-workbench').scrollTop = 5000; true"),
        ("eval", "topBar", """document.querySelector('#media-tab-edit').getBoundingClientRect().top >=
          document.querySelector('#avatar').getBoundingClientRect().bottom"""),
        ("screenshot", str(tmp_path / "files.png")),
        ("click", ".media-selected button"),
        ("wait", f"{node}('#media-edit:not([hidden]) .media-source-status').textContent.includes('2')"),
        ("click", "#media-edit .media-form-footer button"),
        ("wait", f"{node}('#media-edit .media-status').dataset.state === 'queued'"),
        ("eval", "myfiles", "location.hash = '#/myfiles'; true"),
        ("wait", f"{node}('#myfiles-tabs [data-sid=media]')"),
        ("click", "#myfiles-tabs [data-sid=media]"),
        ("wait", f"{node}('.myfiles-pane .media-folder')?.textContent === 'Видео'"),
        ("eval", "new", "[...document.querySelectorAll('.media-library button')]"
         ".find(b=>b.textContent === 'Новая папка').click();true"),
        ("type", "#media-mkdir input", "Монтаж"), ("click", "#media-mkdir .btn-accent"),
        ("wait", "document.querySelectorAll('.media-folder').length === 2"),
        ("click", ".media-entry input"),
        ("eval", "move", "[...document.querySelectorAll('.media-selected button')]"
         ".find(b=>b.textContent === 'Переместить').click();true"),
        ("eval", "folder", """(() => {const select = document.querySelector('#media-move select');
          select.value = [...select.options].find(o => o.textContent === 'Монтаж').value; return select.value;})()"""),
        ("click", "#media-move .btn-accent"),
        ("wait", "document.querySelectorAll('.media-folder').length === 1"),
        ("click", ".media-folder"), ("wait", f"{node}('.media-folder')?.textContent === 'Видео'"),
        ("click", ".media-entry input"), ("click", ".media-selected .btn-danger"),
        ("click", "#media-delete .btn-danger"),
        ("wait", "!document.querySelector('.media-entry')")],
        width=width, mobile=width == 320, timeout=8000)
    assert not result.get("failed"), result
    assert not problems(result), problems(result)
    assert result["values"]["values"] == ["100%", "30.5%", "100%", "0%"] and result["values"]["fits"]
    assert result["values"]["zip"].count("item=") == 2
    if width == 320:
        assert result["values"]["topBar"]
    assert (running / "cancel").exists()
    assert media_library.usage(media_library.read(root, uid))["count"] == 0
    queued = [media_spool.read(p / "job.json") for p in media_spool.jobs(root)
              if media_spool.status(p).get("state") == "queued"]
    assert {row["kind"] for row in queued} == {"download", "edit"}
    assert len(next(row for row in queued if row["kind"] == "edit")["sources"]) == 2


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
            proxy: true, proxy_address: 'https://proxy.example.net:443', personal_proxy: null,
            gpu: [], upload_max: 1024 });
          if (path === '/library') return payload({items: [], folders: [], path: '', count: 1, size: 1048576,
            limit: 50 * 2**30, disk_free: 100 * 2**30, disk_floor: 2 * 2**30});
          if (path === '/presets') return payload({items: [{id: 'edit-preset', name: 'Fast preview',
            params: {destination: 'Examples', edit: {threads: 2}}}]});
          if (path === '/jobs' && options.method === 'GET') return payload({
            items: window.mediaRequests.filter(([route, method]) => route === '/jobs' && method === 'POST')
              .map(([, , body]) => ({id: body.kind === 'edit' ? 'edit-test' : 'test', kind: body.kind,
                state: 'done', created: body.kind === 'edit' ? 1796036400 : null,
                destination: body.destination})).concat(window.resumed ? [{id: 'resumed', kind: 'download', state: 'queued'}] : []),
          });
          if (path === '/jobs') return payload({
            id: body.kind === 'edit' ? 'edit-test' : 'test', state: 'uploading',
          }, 201);
          if (path.endsWith('/input')) return new Response(null, { status: 204 });
          if (path === '/jobs/test/resume') window.resumed = true;
          if (window.resumed && ['/jobs/test/resume', '/jobs/resumed'].includes(path))
            return payload({id: 'resumed', state: 'queued'});
          const edit = path.startsWith('/jobs/edit-test');
          if (edit && !window.completeEdit)
            return payload({id: 'edit-test', state: 'running', progress: 24, file_progress: 46});
          if (!edit && window.youtubeLogin)
            return payload({id: 'test', state: 'failed', reason: 'youtube_login', files: [], resume: {cookies: false}});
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
        return document.querySelector('#media-edit .media-source-status summary').textContent;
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
        ('eval', 'noVot', """(() => {
          const form = document.querySelector('#media-download form');
          const quality = form.elements.namedItem('quality');
          quality.dispatchEvent(new Event('change', {bubbles:true}));
          return form.elements.namedItem('translate').disabled && form.elements.namedItem('voice').disabled;
        })()"""),
        ('click', f'{advanced} summary'),
        ('eval', 'serverProxy', """(() => {
          const form = document.querySelector('#media-download form');
          return form.querySelector('select[name=proxy]').value === 'default'
            && form.querySelector('.media-proxy-address').textContent.includes('https://proxy.example.net:443')
            && [...form.querySelectorAll('input[name=proxy_user], input[name=proxy_password]')]
              .every(input => input.disabled && input.value === '');
        })()"""),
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
        ('wait', "document.querySelector('.media-library').textContent.includes('50 ГиБ')"),
        ('eval', 'diskSpace', "document.querySelector('.media-library .media-space').textContent"),
        ('eval', 'editColumns', """(() => {
          const form = document.querySelector('#media-edit form').getBoundingClientRect();
          const jobs = document.querySelector('#media-edit .media-activity').getBoundingClientRect();
          return form.x < jobs.x && form.y === jobs.y;
        })()"""),
        ('eval', 'bitrate', """(() => {
          const form = document.querySelector('#media-edit form');
          const bitrate = form.elements.namedItem('video_bitrate');
          const quality = form.elements.namedItem('quality');
          bitrate.closest('.media-flag').firstElementChild.click();
          const changed = !bitrate.disabled && quality.disabled;
          quality.closest('.media-flag').firstElementChild.click();
          return changed && bitrate.disabled && !quality.disabled;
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
        ('eval', 'queue', "document.querySelector('#media-download select[multiple]').options.length"),
        ('eval', 'blocked', """(() => {
          window.youtubeLogin = true;
          document.querySelector('#media-download select[aria-label=Задания]').dispatchEvent(new Event('change'));
          return true;
        })()"""),
        ('wait', "document.querySelector('#media-download .media-status').dataset.state === 'failed'"),
        ('eval', 'youtubeLogin', "document.querySelector('#media-download .media-status').textContent"),
        ('click', '#media-download .media-job-status button:not([hidden])'),
        ('wait', "document.querySelector('#media-resume-download[open]')"),
        ('eval', 'resumeDialogFits', "document.querySelector('#media-resume-download').getBoundingClientRect().right <= innerWidth"),
        ('click', '#media-resume-download input[type=checkbox]'),
        ('click', '#media-resume-download .btn-accent'),
        ('wait', "document.querySelector('#media-download .media-status').dataset.state === 'queued'"),
        ('wait', "document.querySelector('#media-download select[aria-label=Задания]').value === 'resumed'"),
        ('eval', 'resume', "mediaRequests.find(([path, method]) => path === '/jobs/test/resume' && method === 'POST')[2]"),
    ], width=width, mobile=width < 760)
    assert not r.get('failed'), r
    assert not problems(r), problems(r)
    assert all(r['values'][key] for key in ('compact', 'serverProxy', 'proxy', 'invalid', 'optionsFit', 'done', 'logFits')), r['values']
    assert r['values']['download']['download']['urls'] == ['https://example.com/video']
    assert r['values']['download']['download']['proxy_url'] == 'http://proxy.example'
    assert r['values']['downloadLabel'] == r['values']['download']['destination'] + ' · Готово'
    assert r['values']['diskSpace'] == 'На диске сервера свободно 100 ГиБ'
    assert r['values']['youtubeLogin'].startswith('YouTube требует вход.')
    assert r['values']['resume'] == {'direct': True, 'cookies': False} and r['values']['resumeDialogFits']
    assert r['values']['sent']['edit']['copy_codecs'] is True
    assert r['values']['noVot'] and r['values']['bitrate']
    assert r['values']['preset'] and r['values']['handoff']
    assert r['values']['editColumns'] == (width == 1280)
    assert r['values']['choose'] == 'Выбрано файлов: 1'
    assert all(r['values'][key] for key in ('editMissing', 'editInvalid', 'editEncodingFits', 'editProgress', 'editDone')), r['values']
    assert r['values']['layout'] and r['values']['uploaded'], r['values']
    assert r['values']['queue'] == 0  # Submitted URLs cannot be sent again by the next submit.
    assert all(tab['single'] and tab['clear'] and tab['width'] >= 44 for tab in r['values']['tabSize'])
    if width < 760:
        assert all(tab['height'] >= 44 for tab in r['values']['tabSize'])
