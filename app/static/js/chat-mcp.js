import { tr } from './i18n.js';
/* MCP в диалоге (mcp_sources.py, спека 2026-11-21-studio-source-foundation-design §4 и §7a п. 2): окно
 * `#chat-mcp-dialog` с серверами учётки из `GET /api/mcp/catalog` («Обновить список» — `?refresh=1`).
 *
 * Сервер — переключатель `.chat-mcp-server`: общий включён по умолчанию, выключение пишет его в `mcp_off`; свой и
 * общий без отметки администратора «В диалоге по умолчанию» (`dialog_default: false`, «включается в диалоге
 * вручную») — только вручную, в `mcp_ids`. Внутри `<details>` — инструменты с переключателями `.chat-mcp-tool`: выключенный —
 * в `mcp_tools_off`; инструмент «с подтверждением» включён, как остальные (вызов ждёт «Запустить» в чате, chat-pending.js),
 * кроме загрузки файлов диалога `artifact_upload`: её Studio делает сама — по умолчанию выключена, включение пишет её в
 * `mcp_tools_on`.
 * У инструмента — описание и метки «интернет» (`open_world`: только при включённом «Интернете») и «с подтверждением»;
 * правила сервера (`instructions`) — свёрнутым «Правила сервера»; недоступный сервер — с его словами.
 *
 * Состояние окна — { ids, off, toolsOff, toolsOn } (как `_chat_view` диалога: `mcp_ids` — действующий набор);
 * «Сохранить» отдаёт `save(тело PATCH)` — полной заменой. Нового диалога ещё нет: раздел держит тело черновиком
 * (`draftCount` — число серверов для чипа `MCP (n)`; черновика нет — набор по умолчанию). */
import { api } from './api.js';
import { button, el, openDialog, words } from './ui.js';
import { dateTime } from './time.js';
import { copyButton, retention } from './mcp-file-actions.js';

const HINT = tr("Выбранная модель задаёт канал ответа. Отмеченные серверы MCP предоставляют ей дополнительные инструменты.");
const MAX_SERVERS = 16;   // как mcp_client.MAX_SERVERS
const JOB_STATES = {
  queued: tr("В очереди"), running: tr("Выполняется"), waiting_gpu: tr("Ожидает GPU"),
  completed: tr("Готово"), failed: tr("Ошибка"), interrupted: tr("Прервано"),
  cancelled: tr("Отменено"), expired: tr("Истёк срок хранения"), unknown: tr("Исполнитель недоступен"),
};

function recentJobs(server, host) {
  const base = `/api/mcp/servers/${server.id}/jobs`;
  const canReadResult = server.tools.some((tool) => tool.name === 'job_result');
  const list = el('div', {class: 'mcp-history-list', 'aria-live': 'polite'});
  const group = el('details', {class: 'mcp-history'}, el('summary', {}, tr("Недавние задания")),
    button(tr("Обновить"), {class: 'btn btn-sm'}, refresh), list);
  group.addEventListener('toggle', () => { if (group.open) refresh(); });

  let loaded = new Map(), version = 0;
  async function refresh(cursor = '') {
    const request = ++version;
    if (typeof cursor !== 'string') cursor = '';
    if (!cursor) list.textContent = tr("Загружаю…");
    try {
      const page = await api('GET', base + (cursor ? '?cursor=' + encodeURIComponent(cursor) : ''));
      if (request !== version) return;
      if (!cursor) loaded = new Map();
      for (const job of page.jobs) loaded.set(job.id, job);
      const active = job => ['queued', 'running', 'waiting_gpu'].includes(job.status);
      const jobs = [...loaded.values()].sort((a,b) => Number(active(b)) - Number(active(a)) || b.created - a.created);
      if (!jobs.length) {
        list.textContent = tr("Заданий пока нет");
        return;
      }
      list.replaceChildren(...jobs.map((job) => {
        const source = job.source === 'models' ? tr("Модели") : 'AITools';
        const row = el('div', {class: 'mcp-history-entry'},
          el('p', {}, [source, job.tool, job.created && dateTime(job.created), JOB_STATES[job.status]].filter(Boolean).join(' · ')));
        if (job.status === 'completed' && canReadResult) {
          const output = el('div', {class: 'mcp-result', role: 'status'});
          const open = button(tr("Открыть результат"), {class: 'btn btn-sm'}, async () => {
            open.disabled = true;
            try {
              const {text, files} = await api('GET', `${base}/${job.id}/result`);
              output.replaceChildren(...(text ? [el('pre', {}, text)] : []),
                ...files.filter(file => file.url).map(file => el('div', {},
                  el('a', {href: file.url}, file.name || tr("Скачать")),
                  el('p', {class:'muted small'}, retention(file)),
                  file.expires_at && file.path ? copyButton(host, server.id, file) : null)));
            } catch (error) {
              output.textContent = words(error);
            } finally {
              open.disabled = false;
            }
          });
          row.append(open, output);
        }
        return row;
      }));
      if (page.next_cursor) list.append(button(tr("Показать ещё"), {class:'btn btn-sm'},
        () => refresh(page.next_cursor)));
    } catch (error) {
      if (version === request) list.textContent = words(error);
    }
  }
  return group;
}

