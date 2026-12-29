"""История и форма загрузки раздела «Звук»."""
import json

import httpx
import pytest

from conftest import T0
from test_ui_browser import (READY, NO_OVERFLOW, add_gateway, go, problems, set_value, signin, browser,  # noqa: F401
                             live, live_sql, transcribed)

pytestmark = [pytest.mark.integration, pytest.mark.timeout(300)]


def test_sound_renders_old_and_new_transcripts_in_the_same_history(browser, live):
    login = 'sound-single-history'
    uid = live.add_user(login)
    old, new = f'{uid:08x}{"a" * 24}', f'{uid:08x}{"b" * 24}'
    result = json.dumps({"segments": [{"start": 2, "end": 5, "speaker": "Собеседник 1", "text": "Старые реплики."}]})
    live_sql(live, "INSERT INTO transcripts(id,user_id,model,name,source_media_id,state,detail,created,legacy_result)"
             " VALUES (?,?,'whisperx','Старая запись','','done','',?,?), (?,?,'whisperx','Новая запись','','error','',?,NULL)",
             (old, uid, T0 - 1, result, new, uid, T0))
    live_sql(live, "INSERT INTO mcp_section_jobs(id,user_id,section,server_id,server,tool,model,prompt,created,stamp,status,result)"
             " VALUES (?,?,'transcribe',1,'ASR','audio_transcribe','','',?,'','completed',?)",
             (old, uid, T0 - 1, json.dumps({"text": "Старые реплики."})))
    run = browser.drive(live.url + "/", [*signin(login), ("wait", READY),
        ("eval", "spy", """(() => {
          window.legacyRequests = 0; const fetch = window.fetch;
          window.fetch = (url, opts) => {
            if (String(url).includes('/api/mcp-tools/transcribe/history')) window.legacyRequests++;
            return fetch(url, opts);
          }; return true;
        })()"""),
        *go("transcribe"), ("wait", "document.querySelectorAll('#tr-aside .tr-item').length === 2"),
        ("click", ".recognition-head .split-toggle"),
        ("eval", "entries", "[...document.querySelectorAll('#tr-aside .tr-name')].map(x=>x.textContent)"),
        ("click", f'.tr-item[data-id="{old}"]'),
        ("wait", "document.querySelector('.tr-view .tr-turn .tr-text')?.textContent === 'Старые реплики.'"),
        ("eval", "single", "window.legacyRequests === 0 && !document.querySelector('.mcp-history:not([hidden]), .tr-audio, .tr-seek')"),
        ("eval", "fit", NO_OVERFLOW)], width=320, mobile=True)
    assert not run.get("failed") and not problems(run), run
    assert run["values"]["entries"] == ["Новая запись", "Старая запись"]
    assert run["values"]["single"] and run["values"]["fit"]


@pytest.mark.parametrize("width", [320, 1280])
def test_review_by_speaker_phrase_and_edits_keeps_the_original_audio_index(browser, live, width):
    login = f"tr-find-{width}"
    live.add_user(login)
    shown = "[...document.querySelectorAll('.tr-turn:not([hidden])')].map(row=>row.dataset.index)"
    run = browser.drive(live.url + "/", [*transcribed(login),
        set_value("#tr-find", "день."), ("eval", "matched", shown),
        ("eval", "hit", "document.querySelector('.tr-turn mark')?.textContent"),
        ("click", ".tr-moves .btn"),
        ("eval", "turn", "document.querySelector('.tr-found').dataset.index"),
        set_value("#tr-find-who", "Собеседник 1"), ("eval", "none", shown),
        ("click", ".tr-moves .btn-link"), ("eval", "all", shown),
        ("click", "#tr-names"), ("click", ".tr-example summary"),
        ("eval", "samples", "document.querySelector('.tr-example p').textContent"),
        ("click", ".tr-example p button"), ("wait", "!document.querySelector('audio.tr-audio').paused"),
        ("click", "#tr-names-dialog .dialog-close"), ("click", "#tr-edit"),
        ("wait", "document.querySelector('audio.tr-audio').paused"),
        set_value(".tr-turn[data-index='1'] .tr-edit-text", "Ёж [тест]."), ("click", "#tr-save"),
        ("wait", "document.querySelector('#tr-find-edited')"), ("click", "#tr-find-edited"),
        ("eval", "edits", shown), set_value("#tr-find", "еж ["), ("click", ".tr-turn:not([hidden]) .tr-seek"),
        ("wait", "document.querySelector('.tr-turn[aria-current=true]')?.dataset.index === '1'"),
        ("eval", "fits", NO_OVERFLOW)], width=width, mobile=width == 320)
    assert not run.get("failed") and not problems(run), run
    v = run["values"]
    assert v["matched"] == v["edits"] == ["1"] and v["hit"] == "день." and v["turn"] == "1"
    assert v["none"] == [] and v["all"] == ["0", "1"]
    assert "Здравствуйте." in v["samples"] and v["fits"]


