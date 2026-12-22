import { tr } from './i18n.js';
/* Сессии помощников проекта (спека 2026-10-29-studio-code-workspace-design, 6.5): «Новый чат» первой строкой, затем
 * сессии в порядке сервера (открытые, затем закрытые, новые первыми) — название (без него «Новый чат»), время, откуда
 * («студия» / «вне Studio»), «закрыт», «идёт ход», «ждёт ответа».
 *
 * sessionList(host, { aid, pid, items, reload, exclude, picked, created, failed }) → { unmount() }:
 * - items — сохранённый список или обещание ответа, refresh — его фоновая сверка; поиск сохраняется при обновлении;
 *   exclude — чаты, которых в списке не надо;
 * - нажатие на сессию — picked(chat); закрытая сначала открывается снова (PATCH {state: "open"});
 * - «Новый чат» (#code-new-chat) — POST …/chats, затем created(chat);
 * - chatManage (мост 0.47.0, владелец) — «⋯» строки (.code-chat-more): «Переименовать» и «Удалить чат»
 *   (code-chat-manage.js), затем reload();
 * - отказ запроса — failed(err) (code.js: closed — к PIN, прочее — словами).
 * Текст машины — только textContent. */
import { api, me } from './api.js';
import { dialogDateTime } from './time.js';
import { ENGINE_NAMES, engineOrder } from './code-options.js';
import { el } from './ui.js';
import { historyMenu, historySearch } from './chat-history.js';
import { canDelete, canRename, deleteChat, renameChat } from './code-chat-manage.js';
import { worktreeView } from './code-worktrees.js';

const UNTITLED = tr("Новый чат");
/** Короткие подписи кнопок нового чата. */
const SHORT = { claude: 'Claude', deepseek: 'DeepSeek', pi: 'Pi' };