/** Пустое состояние: новый диалог без черновика — общие серверы по умолчанию. */
const UPLOAD = 'artifact_upload';               // как mcp_files.UPLOAD
export const DEFAULTS = Object.freeze({ ids: [], off: [], toolsOff: {}, toolsOn: {} });

/** Состояние окна из диалога сервера (`_chat_view`) или черновика (тело PATCH). */
export function stateOf(source) {
  if (!source) return DEFAULTS;
  return { ids: source.mcp_ids || [], off: source.mcp_off || [], toolsOff: source.mcp_tools_off || {},
    toolsOn: source.mcp_tools_on || {} };
}

/** Общий сервер, который действует в диалоге без явного включения (отметка «В диалоге по умолчанию»). */
export const byDefault = (s) => s.shared && s.dialog_default === true;

/** Число действующих серверов черновика нового диалога (как mcp_sources.dialog_servers): явные плюс общие
 *  включённые «в диалоге по умолчанию», кроме выключенных в диалоге. `servers` — ответ `GET /api/mcp`. */
export function draftCount(draft, servers) {
  const { ids, off } = stateOf(draft);
  const defaults = servers.filter((s) => byDefault(s) && s.enabled && !off.includes(s.id) && !ids.includes(s.id));
  return Math.min(ids.length + defaults.length, MAX_SERVERS);
}

/** Черновик из диалога сервера (первый ход не прошёл, диалог убран): общие серверы по умолчанию снова — по
 *  умолчанию, включённые вручную остаются явными. */
export function draftOf(view, servers) {
  const shared = new Set(servers.filter(byDefault).map((s) => s.id));
  return { mcp_ids: (view.mcp_ids || []).filter((id) => !shared.has(id)), mcp_off: view.mcp_off || [],
    mcp_tools_off: view.mcp_tools_off || {}, mcp_tools_on: view.mcp_tools_on || {} };
}

const sets = (map) => new Map(Object.entries(map).map(([sid, names]) => [Number(sid), new Set(names)]));
const plain = (map) => Object.fromEntries([...map].filter(([, names]) => names.size).map(([sid, names]) => [String(sid), [...names].sort()]));

