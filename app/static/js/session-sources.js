import { tr } from './i18n.js';
import { icon } from './icons.js';
import { el, openDialog } from './ui.js';

const GROUPS = {
  web: () => tr("Открытые страницы"), search: () => tr("Поисковые запросы"),
  file: () => tr("Прочитанные файлы"), mcp: () => tr("Источники MCP"),
  knowledge: () => tr("Документы из баз знаний"),
};

const string = (value) => typeof value === 'string' ? value.trim() : '';
const array = (value) => Array.isArray(value) ? value : [];

function webUrl(value) {
  const text = string(value);
  if (!/^https?:\/\//i.test(text) || /[\s\x00-\x1f\x7f]/u.test(text)) return null;
  try {
    const url = new URL(text);
    return url.username || url.password ? null : url.href;
  } catch { return null; }
}

function add(rows, kind, value, title) {
  const text = string(value);
  if (!text) return;
  const href = kind === 'web' ? webUrl(text) : null;
  if (kind === 'web' && !href) return;
  const label = string(title) || href || text;
  const key = `${kind}:${href || text}`;
  if (!rows.has(key) || (href && label !== href)) rows.set(key, { kind, label, href });
}

/** MCP web_run отдаёт адрес для открытия по ref_id в заголовке результата. */
function webResultPages(rows, output) {
  if (typeof output !== 'string') return;
  let content = [{ text: output }];
  if (output.startsWith('{') || output.startsWith('[')) {
    try {
      const data = JSON.parse(output);
      content = array(data?.content ?? data);
    } catch { /* A plain text title can begin with a bracket. */ }
  }
  for (const item of content) {
    const text = string(item?.text);
    for (const match of text.matchAll(/^(.+) \((https?:\/\/[^\s]+)\)\r?\n【[^】]+】[^\r\n]*; Source: (?:open|find|click)\(/gmu)) {
      add(rows, 'web', match[2], match[1]);
    }
  }
}

export function agentSources(rows, steps) {
  for (const step of array(steps)) {
    if (!step || step.error || (step.status && step.status !== 'completed')) continue;
    const input = step.input;
    if (!input || typeof input !== 'object') continue;
    const tool = string(step.tool).split('__').at(-1).toLowerCase().replace(/[_.\/-]/g, '');
    if (tool === 'websearch' && (input.action === 'openPage' || input.action === 'findInPage')) {
      add(rows, 'web', input.url);
    } else if (tool === 'websearch') {
      const queries = array(input.queries).filter(string);
      for (const query of queries.length ? queries : [input.query]) add(rows, 'search', query);
    } else if (tool === 'webrun' || tool === 'searchservicewebrun') {
      for (const query of [...array(input.search_query), ...array(input.system2_search_query),
        ...array(input.image_query), ...array(input.literature_search_query)]) add(rows, 'search', query?.q);
      for (const action of [...array(input.open), ...array(input.find)]) add(rows, 'web', action?.ref_id);
      if (input.open || input.find || input.click) webResultPages(rows, step.text);
    } else if (['webfetch', 'fetch', 'readpage', 'browsernavigate', 'navigatepage'].includes(tool)) {
      add(rows, 'web', input.url);
    } else if (tool === 'readmcpresource' || tool === 'resourcesread') {
      const uri = string(input.uri);
      if (uri) add(rows, 'mcp', [string(input.server), uri].filter(Boolean).join(' · '));
    } else if (tool === 'read' || tool === 'readfile') {
      add(rows, 'file', input.file_path || input.filePath || input.path);
    }
  }
}

export function projectSources(rows, steps) {
  for (const step of array(steps)) {
    if (!step || step.error || step.refused || step.waiting) continue;
    if (step.kind === 'search') add(rows, 'search', step.query);
    else if (step.kind === 'page' || step.kind === 'youtube') add(rows, 'web', step.url, step.title);
    else if (step.kind === 'knowledge') {
      for (const doc of array(step.sources)) add(rows, 'knowledge', doc);
    } else if (step.kind === 'mcp' && step.server && step.tool) add(rows, 'mcp', `${step.server} · ${step.tool}`);
  }
}

/** Источники открытой сессии. История дочитывается в фоне, живые шаги учитываются сразу. */
export function sourcesView(host, { id, collect, earlier, closed }) {
  const count = el('span', { class: 'code-changed-count', 'aria-hidden': 'true' });
  const button = el('button', { type: 'button', id, class: 'icon-btn sources-button',
    'aria-haspopup': 'dialog', 'aria-expanded': 'false' }, icon('globe'), count);
  const body = el('div');
  const note = el('p', { class: 'muted small sources-state', role: 'status' });
  const retry = el('button', { type: 'button', class: 'btn btn-sm', hidden: true }, tr("Повторить"));
  const older = new Map();
  let dialog = null, cursor = null, load = null, failed = false, missing = false, start = 0;
  let serial = '';

  function update({ before = start, unavailable = missing } = {}) {
    start = before;
    missing = unavailable;
    const rows = new Map(older);
    collect(rows);
    const more = Math.min(start, cursor ?? start) > 0;
    const badge = String(rows.size);
    if (count.textContent !== badge) count.textContent = badge;
    const label = tr("Источники ({0})", badge);
    const status = missing ? tr("История источников недоступна")
      : more && failed ? tr("Не удалось загрузить источники из ранней истории")
      : more ? tr("Загружаем источники из ранней истории…") : '';
    const title = status ? `${label} · ${status}` : label;
    if (button.title !== title) {
      button.title = title;
      button.setAttribute('aria-label', title);
    }
    if (!dialog?.open) return;
    retry.hidden = !more || !failed || missing;
    const detail = status || (rows.size ? '' : tr("Источников пока нет"));
    if (note.textContent !== detail) note.textContent = detail;
    const value = JSON.stringify([...rows]);
    if (value === serial) return;
    serial = value;
    const focused = body.contains(document.activeElement) ? document.activeElement.getAttribute('href') : null;
    body.replaceChildren(...Object.entries(GROUPS).flatMap(([kind, title]) => {
      const items = [...rows.values()].filter(row => row.kind === kind);
      return items.length ? [el('section', { class: 'sources-group' }, el('h3', {}, title()),
        el('ul', {}, ...items.map(({ label, href }) => el('li', {}, href
          ? el('a', { href, target: '_blank', rel: 'noopener noreferrer' }, label) : label,
        href && label !== href ? el('span', { class: 'muted small' }, href) : null))))] : [];
    }));
    if (focused) [...body.querySelectorAll('a')].find(link => link.getAttribute('href') === focused)?.focus({ preventScroll: true });
  }

  async function loadEarlier() {
    const startBefore = Math.min(start, cursor ?? start);
    if (!earlier || load || missing || startBefore <= 0) return;
    failed = false;
    const request = new AbortController();
    load = request;
    update();
    try {
      for (let before = startBefore; before > 0; before = Math.min(start, cursor)) {
        const page = await earlier(before, request.signal);
        if (request.signal.aborted) return;
        if (!Number.isInteger(page.start) || page.start < 0 || page.start >= before || page.notice) {
          failed = true;
          break;
        }
        for (const message of array(page.items)) if (message?.role === 'assistant') agentSources(older, message.steps);
        cursor = page.start;
        update();
      }
    } catch (err) {
      if (request.signal.aborted) return;
      if (err.code === 'closed') closed?.();
      failed = true;
    } finally {
      if (load === request) { load = null; update(); }
    }
  }

  function close() {
    dialog?.close();
    dialog = null;
    body.replaceChildren();
    serial = '';
    button.setAttribute('aria-expanded', 'false');
  }

  button.addEventListener('click', () => {
    const opened = openDialog(host, { id: `${id}-dialog`, title: tr("Источники"), body: [body, note, retry],
      cancelText: tr("Закрыть") });
    dialog = opened;
    dialog.classList.add('sources-dialog');
    button.setAttribute('aria-expanded', 'true');
    dialog.addEventListener('close', () => { if (dialog === opened) close(); });
    update();
    loadEarlier();
  });
  retry.addEventListener('click', loadEarlier);
  return {
    button, update, close,
    history({ before, unavailable, replace }) {
      if (replace) {
        load?.abort();
        load = null;
        older.clear();
        cursor = null;
        failed = false;
      }
      update({ before, unavailable });
      loadEarlier();
    },
    unmount() {
      load?.abort();
      load = null;
      close();
    },
  };
}
