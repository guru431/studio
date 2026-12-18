"""Private HTML previews: session-bound tickets, expiry and the sandbox response contract."""
import base64

import pytest

import bridge
import claude_code
import code_transport
import code_visualizations
from test_media import png
from test_code import ALPHA, detail, setup, url
from conftest import signin


def ready(studio, **kwargs):
    aid, machine, link = setup(studio, **kwargs)
    machine.visualizations = True
    link.hello['visualizations'] = True
    machine.projects['alpha']['files']['view.html'] = b'<button onclick="this.textContent=123">Run</button>'
    return aid, machine, url(aid, 'projects', ALPHA, 'visualization')


def test_html_preview_is_private_bounded_and_sandboxed(studio, caplog):
    aid, machine, endpoint = ready(studio, pin='2468', opened=False)
    assert detail(studio.c.post(endpoint, json={'source': 'view.html'}))['code'] == 'closed'
    studio.c.post(url(aid, 'open'), json={'pin': '2468'})
    response = studio.c.post(endpoint, json={'source': 'view.html'})
    assert response.status_code == 200
    frame = studio.c.get(endpoint + '/' + response.json()['token'])
    assert frame.status_code == 200 and '<button onclick=' in frame.text
    assert frame.headers['cache-control'] == 'no-store'
    assert frame.headers['referrer-policy'] == 'no-referrer'
    csp = frame.headers['content-security-policy']
    assert 'sandbox allow-scripts' in csp and 'allow-same-origin' not in csp
    assert "connect-src data: blob:" in csp and "form-action 'none'" in csp
    assert 'view.html' not in caplog.text
    # Документ без lucide ничего не грузит сам: ни своей копии, ни CDN.
    assert '<script src=' not in frame.text and 'unpkg' not in frame.text


def test_large_html_preview_and_server_byte_limit(studio, monkeypatch):
    aid, machine, endpoint = ready(studio)
    header = '<button>Схема</button>'.encode('utf-8')
    raw = header + b' ' * (10 * 1024 * 1024 - len(header))
    machine.projects['alpha']['files']['view.html'] = raw
    response = studio.c.post(endpoint, json={'source': 'view.html'})
    assert response.status_code == 200
    frame = studio.c.get(endpoint + '/' + response.json()['token'])
    assert frame.status_code == 200 and raw in frame.content
    # Сервер проверяет размер в байтах даже при неверном ответе моста.
    monkeypatch.setattr(machine, '_op_visualization', lambda req, events: {'text': raw.decode('utf-8') + 'я'})
    response = studio.c.post(endpoint, json={'source': 'view.html'})
    assert response.status_code == 413 and detail(response)['code'] == 'too_large'
    assert '10 МиБ' in detail(response)['message']


def test_lucide_comes_from_the_studio_and_only_when_the_fragment_uses_it(studio):
    aid, machine, endpoint = ready(studio)
    machine.projects['alpha']['files']['icons.html'] = b'<i data-lucide="check"></i>'
    token = studio.c.post(endpoint, json={'source': 'icons.html'}).json()['token']
    frame = studio.c.get(endpoint + '/' + token)
    assert f'<script src="{code_visualizations.LUCIDE}"></script>' in frame.text and 'unpkg' not in frame.text
    assert "'self'" in frame.headers['content-security-policy'].split('script-src')[1].split(';')[0]
    assert "https://" not in frame.headers["content-security-policy"]
    token = studio.c.post(endpoint, json={"source": "icons.html", "external_libraries": True}).json()["token"]
    policy = studio.c.get(endpoint + "/" + token).headers["content-security-policy"]
    assert "https://cdn.jsdelivr.net" in policy.split("script-src")[1].split(";")[0]
    assert "https://" not in policy.split("img-src")[1].split(";")[0]
    studio.c.post('/logout')
    script = studio.c.get(code_visualizations.LUCIDE)            # статика открыта и фрейму без cookie
    assert script.status_code == 200 and b'lucide 1.17.0' in script.content[:100]


@pytest.mark.parametrize('source', ['renders/gallery.html', 'c:/Work/projects/alpha/renders/gallery.html'])
def test_relative_raster_references_use_project_files(studio, caplog, source):
    aid, machine, endpoint = ready(studio)
    images = {'renders/обзор 1.png': png(160, 100), 'full.png': png(320, 200)}
    machine.projects['alpha']['files'].update(images)
    machine.projects['alpha']['files'][source] = '''
        <a href="../full.png"><img src="обзор%201.png?rev=1"></a>
        <img src="./обзор%201.png"><img src="broken.png"><img src="missing.png">
        <img src="../../outside.png"><img src="%2e%2e/%2e%2e/outside.png">
        <img src="/absolute.png"><img src="https://example.invalid/remote.png">
        <img src="../other.html"><script>const fake = '<img src="script.png">';</script>
        <textarea><img src="literal.png"></textarea>
    '''.encode()
    machine.projects['alpha']['files']['renders/broken.png'] = b'not a raster image'
    token = studio.c.post(endpoint, json={'source': source}).json()['token']
    frame = studio.c.get(endpoint + '/' + token)
    assert frame.status_code == 200
    for data in images.values():
        assert frame.content.count(b'data:image/png;base64,' + base64.b64encode(data)) == 1
    assert '<textarea><img src="literal.png"></textarea>' in frame.text
    assert [r['path'] for r in machine.requests if r['op'] == 'raw'] == [
        'full.png', 'renders/обзор 1.png', 'renders/broken.png', 'renders/missing.png']
    assert 'gallery.html' not in caplog.text and 'full.png' not in caplog.text
    assert "'self'" not in frame.headers['content-security-policy'].split('img-src ')[1].split(';')[0]