/** Окно MCP диалога; `save(body)` — Promise, отказ — словами в окне. */
export function chooseDialogMcp(host, state, save) {
  const explicit = new Set(state.ids);
  const off = new Set(state.off);
  const toolsOff = sets(state.toolsOff);
  const toolsOn = sets(state.toolsOn);
  let items = [];

  const list = el('div', { id: 'chat-mcp-servers', class: 'chat-mcp-servers' });
  const status = el('p', { class: 'muted small', id: 'chat-mcp-status', 'aria-live': 'polite' }, tr("Загружаю…"));
  const fail = el('p', { class: 'error', 'aria-live': 'polite' });
  const refresh = button(tr("Обновить список"), { class: 'btn', id: 'chat-mcp-refresh', disabled: true }, () => load(true));
  const submit = button(tr("Сохранить"), { class: 'btn btn-accent', id: 'chat-mcp-save', disabled: true });
  const dialog = openDialog(host, { id: 'chat-mcp-dialog', title: tr("Инструменты MCP"), actions: [refresh, submit], body: [
    el('p', {}, HINT),
    status, list, el('a', { href: '#/settings/chat' }, tr("Настроить подключения MCP")), fail] });

  const named = (map, sid) => {
    if (!map.has(sid)) map.set(sid, new Set());
    return map.get(sid);
  };
  const serverOn = (s) => s.state !== 'off' && (byDefault(s) ? !off.has(s.id) : explicit.has(s.id));
  // загрузку файлов диалога (`artifact_upload`) Studio делает сама, без карточки «Запустить»: «с подтверждением» она
  // по умолчанию выключена и включается явно (`mcp_tools_on`, mcp_files.py)
  const gated = (t) => t.confirm && t.name === UPLOAD;
  const toolOn = (s, t) => !named(toolsOff, s.id).has(t.name) && (!gated(t) || named(toolsOn, s.id).has(t.name));

  function setServer(s, on) {
    if (byDefault(s)) {
      if (on) off.delete(s.id);
      else off.add(s.id);
    } else if (on) explicit.add(s.id);
    else explicit.delete(s.id);
  }

  /* «с подтверждением» включён, как остальные: его вызов ждёт «Запустить» в чате */
  function setTool(s, t, on) {
    if (on) {
      named(toolsOff, s.id).delete(t.name);
      if (gated(t)) named(toolsOn, s.id).add(t.name);
    } else if (gated(t)) named(toolsOn, s.id).delete(t.name);
    else named(toolsOff, s.id).add(t.name);
  }

  function toolRow(s, t, summary) {
    const control = el('input', { type: 'checkbox', role: 'switch', class: 'chat-mcp-tool', 'data-tool': t.name,
      'aria-label': tr("Инструмент {0}", t.title || t.name) });
    control.checked = toolOn(s, t);
    control.disabled = !serverOn(s);
    control.addEventListener('change', () => {
      setTool(s, t, control.checked);
      summary();
    });
    return el('li', { class: 'chat-mcp-tool-row', 'data-tool': t.name },
      el('label', { class: 'check chat-mcp-tool-head' }, control, el('span', { class: 'chat-mcp-tool-name' }, t.title || t.name),
        t.open_world ? el('span', { class: 'tag chat-mcp-web', title: tr("Работает только при включённом «Интернете»") }, tr("интернет")) : null,
        t.confirm ? el('span', { class: 'tag chat-mcp-confirm', title: (gated(t) ? tr("По умолчанию выключен: включите, если доверяете ему")
          : tr("Запускается только после вашего подтверждения в чате")) },
          tr("с подтверждением")) : null),
      t.title && t.title !== t.name ? el('code', { class: 'chat-mcp-tool-code' }, t.name) : null,
      t.description ? el('p', { class: 'muted small chat-mcp-tool-text' }, t.description) : null);
  }

  function serverRow(s) {
    const control = el('input', { type: 'checkbox', role: 'switch', class: 'chat-mcp-server', id: `chat-mcp-${s.id}` });
    control.checked = serverOn(s);
    control.disabled = s.state === 'off';
    const count = el('span', { class: 'chat-mcp-count' });
    const summary = () => {
      count.textContent = tr("Инструменты: {0} из {1}", s.tools.filter((t) => toolOn(s, t)).length, s.tools.length);
    };
    const tools = s.tools.map((t) => toolRow(s, t, summary));
    summary();
    control.addEventListener('change', () => {
      setServer(s, control.checked);
      for (const row of tools) row.querySelector('.chat-mcp-tool').disabled = !control.checked;
    });
    return el('section', { class: 'chat-mcp-item', 'data-sid': String(s.id) },
      el('label', { class: 'check chat-mcp-head' }, control, el('b', { class: 'chat-mcp-name' }, s.name),
        s.shared ? el('span', { class: 'tag' }, tr("общий")) : null),
      s.shared && !byDefault(s) ? el('p', { class: 'muted small chat-mcp-manual' }, tr("включается в диалоге вручную")) : null,
      s.state === 'error' ? el('p', { class: 'error small chat-mcp-error' }, words(s.message)) : null,
      s.state === 'off' ? el('p', { class: 'muted small' }, tr("Выключен в настройках подключения")) : null,
      s.trimmed ? el('p', { class: 'muted small chat-mcp-trimmed' }, tr("Сервер предлагает больше 128 инструментов — показаны первые 128")) : null,
      s.instructions ? el('details', { class: 'chat-mcp-rules' }, el('summary', {}, tr("Правила сервера")),
        el('p', { class: 'small chat-mcp-instructions' }, s.instructions)) : null,
      tools.length ? el('details', { class: 'chat-mcp-tools' }, el('summary', {}, count), el('ul', {}, ...tools)) : null,
      s.contracts?.jobs ? recentJobs(s, host) : null);
  }

  async function load(again = false) {
    refresh.disabled = true;
    status.textContent = tr("Загружаю…");
    try {
      const out = await api('GET', `/api/mcp/catalog${again ? '?refresh=1' : ''}`);
      if (!dialog.open) return;
      items = out.items.map((s) => ({ tools: [], ...s }));    // недоступный сервер приходит без списка инструментов
      list.replaceChildren(...items.map(serverRow));
      status.textContent = items.length ? '' : tr("Подключений MCP пока нет");
      submit.disabled = false;
    } catch (err) {
      status.textContent = words(err);
    } finally {
      refresh.disabled = false;
    }
  }

  submit.addEventListener('click', async () => {
    if (submit.disabled) return;
    const known = new Map(items.map((s) => [s.id, s]));
    // свой и общий «вручную» — в `mcp_ids`; общий по умолчанию там — только если сервер сейчас выключен (иначе он и
    // так действует по умолчанию)
    const ids = [...explicit].filter((id) => known.has(id) && (!byDefault(known.get(id)) || known.get(id).state === 'off'));
    submit.disabled = true;
    fail.textContent = '';
    try {
      await save({ mcp_ids: ids, mcp_off: [...off], mcp_tools_off: plain(toolsOff), mcp_tools_on: plain(toolsOn) });
      dialog.close();
    } catch (err) {
      fail.textContent = words(err);
      submit.disabled = false;
    }
  });

  load();
  return dialog;
}
