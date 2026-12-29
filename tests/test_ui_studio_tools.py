"""Drive actual file processing from chat, including the phone layout."""
import base64

import pytest
from fake_bridge import FakeMachine
from test_ui_browser import (API, READY, add_gateway, browser, code_online, live, open_new_chat, problems, set_value, signin)  # noqa: F401

pytestmark = [pytest.mark.integration, pytest.mark.timeout(180)]


@pytest.mark.parametrize("width", [320, 1280])
def test_create_table_from_chat(browser, live, width):
    login = f"tools-{width}"
    live.add_user(login)
    lang = "ru" if width == 320 else "en"
    result = browser.drive(live.url + "/", [*signin(login), ("wait", READY), add_gateway(),
        ("click", "#myfiles-open"), ("wait", "document.querySelector('#myfiles-tools')"),
        ("click", "#myfiles-tools"), set_value("#tool-operation", "help"),
        ("eval", "help", """(() => {
          const dialog = document.querySelector('#studio-tools');
          return [dialog.querySelector('#tool-operation').selectedOptions[0].textContent, /spark/i.test(dialog.innerText)];
        })()"""),
        ("press", "Escape"), ("wait", "!document.querySelector('#studio-tools[open]')"),
        *open_new_chat(width == 320),
        ("eval", "badge", """(async () => {
          const {badgeText} = await import('/static/js/chat-messages.js');
          return badgeText([{kind: 'table'}]);
        })()"""),
        ("click", "#composer .add-source"), ("click", "#chat-file-tools"),
        ("wait", "document.querySelector('#tool-operation')"),
        ("eval", "panels", """(() => {
          const s = document.querySelector('#tool-operation'), d = s.closest('dialog');
          const create = URL.createObjectURL;
          URL.createObjectURL = blob => { window.createdToolFile = blob; return create(blob); };
          const overflow = [];
          for (const opt of s.options) {
            s.value = opt.value; s.onchange();
            if (d.scrollWidth > d.clientWidth + 1) overflow.push(s.value);
          }
          s.value = 'table'; s.onchange(); return overflow;
        })()"""),
        set_value("#studio-tools textarea", "Product;Quantity\nTea;10"),
        ("click", "#tool-run"),
        ("wait", "document.querySelector('#studio-tools a[download]') || !document.querySelector('#tool-run').disabled"),
        ("eval", "file", """(async () => {
          const d = document.querySelector('#studio-tools'), a = d.querySelector('a[download]');
          if (!a) return d.innerText;
          const raw = window.createdToolFile;
          return [a.download, await raw.slice(0, 2).text()];
        })()"""),
        set_value("#tool-operation", "report"),
        ("eval", "setup", """(() => {
          const d = document.querySelector('#studio-tools');
          const picker = d.querySelector('input[type=file]'), dt = new DataTransfer();
          dt.items.add(new File([window.createdToolFile], 'source.xlsx'));
          picker.files = dt.files;
          picker.dispatchEvent(new Event('change'));
        })()"""),
        ("wait", "document.querySelectorAll('#studio-tools select[multiple] option').length === 6"),
        ("eval", "layout", """(() => {
          const d = document.querySelector('#studio-tools'), metric = d.querySelectorAll('select[multiple]')[1];
          metric.value = 'Quantity';
          metric.onchange();
          const add = [...d.querySelectorAll('button')].find(b => /Добавить условие|Add condition/.test(b.innerText));
          add.scrollIntoView({block:'center'});
          const rect = add.getBoundingClientRect();
          const hit = document.elementFromPoint(rect.x + rect.width/2, rect.y + rect.height/2);
          add.click();
          d.querySelector('.table-filter input').value = 'Tea';
          return [d.scrollWidth <= d.clientWidth + 1, add.contains(hit), add.scrollWidth <= add.clientWidth + 1];
        })()"""),
        ("click", "#tool-run"), ("wait", "document.querySelector('#studio-tools a[download]')"),
        ("eval", "report", "document.querySelector('#studio-tools a[download]').download")],
        width=width, mobile=width == 320, init=f"localStorage.setItem('studio-language', '{lang}')")
    assert not result.get("failed"), result
    assert result["values"]["help"] == ["Что умеет Studio" if lang == "ru" else "What Studio can do", False]
    assert result["values"]["file"] == ["table.xlsx", "PK"]
    assert result["values"]["badge"].endswith(" · 1")
    assert result["values"]["report"] == "report.xlsx"
    assert result["values"]["layout"] == [True, True, True]
    assert not result["values"]["panels"]
    assert not problems(result), result.get("log")