#: загрузка не уходит в сеть: заголовки XHR записи — в window.sent
SPY = """(() => { const open = XMLHttpRequest.prototype.open, send = XMLHttpRequest.prototype.send,
  header = XMLHttpRequest.prototype.setRequestHeader; window.sent = {};
  XMLHttpRequest.prototype.open = function (method, url, ...rest) { this.target = url; return open.call(this, method, url, ...rest); };
  XMLHttpRequest.prototype.setRequestHeader = function (k, v) {
    if (this.target === '/api/transcripts') window.sent[k.toLowerCase()] = v; return header.call(this, k, v); };
  XMLHttpRequest.prototype.send = function (body) {
    if (this.target !== '/api/transcripts') return send.call(this, body);
    window.sent.body = body.name;
  };
  const fetch = window.fetch;
  window.fetch = async (url, init) => {
    if (new URL(url, location.href).pathname === '/api/transcripts/limits')
      await new Promise(resolve => { window.releaseLimits = resolve; });
    return fetch(url, init);
  };
  return true; })()"""

#: WAV 8 кГц 8 бит моно на 150 с (≈1,2 МБ) строится в странице — в поле файла «Расшифровки»
LONG_WAV = """(() => { const rate = 8000, n = rate * 150, buf = new ArrayBuffer(44 + n), v = new DataView(buf);
  const put = (o, s) => [...s].forEach((c, i) => v.setUint8(o + i, c.charCodeAt(0)));
  put(0, 'RIFF'); v.setUint32(4, 36 + n, true); put(8, 'WAVEfmt '); v.setUint32(16, 16, true); v.setUint16(20, 1, true);
  v.setUint16(22, 1, true); v.setUint32(24, rate, true); v.setUint32(28, rate, true); v.setUint16(32, 1, true);
  v.setUint16(34, 8, true); put(36, 'data'); v.setUint32(40, n, true); new Uint8Array(buf, 44).fill(128);
  const dt = new DataTransfer(); dt.items.add(new File([buf], 'Планёрка.wav', { type: 'audio/wav' }));
  const input = document.querySelector('#transcribe-add input'); input.files = dt.files;
  input.dispatchEvent(new Event('change', { bubbles: true })); return true; })()"""


@pytest.mark.parametrize("width", [320, 1280])
def test_check_before_upload_tells_about_parts_and_sends_the_language(browser, live, width):
    """Источник берёт по 60 с: запись на 150 с — «будет расшифрована 3 частями», уходит с выбранным языком."""
    login = f"trcheck{width}"
    live.add_user(login)

    async def limits(request):
        return httpx.Response(200, json={"max_seconds": 60, "max_bytes": 25 << 20})
    live.gw.on["/speech/limits"] = limits
    r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), add_gateway(),
        *go("transcribe"), ("wait", "document.querySelector('#tr-language-pick')?.offsetWidth > 0"),
        set_value("#tr-language", "en"),
        ("eval", "chip", "document.querySelector('#tr-language-pick').textContent"),
        ("eval", "spy", SPY), ("eval", "file", LONG_WAV),
        ("wait", "window.releaseLimits"),
        ("eval", "preventReload", "!document.dispatchEvent(new Event('studio-before-auto-refresh', { cancelable: true }))"),
        ("eval", "release", "window.releaseLimits(); true"),
        ("wait", "window.sent.body"),
        ("eval", "note", "document.querySelector('#transcribe-check').textContent"),
        ("eval", "sent", "[window.sent.body, window.sent['x-studio-language']]"),
        ("eval", "fits", NO_OVERFLOW),
        ("eval", "go", "location.hash = '#/settings/input'"), ("wait", "document.querySelector('#dictation-language')"),
        set_value("#dictation-language", "ru"),
        ("eval", "device", "localStorage.getItem('studio-dictation-language')"),
        ("eval", "settingsFit", NO_OVERFLOW)], width=width, mobile=width == 320)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["chip"] == "English"
    assert v["preventReload"]
    assert v["note"] == "«Планёрка.wav» будет расшифрована 3 частями"
    assert v["sent"] == ["Планёрка.wav", "en"] and v["fits"]
    assert v["device"] == "ru" and v["settingsFit"]            # язык голосового ввода — выбор устройства
    assert not problems(r), problems(r)
