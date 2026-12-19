/* Список диалогов «Чата» (спека 2026-11-25-studio-skills-status-local-models, п. 23).
 *
 * chatList(list, { row, project, loaded }) → заголовок, поиск, reload(), seen(chat | null), unmount():
 * - reload() — GET /api/chats; сначала группа «Закреплённые» (`pinned`), затем остальные по `updated`.
 *   Строку строит row(item) (chat.js, listItem); модуль дописывает метки span.chat-mark[data-mark=busy|unread|draft] —
 *   слова в aria-label и title; «идёт ответ» важнее «не прочитано».
 *   Перерисовка — только когда ответ сервера изменился. Опрос — раз в
 *   LIST_POLL_MS при активных диалогах и реже без них, пока страница видна. Удачный ответ — loaded(items); итог — items или null.
 *   Отказ при нарисованном списке (нет связи, выкладка) список не стирает — повтор через LIST_POLL_MS; без списка —
 *   слова отказа на его месте.
 * - Поиск по названиям — локальный. По содержимому своих диалогов проекта — POST /api/search.
 * - seen(chat, waiting) — страница видна и `updated` открытого диалога ещё не отмечен: POST …/seen (отказ молча), метка
 *   «не прочитано» строки снимается сразу и не возвращается, пока `updated` прежний. waiting — в диалоге ждущая
 *   карточка: пока её видно, POST …/seen повторяется раз в SEEN_REPEAT_MS — напоминание (chat_pending.remind)
 *   отсчитывает интервал от взгляда и не приходит ни одному устройству того, кто смотрит на карточку.
 * - черновик — draftStore(CHAT_DRAFTS).has(id); событие `studio-dialog-draft` перерисовывает только метки строки. */
import { tr } from './i18n.js';
import { api } from './api.js';
import { historySearch } from './chat-history.js';
import { CHAT_DRAFTS, draftStore } from './dialog-drafts.js';
import { el, words } from './ui.js';

export const LIST_POLL_MS = 5000;
const IDLE_POLL_MS = 30000;
const SEEN_REPEAT_MS = 60000;     // как chat_pending.REMIND_TICK_SEC: проход напоминаний — раз в минуту
const MARKS = { busy: tr("идёт ответ"), asking: tr("ждёт ответа"), unread: tr("не прочитано"), draft: tr("есть черновик") };