export function sessionList(host, { aid, pid, items, refresh = null, reload = null, exclude = new Set(), picked, created,
  failed, claude = true, codex = false, opencode = false, deepseek = false, antigravity = false, pi = false,
  install, starts = true, readonly = false,
  contentSearch = false, worktrees = false, worktreeOpened, chatManage = false, agent = null }) {
  const base = `/api/code/agents/${aid}/projects/${pid}/chats`;
  let alive = true;
  let found = Array.isArray(items) ? items : null;
  let loadError = false;
  let remote = null, timer = null, request = null, generation = 0;

  async function busy(button, work) {
    button.disabled = true;
    try {
      await work();
    } catch (err) {
      if (!alive) return;
      button.disabled = false;
      failed(err);
    }
  }

  function row(chat) {
    const closed = chat.state === 'closed';
    const marks = [el('span', { class: 'tag code-origin' }, chat.origin === 'studio' ? tr("студия") : tr("вне Studio"))];
    marks.unshift(el('span', { class: 'tag code-engine' },
      ENGINE_NAMES[chat.engine || 'claude']));
    if (closed) marks.push(el('span', { class: 'tag code-closed' }, tr("закрыт")));
    if (chat.asking) marks.push(el('span', { class: 'tag code-asking' }, tr("ждёт ответа")));
    else if (chat.running) marks.push(el('span', { class: 'tag code-running' }, tr("идёт ход")));
    if (typeof chat.modified === 'number' && chat.modified > 0) {
      marks.push(el('span', { class: 'muted small code-chat-time' }, dialogDateTime(chat.modified)));
    }
    const link = el('button', { type: 'button', class: 'code-chat-link' },
      el('span', { class: 'code-chat-title', title: chat.title || UNTITLED }, chat.title || UNTITLED),
      el('span', { class: 'code-marks' }, ...marks));
    const url = `${base}/${chat.chat}${chat.engine && chat.engine !== 'claude' ? `?engine=${chat.engine}` : ''}`;
    link.addEventListener('click', () => busy(link, async () => {
      if (closed && !readonly) await api('PATCH', url, { state: 'open' });   // наблюдатель отметок не меняет
      if (alive) picked(chat.chat, chat);
    }));
    return el('li', { 'data-chat': chat.chat, class: closed ? 'closed' : null }, link,
      ...(chatManage && !readonly ? manage(chat) : []));
  }

  /** «⋯» строки: переименовать и удалить — что позволяет помощник и происхождение сессии. */
  function manage(chat) {
    const items = [];
    const options = { url: `${base}/${chat.chat}`, engine: chat.engine || 'claude', title: chat.title, done: refreshList };
    if (canRename(chat, agent)) items.push([tr("Переименовать"), 'code-chat-rename', () => renameChat(host, options)]);
    if (canDelete(chat, agent)) items.push([tr("Удалить чат"), 'code-chat-delete btn-danger', () => deleteChat(host, options)]);
    return items.length ? historyMenu(chat.title || UNTITLED, items) : [];
  }

  async function refreshList() {
    const fresh = await reload?.().catch(() => null);
    if (alive && Array.isArray(fresh)) {
      found = fresh;
      query();
    }
  }

  const list = el('ul', { id: 'code-chats', class: 'code-chats' });
  const { heading, row: searchRow, input: search, byContent } = historySearch({ inputId: 'code-chat-search',
    scopeId: 'code-search-content', contentSearch, titlePlaceholder: tr("Название чата или агент"),
    contentPlaceholder: tr("Слова из переписки на компьютере") });
  const note = el('p', { class: 'chat-history-note small muted', role: 'status', id: 'code-search-status' });
  const normalize = (value) => String(value).toLocaleLowerCase('ru-RU').replace(/ё/g, 'е');
  const startersRow = starts ? el('div', { class: 'code-chat-starters', role: 'group', 'aria-label': tr("Новый чат") }) : null;
  function paintStarters() {
    const offered = { claude, codex, opencode, deepseek, antigravity, pi, studio: !!agent?.studio };
    const starters = engineOrder(me?.code_defaults).filter((engine) => offered[engine]).map((engine) => {
      const id = engine === 'claude' ? 'code-new-chat' : `code-new-${engine}`;
      const label = tr("Новый чат {0}", ENGINE_NAMES[engine]);
      const add = el('button', { type: 'button', id, class: 'code-chat-link code-new-chat', title: label,
        'aria-label': label }, SHORT[engine] || ENGINE_NAMES[engine]);
      add.addEventListener('click', () => busy(add, async () => {
        const { chat } = await api('POST', engine === 'claude' ? base : `${base}?engine=${engine}`);
        if (alive) created(chat, engine);
      }));
      return add;
    });
    startersRow.replaceChildren(...starters);
    if (!starters.length && install) {
      const button = el('button', { type: 'button', class: 'btn', 'aria-haspopup': 'dialog' }, tr('Установить помощника'));
      button.addEventListener('click', install);
      startersRow.append(button);
    }
  }
  if (starts) paintStarters();
  function paint() {
    const terms = normalize(search.value).trim().split(/\s+/).filter(Boolean);
    const content = byContent() && search.value.trim();
    const matches = content ? remote || [] : (found || []).filter((c) => {
      if (exclude.has(c.chat)) return false;
      if (!terms.length) return true;
      const label = normalize(`${ENGINE_NAMES[c.engine || 'claude']} ${c.title || UNTITLED}`);
      return terms.every((term) => label.includes(term));
    });
    const empty = loadError ? tr("Не удалось загрузить чаты") : found === null ? tr("Загружаю…")
      : terms.length ? tr("Ничего не найдено") : tr("Прошлых чатов пока нет");
    const byId = content ? new Map((found || []).map(item => [item.chat, item])) : null;
    list.replaceChildren(...(matches.length ? matches.map((chat) => {
      const li = row(byId ? { ...byId.get(chat.chat), ...chat } : chat);
      for (const snippet of chat.snippets || []) li.querySelector('button').append(
        el('span', { class: 'code-search-snippet' }, `${snippet.role === 'user' ? tr("Вы") : tr("Ответ")}: ${snippet.text}`));
      return li;
    })
      : [el('li', { class: 'code-chats-wait muted', role: 'status' }, empty)]));
  }
  function query() {
    clearTimeout(timer);
    request?.abort();
    const mine = ++generation;
    note.textContent = '';
    remote = null;
    paint();
    if (!byContent() || !search.value.trim()) return;
    note.textContent = tr("Ищу на компьютере…");
    timer = setTimeout(async () => {
      const own = new AbortController();
      request = own;
      try {
        const data = await api('POST', `/api/code/agents/${aid}/projects/${pid}/search`,
          { query: search.value.trim() }, { signal: own.signal });
        if (!alive || own.signal.aborted || mine !== generation) return;
        remote = data.items || [];
        note.textContent = data.complete === false ? tr("Поиск ограничен: проверена часть истории или не все помощники доступны") : '';
        paint();
      } catch (err) {
        if (!alive || own.signal.aborted || mine !== generation) return;
        note.textContent = tr("Не удалось выполнить поиск");
        failed(err);
      }
    }, 350);
  }
  search.addEventListener('input', query);
  paint();
  function updateSessions(next) {
    if (!alive) return;
    // Совпавшая сверка оставляет строку под курсором и фокус клавиатуры на месте.
    const same = Array.isArray(found) && JSON.stringify(found) === JSON.stringify(next);
    found = next;
    loadError = false;
    if (!same) paint();
  }
  const pending = refresh || (!Array.isArray(items) ? items : null);
  list.setAttribute('aria-busy', String(!!pending));
  if (pending) {
    pending.then(updateSessions, (err) => {
      if (!alive) return;
      if (found === null) { loadError = true; paint(); }
      failed(err);
    }).finally(() => { if (alive) list.setAttribute('aria-busy', 'false'); });
  }
  if (startersRow) host.append(startersRow);
  host.append(heading, searchRow, note, list);
  const copies = worktrees ? worktreeView(host, { aid, pid, opened: worktreeOpened }) : null;
  return {
    updateSessions,
    antigravityChanged(available) {
      if (!alive || !starts || antigravity === available) return;
      antigravity = available;
      paintStarters();
    },
    unmount() {
      alive = false;
      clearTimeout(timer);
      request?.abort();
      startersRow?.remove();
      heading.remove();
      searchRow.remove();
      note.remove();
      copies?.unmount();
      list.remove();
    },
  };
}