def test_project_link_password_and_file_in_public_view(browser, live, cdp_process):
    login = "tools-share"
    live.add_user(login)
    setup = """(async () => {
      const {api} = API_MODULE;
      const pid = (await api('POST', '/api/chat-projects', {name:'Project'})).id;
      await api('POST', '/api/chat-projects/'+pid+'/files/upload', new Blob(['sample']),
                {headers:{'x-studio-name':'notes.txt'}});
      return location.hash = '#/myfiles?p='+pid;
    })()""".replace("API_MODULE", API)
    result = browser.drive(live.url + "/", [*signin(login), ("wait", READY),
        ("eval", "setup", setup), ("click", '#myfiles-list [data-name="notes.txt"] [title="Создать ссылку на файл или папку"]'),
        set_value("#project-link select", "public"), set_value("#project-link input[type=password]", "sample-password"),
        ("click", "#project-link .actions .btn-sm"),
        ("wait", "document.querySelector('#project-link input[readonly]').value.includes('/f#')"),
        ("eval", "link", "document.querySelector('#project-link input[readonly]').value")])
    assert not result.get("failed"), result
    with cdp_process.isolated() as clean:
        got = clean.drive(result["values"]["link"], [
            ("wait", "!document.querySelector('#file-card input[type=password]').hidden"),
            set_value("#file-card input[type=password]", "sample-password"),
            ("click", "#file-card input[type=password] + button"), ("wait", "!document.getElementById('file-download').hidden"),
            ("click", "#file-download"), ("wait", "document.querySelector('#file-status').textContent !== ''"),
            ("eval", "body", "fetch('/f/file').then(r => r.text())")], width=320, mobile=True,
            init="HTMLAnchorElement.prototype.click = function() {}")
    assert not got.get("failed") and got["values"]["body"] == "sample", got


def test_record_ranges_and_deadline_counts_use_the_account_day(browser, live, monkeypatch):
    import clock
    from datetime import datetime
    from test_ui_browser import live_sql

    login = "record-period"
    uid = live.add_user(login)
    live_sql(live, "UPDATE users SET timezone = 'America/New_York' WHERE id = ?", (uid,))
    stamp = datetime.fromisoformat('2026-03-09T02:30:00+00:00').timestamp()
    monkeypatch.setattr(clock, 'NOW', lambda: stamp)
    seed = r"""(async () => {
      Date.now = () => Date.parse('2026-03-09T02:30:00Z');
      const {api} = API_MODULE;
      const kb = await api('POST', '/api/knowledge', {name:'Tasks'});
      const text = 'Срок 2026-03-07\nСрок 2026-03-08\nСрок 2026-03-14\nСрок 2026-03-15';
      await api('POST', '/api/knowledge/'+kb.id+'/documents', new Blob([text]),{headers:{'x-studio-name':'notes.txt'}});
      return true;
    })()""".replace("API_MODULE", API)
    dates = "[...document.querySelectorAll('#studio-tools input[type=date]')].map(e=>e.value)"
    summary = "document.querySelector('.tool-result > .muted').textContent"
    result = browser.drive(live.url + "/", [*signin(login), ("wait", READY), ("eval", "seed", seed),
        ("click", "#myfiles-open"), ("click", "#myfiles-tools"), set_value("#tool-operation", "meetings"),
        ("click", ".record-periods [data-period='7']"), ("eval", "past", dates),
        set_value("#tool-operation", "deadlines"), ("click", ".record-periods [data-period='7']"),
        ("eval", "ahead", dates), set_value("#studio-tools input[type=number][value='100']", "1"),
        ("click", "#tool-run"), ("wait", "document.querySelector('.tool-records .check')"),
        ("eval", "before", summary), ("click", ".tool-records .check input"),
        ("wait", "!document.querySelector('.tool-records .check input').disabled"),
        ("eval", "after", summary), ("click", ".tool-result > button"),
        ("wait", "document.querySelector('.tool-result > button').hidden"),
        ("eval", "page", "document.querySelector('.tool-records').textContent"),
        ("click", ".record-periods [data-period='overdue']"),
        ("click", "#tool-run"), ("wait", "document.querySelector('.tool-records .check')"),
        ("eval", "late", "document.querySelector('.tool-records').textContent")], width=320, mobile=True)
    assert not result.get("failed") and not problems(result), result
    values = result["values"]
    assert values["past"] == ["2026-03-02", "2026-03-08"]
    assert values["ahead"] == ["2026-03-08", "2026-03-14"]
    assert "За 7 дней · 2" in values["before"] and "За 7 дней · 1" in values["after"]
    assert "2026-03-08" in values["page"] and "2026-03-14" in values["page"]
    assert "2026-03-07" in values["late"] and "2026-03-08" not in values["late"]