export function chatList(list, { row, project, loaded = () => {} }) {
  const drafts = draftStore(CHAT_DRAFTS);
  const { heading, row: searchRow, input: search, byContent } = historySearch({ inputId: 'chat-search', scopeId: 'chat-search-content' });
  const searchNote = el('p', { class: 'chat-history-note small muted', role: 'status' });
  let items = [];
  let answer = null;          // JSON последнего ответа сервера: тот же — без перерисовки
  let reading = 0;            // номер последнего запроса: поздний ответ прежнего не перебьёт новый
  let timer = null;
  let searchTimer = null, searchRequest = null, matches = null;
  let alive = true;
  const looked = new Map();   // id → `updated`, отмеченный POST …/seen
  const rows = new Map();     // id → { item, box } нарисованной строки
  let watching = null;        // { id, timer } открытого диалога с ждущей карточкой

  function markSeen(id) {
    api('POST', `/api/chats/${id}/seen`, undefined, { keepalive: true, unlock: false }).catch(() => {});
  }

  function watch(id) {
    if (watching?.id === id) return;
    if (watching) clearInterval(watching.timer);
    watching = id === null ? null : { id, timer: setInterval(() => {
      if (document.visibilityState === 'visible') markSeen(id);
    }, SEEN_REPEAT_MS) };
  }

  function unread(item) {
    return item.unread && !(looked.get(item.id) >= (Number(item.updated) || 0));
  }

  function activity(item) {
    return item.asking ? 'asking' : item.busy ? 'running' : unread(item) ? 'unread' : null;
  }

  function paintMarks(id) {
    const shown = rows.get(id);
    if (!shown) return;
    const { item, box } = shown;
    const state = activity(item);
    const kinds = [state === 'running' ? 'busy' : state, drafts.has(id) ? 'draft' : null].filter(Boolean);
    box.replaceChildren(...kinds.map((kind) => el('span', { class: 'chat-mark', 'data-mark': kind, role: 'img',
      'aria-label': MARKS[kind], title: MARKS[kind] })));
  }

  function decorate(item, match) {
    const li = row(item, match);
    if (item.readonly) return li;
    const box = el('span', { class: 'chat-marks' });
    li.firstElementChild.append(box);
    rows.set(item.id, { item, box });
    paintMarks(item.id);
    return li;
  }

  function paint() {
    rows.clear();
    const pid = project();
    const scoped = pid ? items.filter((item) => item.project_id === pid) : [];
    if (!scoped.length) {
      list.replaceChildren(el('li', { class: 'muted chat-list-note' }, tr("Прошлых чатов пока нет")));
      return;
    }
    const query = search.value.trim().toLocaleLowerCase();
    const contentLookup = query && byContent();
    if (contentLookup && matches === null) {
      list.replaceChildren();
      return;
    }
    const terms = query.replaceAll('ё', 'е').split(/\s+/);
    const found = contentLookup ? scoped.filter(item => matches.has(item.id)) : scoped.filter(item => {
      const title = (item.title || tr("Новый диалог")).toLocaleLowerCase().replaceAll('ё', 'е');
      return terms.every(term => title.includes(term));
    });
    if (!found.length) {
      list.replaceChildren(el('li', { class: 'muted chat-list-note' }, tr("Ничего не найдено")));
      return;
    }
    const pinned = found.filter((i) => i.pinned);
    const render = item => decorate(item, contentLookup ? matches.get(item.id) : null);
    list.replaceChildren(...(pinned.length ? [el('li', { class: 'chat-group' }, tr("Закреплённые"))] : []),
      ...pinned.map(render), ...found.filter((i) => !i.pinned).map(render));
  }

  function query() {
    clearTimeout(searchTimer);
    searchRequest?.abort();
    matches = null;
    searchNote.textContent = '';
    paint();
    const q = search.value.trim(), projectId = project();
    if (!q || !projectId || !byContent()) return;
    searchNote.textContent = tr("Ищу…");
    searchTimer = setTimeout(async () => {
      const controller = new AbortController();
      searchRequest = controller;
      try {
        const data = await api('POST', '/api/search', { q, project_id: projectId, limit: 50 }, { signal: controller.signal });
        if (!alive || controller.signal.aborted || project() !== projectId) return;
        matches = new Map(data.items.map(item => [item.id, item]));
        searchNote.textContent = data.more ? tr("Показаны первые 50 результатов. Уточните запрос.") : '';
        paint();
      } catch (err) {
        if (alive && !controller.signal.aborted && project() === projectId) searchNote.textContent = words(err);
      }
    }, 350);
  }

  function schedule(retry = false) {
    clearTimeout(timer);
    timer = null;
    if (alive && document.visibilityState === 'visible' && !document.documentElement.classList.contains('shrouded')) {
      const delay = retry || items.some((item) => item.busy || item.asking) ? LIST_POLL_MS : IDLE_POLL_MS;
      timer = setTimeout(() => reload(true), delay);
    }
  }

  async function reload(passive = false) {
    const mine = ++reading;
    let got;
    try {
      got = (await api('GET', '/api/chats', undefined, { unlock: !passive })).items;
    } catch (err) {
      if (!alive || mine !== reading) return null;
      if (answer !== null) {                         // нарисованный список остаётся — повтор
        schedule(true);
        return null;
      }
      rows.clear();
      list.replaceChildren(el('li', { class: 'error small chat-list-note' }, words(err)));
      schedule();
      return null;
    }
    if (!alive || mine !== reading) return got;
    const text = JSON.stringify(got);
    if (text !== answer) {
      answer = text;
      items = got;
      paint();
    }
    loaded(items);
    schedule();
    return items;
  }

  const onDraft = (event) => {
    if (event.detail?.store === CHAT_DRAFTS) paintMarks(event.detail.id);
  };
  const onVisible = () => {
    clearTimeout(timer);
    timer = null;
    if (document.visibilityState === 'visible' && !document.documentElement.classList.contains('shrouded')) reload(true);
  };
  document.addEventListener('studio-dialog-draft', onDraft);
  document.addEventListener('visibilitychange', onVisible);
  search.addEventListener('input', query);

  return {
    heading, searchRow, searchNote,
    resetSearch() {
      search.value = '';
      query();
    },
    reload,
    paint,
    activity,
    seen(chat, waiting = false) {
      watch(chat && waiting ? chat.id : null);
      if (!chat || document.visibilityState !== 'visible') return;
      const updated = Number(chat.updated) || 0;
      if (looked.get(chat.id) === updated) return;
      looked.set(chat.id, updated);
      markSeen(chat.id);
      paintMarks(chat.id);
    },
    unmount() {
      alive = false;
      clearTimeout(timer);
      clearTimeout(searchTimer);
      searchRequest?.abort();
      watch(null);
      document.removeEventListener('studio-dialog-draft', onDraft);
      document.removeEventListener('visibilitychange', onVisible);
    },
  };
}