def test_relative_raster_preview_rechecks_pin_after_loading_images(studio, monkeypatch):
    aid, machine, endpoint = ready(studio, pin='2468', opened=False)
    studio.c.post(url(aid, 'open'), json={'pin': '2468'})
    machine.projects['alpha']['files'].update({'view.html': b'<img src="render.png">', 'render.png': png(160, 100)})
    read = machine._op_raw

    def read_and_close(req, events):
        result = read(req, events)
        machine.open_sessions.clear()
        return result

    monkeypatch.setattr(machine, '_op_raw', read_and_close)
    token = studio.c.post(endpoint, json={'source': 'view.html'}).json()['token']
    frame = studio.c.get(endpoint + '/' + token)
    assert frame.status_code == 409 and detail(frame)['code'] == 'closed'
    assert b'data:image' not in frame.content


def test_ticket_expires_is_bound_to_session_and_rechecks_computer(studio):
    aid, machine, endpoint = ready(studio)
    token = studio.c.post(endpoint, json={'source': 'view.html'}).json()['token']
    frame_url = endpoint + '/' + token
    assert studio.c.get(frame_url).status_code == 200
    machine.open_sessions.clear()
    assert detail(studio.c.get(frame_url))['code'] == 'closed'
    studio.c.post(url(aid, 'open'), json={'pin': None})
    studio.clock[0] += code_visualizations.TTL + 1
    assert studio.c.get(frame_url).status_code == 404
    token = studio.c.post(endpoint, json={'source': 'view.html'}).json()['token']
    signin(studio, 'owner')
    assert studio.c.get(endpoint + '/' + token).status_code == 404
    assert not code_visualizations.VIEWS
    assert studio.c.post(url(aid, 'open'), json={'pin': None}).status_code == 204
    token = studio.c.post(endpoint, json={'source': 'view.html'}).json()['token']
    assert code_visualizations.VIEWS
    studio.c.post('/logout')
    assert studio.c.get(endpoint + '/' + token).status_code == 401
    assert not code_visualizations.VIEWS


def test_old_bridge_and_oversized_or_revoked_results_are_rejected(studio, monkeypatch):
    aid, machine, endpoint = ready(studio)
    bridge.LINKS[aid].hello['visualizations'] = False
    assert detail(studio.c.post(endpoint, json={'source': 'view.html'}))['code'] == 'unsupported'
    bridge.LINKS[aid].hello['visualizations'] = True
    with monkeypatch.context() as bounds:
        bounds.setattr(code_visualizations, 'MAX_BYTES', 2)
        assert studio.c.post(endpoint, json={'source': 'view.html'}).status_code == 413
    original = machine._op_visualization

    def revoke(req, events):
        result = original(req, events)
        monkeypatch.setattr(code_transport, '_session_open', lambda *a: False)
        return result

    monkeypatch.setattr(machine, '_op_visualization', revoke)
    assert detail(studio.c.post(endpoint, json={'source': 'view.html'}))['code'] == 'closed'


def test_generated_raster_preview_uses_image_limits_and_validates_bytes(studio):
    aid, machine, endpoint = ready(studio)
    source = 'C:/Users/owner/.codex/generated_images/thread/view.png'
    machine.projects['alpha']['files'][source] = png(160, 100) + b'\0' * (2 * 1024 * 1024 + 1)
    assert detail(studio.c.post(endpoint, json={'source': source}))['code'] == 'unsupported'
    machine.visualization_images = True
    bridge.LINKS[aid].hello['visualization_images'] = True
    response = studio.c.post(endpoint, json={'source': source})
    assert response.status_code == 200
    preview = studio.c.get(endpoint + '/' + response.json()['token'])
    assert preview.status_code == 200 and 'data:image/png;base64,' in preview.text
    assert 'generated_images' not in preview.text and 'sandbox allow-scripts' in preview.headers['content-security-policy']
    machine.projects['alpha']['files'][source] = b'not an image'
    assert studio.c.post(endpoint, json={'source': source}).status_code == 415
    machine.projects['alpha']['files'][source] = b'x' * (claude_code.IMAGE_MAX + 1)
    assert studio.c.post(endpoint, json={'source': source}).status_code == 413