def test_meeting_table_opens_source_and_temporarily_reveals_a_field(browser, live):
    login = "tools-records"
    live.add_user(login)
    seed = """(async () => {
      const {api} = API_MODULE;
      const kb = await api('POST', '/api/knowledge', {name:'Events'});
      const raw = new Blob(['Meeting 2026-01-02\\nPassword: example-value']);
      return (await api('POST', '/api/knowledge/'+kb.id+'/documents', raw,
          {headers:{'x-studio-name':'notes.txt'}})).name;
    })()""".replace("API_MODULE", API)
    result = browser.drive(live.url + "/", [*signin(login), ("wait", READY), ("eval", "seed", seed),
        ("click", "#myfiles-open"), ("click", "#myfiles-tools"), set_value("#tool-operation", "meetings"),
        ("click", "#tool-run"), ("click", ".tool-records tbody button"),
        ("wait", "document.querySelector('#kb-record pre button')"),
        ("eval", "initial", "document.querySelector('#kb-record pre').textContent"),
        ("click", "#kb-record pre button"), ("wait", "document.querySelector('#kb-record pre button[aria-pressed=true]')"),
        ("eval", "revealed", "document.querySelector('#kb-record pre button').textContent"),
        ("click", "#kb-record pre button"), ("eval", "hidden", "document.querySelector('#kb-record pre').textContent")],
        width=320, mobile=True)
    assert not result.get("failed"), result
    data = result["values"]
    assert data["initial"] == data["hidden"] and "example-value" not in data["initial"]
    assert data["revealed"] == "example-value"


def test_indexed_workbook_uses_original_row_numbers_in_filtered_results(browser, live):
    import office_tools

    login = "indexed-table"
    live.add_user(login)
    data = office_tools.spreadsheet([["Team", "Password", "May", "June"],
                                     ["Blue", "example-field", "", "+"], ["Red", "other-field", "+", "+"]])
    seed = """(async () => {
      const {api} = API_MODULE;
      const kb = await api('POST', '/api/knowledge', {name:'Events'});
      const raw = new Blob([Uint8Array.from(atob('DATA'), c => c.charCodeAt(0))]);
      return (await api('POST', '/api/knowledge/'+kb.id+'/documents', raw,
          {headers:{'x-studio-name':'team.xlsx'}})).id;
    })()""".replace("DATA", base64.b64encode(data).decode()).replace("API_MODULE", API)
    result = browser.drive(live.url + "/", [*signin(login), ("wait", READY), ("eval", "seed", seed),
        ("click", "#myfiles-open"), ("click", "#myfiles-tools"), set_value("#tool-operation", "mentions"),
        set_value("#studio-tools input[type=text]", "red"), ("click", "#tool-run"),
        ("click", ".tool-records button"), ("click", "#kb-record details summary"),
        ("wait", "document.querySelector('#kb-record details select')?.value === 'Sheet'"),
        ("click", "#kb-record details button"), set_value("#kb-record .table-filter input", "Red"),
        set_value("#kb-record [placeholder='C:N']", "C:D"),
        ("click", "#kb-record details > button:last-of-type"), ("wait", "document.querySelector('#kb-record tbody')"),
        ("eval", "cells", "[...document.querySelectorAll('#kb-record td')].map(td => td.textContent)"),
        ("eval", "fits", "document.querySelector('#kb-record').scrollWidth <= innerWidth")], width=320, mobile=True)
    assert not result.get("failed"), result
    assert result["values"]["cells"][:3] == ["3", "2", "Red"]
    assert "other-field" not in result["values"]["cells"] and result["values"]["fits"]
    assert not problems(result), result.get("log")


def test_browser_face_selection_handles_multiple_detected_targets(browser, live):
    script = """(async () => {
      const {faceEditor} = await import('/static/js/tool-media.js');
      const host = document.createElement('div');
      document.body.append(host);
      const canvas = document.createElement('canvas');
      canvas.width = 200;
      canvas.height = 100;
      const blob = await new Promise(resolve => canvas.toBlob(resolve));
      Object.defineProperty(globalThis, 'FaceDetector', {configurable:true, value: class {
        detect() { return [0,100].map(x => ({boundingBox: {x,y:0,width:90,height:90}})); }
      }});
      await faceEditor(host, [blob,blob], () => {});
      host.querySelector('button').click();
      await Promise.resolve();
      await Promise.resolve();
      await Promise.resolve();
      const faces = host.querySelector('select[multiple]');
      for (const opt of faces.options) opt.selected = true;
      faces.onchange();
      const last = [...host.querySelectorAll('canvas')].at(-1);
      return [faces.selectedOptions.length, last.width, last.hidden];
    })()"""
    result = browser.drive(live.url + "/", [*signin(), ("wait", READY), ("eval", "faces", script)])
    assert not result.get("failed"), result
    assert result["values"]["faces"] == [2, 200, False]


def test_media_polling_stops_at_deadline_or_cancellation(browser, live):
    script = """(async () => {
      const {mediaTask} = await import('/static/js/tool-media.js');
      const original = window.fetch, timeout = AbortSignal.timeout;
      const jobs = '/api/media-workbench/jobs';
      const results = [];
      try {
        for (const cancel of [true, false]) {
          const user = new AbortController(), deadline = new AbortController();
          AbortSignal.timeout = () => deadline.signal;
          let polls = 0, deletes = 0;
          window.fetch = async (path, params) => {
            if (!String(path).startsWith(jobs)) return original(path, params);
            if (path === jobs) return Response.json({id:'job'});
            if (params.method === 'DELETE') deletes++;
            if (params.method === 'GET') {
              if (++polls > 1) return Response.json({state:'failed'});
              setTimeout(() => (cancel ? user : deadline).abort(), 0);
              return Response.json({state:'queued'});
            }
            return new Response(null, {status:204});
          };
          try { await mediaTask('probe', [], {}, user.signal, () => {}); }
          catch (err) { results.push([polls, deletes, cancel ? err.name : err.message]); }
        }
        return results;
      } finally { window.fetch = original; AbortSignal.timeout = timeout; }
    })()"""
    result = browser.drive(live.url + "/", [*signin(), ("wait", READY), ("eval", "poll", script)])
    assert not result.get("failed"), result
    assert result["values"]["poll"] == [[1, 1, "AbortError"],
                                        [1, 0, "Время ожидания истекло. Проверьте задание в истории раздела."]]


def test_dubbing_transcribes_the_clip_and_muxes_the_russian_reading(browser, live):
    pipeline = """(async () => {
      const {mediaTask} = await import('/static/js/tool-media.js');
      const original = window.fetch;
      const calls = [], jobs = '/api/media-workbench/jobs';
      let n = 0;
      window.fetch = async (path, params) => {
        const method = params?.method;
        if (path === jobs) {
          calls.push(JSON.parse(params.body).edit);
          return Response.json({id:String(++n)});
        }
        if (path.startsWith(jobs)) {
          if (path.endsWith('/input')) return new Response(null, {status:204});
          if (path.endsWith('/transcribe')) { calls.push(path); return Response.json({id:'a'}); }
          if (path.includes('/result?file=')) return new Response('video' + n);
          return Response.json({state:'done', files:['source.mp4']});
        }
        if (path === '/api/transcripts/a') return Response.json({state:'done', duration:6, segments:[{text:'Yes'}]});
        if (path === '/api/translate') { calls.push(JSON.parse(params.body).text); return Response.json({id:'t'}); }
        if (path === '/api/translate/t') return Response.json({state:'done', result_lang:'ru', parts:[{text:'Да'}]});
        if (path === '/api/speeches/read') { calls.push(JSON.parse(params.body).text); return Response.json({chat_id:'s'}); }
        if (path === '/api/speeches/s') return Response.json({state:'done', duration:9, media_id:'audio'});
        if (path === '/api/media/audio') return new Response('audio');
        return original(path, params);
      };
      try {
        const result = await mediaTask('dub', [new File(['test'],'in.mp4')], {mix:'mix',startSec:2,length:6},
          new AbortController().signal, () => {});
        return [await result.text(), ...calls];
      } finally { window.fetch = original; }
    })()"""
    result = browser.drive(live.url + "/", [*signin(), ("wait", READY), ("eval", "pipeline", pipeline)])
    assert not result.get("failed"), result
    assert result["values"]["pipeline"] == ["video2", {"operation": "clip", "start": "00-00-02", "length": "00-00-06"},
        "/api/media-workbench/jobs/1/result/0/transcribe", "Yes", "Да", {"operation": "mix", "track_speed": 1.5}]


def test_public_dubbing_falls_back_to_recorded_video_and_returns_a_job(browser, live):
    script = """(async () => {
      const {mediaTask} = await import('/static/js/tool-media.js');
      const original = window.fetch, ask = window.confirm;
      const calls = [], url = 'https://www.youtube.com/watch?v=abcdefghijk';
      window.confirm = () => true;
      window.fetch = async (path, params) => {
        if (path.endsWith('/video-info')) return Response.json({public:true, duration:12, audio:true, language:'en', url});
        if (path.endsWith('/jobs')) {
          const opts = JSON.parse(params.body).download;
          calls.push([opts.translate || false, opts.recorded_only]);
          if (opts.translate) return Response.json({detail:{code:'media_vot',message:'unavailable'}}, {status:409});
          return Response.json({id:'job'});
        }
        if (path.endsWith('/start')) return Response.json({state:'queued'});
        if (path.endsWith('/job')) return Response.json({state:'done',files:['video.mp4']});
        if (path.endsWith('/transcribe')) {
          calls.push(params.headers['x-studio-dub']);
          return Response.json({id:'tr'});
        }
        return original(path, params);
      };
      try {
        const response = await mediaTask('dub', [], {query:url,dubbing:'vot',mix:'mix'},
          new AbortController().signal, () => {});
        return [response.id, ...calls];
      } finally { window.fetch = original; window.confirm = ask; }
    })()"""
    result = browser.drive(live.url + "/", [*signin(), ("wait", READY), ("eval", "vot", script)])
    assert not result.get("failed"), result
    assert result["values"]["vot"] == ["tr", [True, True], [False, True], "timed"]


def test_send_generated_file_to_work_computer(browser, live):
    login = "tools-pc"
    live.add_user(login)
    machine = FakeMachine({"alpha": {"files": {}}})
    machine.file_operations = machine.file_upload = True
    _, server = code_online(live, login, machine)
    try:
        result = browser.drive(live.url + "/", [*signin(login), ("wait", READY),
            ("click", "#myfiles-open"), ("click", "#myfiles-tools"),
            set_value("#tool-operation", "table"), set_value("#studio-tools textarea", "Product;Quantity\nTea;10"),
            ("click", "#tool-run"), ("click", "#studio-tools .tool-result button"),
            ("wait", "document.querySelector('#send-computer .actions .btn-sm:not(:disabled)')"),
            ("click", "#send-computer .actions .btn-sm"),
            ("wait", "document.querySelector('#send-computer [role=status]').textContent.includes('Отправлено 1')"),
            ("click", "#send-computer .actions .btn-sm"),
            ("wait", "document.querySelector('#send-computer [role=status]').textContent.includes('пропущено 1')")],
            width=320, mobile=True)
        assert not result.get("failed"), result
        assert machine.projects["alpha"]["files"]["table.xlsx"].startswith(b"PK")
    finally:
        server.stop()
