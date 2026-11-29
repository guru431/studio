import { api } from './api.js';
import { cleanerAccessBlock } from './cleaner-access.js';
import { message, tr } from './i18n.js';
import { icon, iconButton } from './icons.js';
import { recordActivity } from './lock.js';
import { button, el, field, openDialog, words } from './ui.js';

const BASE = '/api/cleaner/manual/chats';
const MAX_TEXT = 500000;
const WORKSPACE_TIMEOUT = 4000;
const WORKING = new Set(['queued', 'running']);
const CHAT_ID = /^[0-9a-f]{32}$/;
let stop;
let unavailableWorkspace;

export function unmount() {
  stop?.();
  stop = null;
}

function source(item, selectFragment) {
  const text = el('pre', { class: 'manual-cleaner-source' });
  const letters = Array.from(item.text);
  let start = 0;
  for (const mark of item.replacements) {
    text.append(letters.slice(start, mark.start).join(''));
    const fragment = letters.slice(mark.start, mark.end).join('');
    text.append(button(fragment, { class: 'manual-cleaner-mark', title: mark.replacement },
      () => selectFragment(item.id, fragment)));
    start = mark.end;
  }
  text.append(letters.slice(start).join(''));
  return text;
}

function editor(id, label, value, rows = 5) {
  return el('textarea', { class: 'input', id, 'aria-label': label, rows, maxlength: MAX_TEXT, spellcheck: false }, value);
}

function lastKey(uid, origin = 'manual') {
  return `studio:cleaner:last:${uid}:${origin}`;
}

function remembered(key, id) {
  try {
    if (id === undefined) return sessionStorage.getItem(key);
    if (id) sessionStorage.setItem(key, id);
    else sessionStorage.removeItem(key);
  } catch {
    // Viewing works in browsers with storage disabled.
  }
}

export function mount(host, ctx) {
  if (unavailableWorkspace?.uid === ctx.me.id) {
    mountManual(host, ctx, unavailableWorkspace.origin);
    return;
  }
  const controller = new AbortController();
  const { signal } = controller;
  const status = el('p', { class: 'muted', role: 'status' });
  const actions = el('div', { class: 'row' });
  const panel = el('div', { class: 'page cleaner-workspace-status' },
    el('h1', {}, tr("Очистка")), status, actions);
  const space = el('section', { class: 'cleaner-workspace' }, panel);
  host.append(space);
  let frame;
  let origin;
  let key;
  let timer;
  let version = 0;
  let locked = false;
  let selected = CHAT_ID.test(ctx.id) ? ctx.id : null;
  let initialChat;

  function removeFrame() {
    version++;
    clearTimeout(timer);
    frame?.remove();
    frame = null;
  }
  stop = () => { controller.abort(); removeFrame(); };

  function showError(text) {
    status.textContent = text;
    panel.hidden = false;
    actions.replaceChildren(button(tr("Повторить"), { class: 'btn btn-accent' }, connect));
    if (origin) {
      actions.append(el('a', { class: 'btn', href: origin + '/login/studio', target: '_blank',
        rel: 'noopener noreferrer' }, tr("Открыть в Cleaner")));
    }
  }

  function useManual() {
    if (signal.aborted) return;
    if (origin) unavailableWorkspace = { uid: ctx.me.id, origin };
    unmount();
    space.remove();
    mountManual(host, { ...ctx, id: selected }, origin);
  }

  async function connect() {
    removeFrame();
    const attempt = version;
    panel.hidden = false;
    status.textContent = tr("Подключение к Cleaner…");
    actions.replaceChildren();
    try {
      const data = await api('POST', '/api/cleaner/manual/workspace', undefined, {
        signal: AbortSignal.any([signal, AbortSignal.timeout(10000)]), unlock: false,
      });
      if (signal.aborted || attempt !== version) return;
      if (!data.url) {
        useManual();
        return;
      }
      const url = new URL(data.url);
      origin = url.origin;
      key = lastKey(ctx.me.id, origin);
      initialChat = selected || remembered(key);
      url.hash = new URLSearchParams({ grant: data.grant,
        ...(CHAT_ID.test(initialChat) ? { chat: initialChat } : {}) }).toString();
      frame = el('iframe', { class: 'cleaner-workspace-frame', title: tr("Cleaner"), src: url.href,
        hidden: true, referrerpolicy: 'no-referrer', allow: 'clipboard-write',
        sandbox: 'allow-scripts allow-same-origin allow-forms allow-downloads' });
      space.append(frame);
      timer = setTimeout(useManual, WORKSPACE_TIMEOUT);
    } catch (err) {
      if (!signal.aborted && attempt === version) showError(words(err));
    }
  }

  window.addEventListener('message', (event) => {
    if (!frame || event.source !== frame.contentWindow || event.origin !== origin) return;
    if (event.data?.type === 'cleaner-activity') recordActivity();
    if (event.data?.type === 'cleaner-ready') {
      clearTimeout(timer);
      frame.hidden = false;
      panel.hidden = true;
      if (/^#\/cleaner(?:[/?]|$)/.test(location.hash)) {
        if (CHAT_ID.test(event.data.id)) {
          selected = event.data.id;
          remembered(key, selected);
          history.replaceState(history.state, '', `#/cleaner/${selected}`);
        } else if (initialChat) {
          selected = null;
          remembered(key, null);
          history.replaceState(history.state, '', '#/cleaner');
        }
      }
      initialChat = null;
    }
    if (event.data?.type === 'cleaner-expired' || event.data?.type === 'cleaner-unavailable') {
      useManual();
    }
  }, { signal });
  document.addEventListener('studio-locked', () => {
    locked = true;
    removeFrame();
  }, { signal });
  document.addEventListener('studio-unlocked', () => {
    if (locked) {
      locked = false;
      connect();
    }
  }, { signal });
  document.addEventListener('studio-signed-out', () => stop?.(), { signal });
  connect();
}

function mountManual(host, ctx, workspaceOrigin) {
  const { id, navigate, me } = ctx;
  const signal = new AbortController();
  let timer;
  stop = () => { signal.abort(); clearTimeout(timer); };
  document.addEventListener('studio-signed-out', unmount, { signal: signal.signal });
  const request = (method, path, body) => api(method, path + '?unified=1', body, { signal: signal.signal });
  const path = CHAT_ID.test(id) ? `${BASE}/${id}` : null;
  const key = lastKey(me.id, workspaceOrigin);
  const notice = el('p', { class: 'manual-cleaner-notice', role: 'status', hidden: true });
  const content = el('div', { class: 'manual-cleaner-content' });
  const list = el('nav', { class: 'manual-cleaner-list', 'aria-label': tr("Диалоги очистки") });
  const search = el('input', { class: 'input', type: 'search', placeholder: tr("Поиск по названию"),
    'aria-label': tr("Поиск по названию") });
  const title = el('input', { class: 'input', maxlength: 200, placeholder: tr("Название (необязательно)"),
    'aria-label': tr("Название нового чата") });
  const newChat = () => run(async () => navigate(`cleaner/${(await request('POST', BASE, { title: title.value })).id}`), false);
  const create = el('button', { type: 'button', class: 'btn btn-accent', disabled: true, id: 'cleaner-manual-new' },
    icon('plus'), tr("Новый диалог"));
  const mobileCreate = iconButton('plus', tr("Новый диалог"),
    { class: 'icon-btn split-toggle', disabled: true, id: 'cleaner-manual-new-mobile' });
  create.addEventListener('click', newChat);
  mobileCreate.addEventListener('click', newChat);
  const settings = button(tr("Настройки Cleaner"), { class: 'btn', id: 'cleaner-manual-settings' }, () => {
    panel(false, wrap.classList.contains('panel-open'));
    openDialog(host, { id: 'cleaner-settings-dialog', title: tr("Настройки Cleaner"), cancelText: tr("Закрыть"),
      body: [cleanerAccessBlock({ embedded: true, onSaved: () => run(loadList, false) })] });
  });
  const toggle = iconButton('list', tr("Диалоги очистки"), { class: 'icon-btn split-toggle',
    'aria-controls': 'cleaner-manual-sidebar', 'aria-expanded': 'false' });
  const closePanel = iconButton('x', tr("Закрыть"), { class: 'icon-btn split-toggle' });
  const aside = el('aside', { class: 'split-aside manual-cleaner-sidebar', id: 'cleaner-manual-sidebar' },
    el('div', { class: 'manual-cleaner-sidebar-head' }, el('h2', {}, tr("Диалоги")), closePanel),
    title, create, search, list, settings);
  const backdrop = el('div', { class: 'split-backdrop', hidden: true });
  const actions = el('div', { class: 'row manual-cleaner-actions' }, mobileCreate);
  const reload = button(tr("Обновить"), { class: 'btn btn-sm' }, () => run(async () => {
    await Promise.all([loadList(), path && refresh()]);
  }, false));
  const retry = workspaceOrigin ? button(tr("Открыть полный интерфейс Cleaner"), { class: 'btn btn-sm' }, () => {
    if (busy) return;
    unavailableWorkspace = null;
    unmount();
    wrap.remove();
    mount(host, ctx);
  }) : null;
  actions.append(reload);
  if (retry) actions.append(retry);
  const header = el('div', { class: 'manual-cleaner-header' },
    el('header', { class: 'head' }, toggle, el('h1', {}, tr("Очистка"))), actions);
  const wrap = el('div', { class: 'split manual-cleaner' }, aside, backdrop, el('section', { class: 'split-main' },
    header, notice, content));
  host.append(wrap);
  toggle.addEventListener('click', () => panel(!wrap.classList.contains('panel-open')));
  closePanel.addEventListener('click', () => panel(false, true));
  backdrop.addEventListener('click', () => panel(false, true));
  wrap.addEventListener('keydown', (event) => {
    if (event.key === 'Escape' && wrap.classList.contains('panel-open')) {
      event.preventDefault();
      panel(false, true);
    }
  });
  let busy = false;
  let draft = '';
  let answer = '';
  let conversation = null;
  let chatItems = [];
  search.addEventListener('input', drawList);

  function panel(open, focus = false) {
    wrap.classList.toggle('panel-open', open);
    backdrop.hidden = !open;
    toggle.setAttribute('aria-expanded', String(open));
    if (open) closePanel.focus();
    else if (focus) toggle.focus();
  }

  function tell(text, error = false) {
    notice.textContent = text;
    notice.hidden = !text;
    notice.classList.toggle('error', !!error);
  }

  async function run(action, reload = true) {
    if (busy || signal.signal.aborted) return;
    busy = true;
    wrap.setAttribute('aria-busy', 'true');
    tell('');
    try {
      await action();
      if (reload) await refresh();
    } catch (err) {
      if (signal.signal.aborted) return;
      if (path && reload && err.status === 409) await refresh().catch(() => {});
      tell(words(err), true);
    } finally {
      busy = false;
      wrap.removeAttribute('aria-busy');
    }
  }

  function chatLink(item) {
    const label = item.title || tr("Диалог");
    const current = item.id === id;
    const link = el('a', { href: `#/cleaner/${encodeURIComponent(item.id)}`,
      'aria-current': current ? 'page' : null, title: label }, icon('chat'), el('span', {}, label));
    link.addEventListener('click', () => panel(false, current && wrap.classList.contains('panel-open')));
    return link;
  }

  function drawList() {
    const needle = search.value.trim().toLocaleLowerCase();
    const links = chatItems.filter((item) => item.title.toLocaleLowerCase().includes(needle)).map(chatLink);
    list.replaceChildren(...links);
    if (!links.length) list.append(el('p', { class: 'muted small' }, tr("Диалогов пока нет")));
  }

  async function loadList() {
    const data = await request('GET', BASE);
    if (signal.signal.aborted) return;
    create.disabled = !data.configured;
    mobileCreate.disabled = !data.configured;
    chatItems = data.items;
    drawList();
    if (!path) {
      const saved = remembered(key);
      if (saved && chatItems.some((item) => item.id === saved)) {
        navigate(`cleaner/${saved}`);
        return;
      }
      const message = data.automatic ? tr("Администратору нужно разрешить адрес Cleaner в Studio.")
        : tr("Подключите личный ключ Cleaner, чтобы очищать запросы и восстанавливать ответы.");
      content.replaceChildren(el('p', { class: 'muted' }, data.configured
        ? tr("Начните новый диалог или откройте предыдущий.") : message));
    }
  }

  async function refresh() {
    if (signal.signal.aborted) return;
    clearTimeout(timer);
    conversation = await request('GET', path);
    if (signal.signal.aborted) return;
    remembered(key, id);
    draw();
    if (conversation.items.some((item) => WORKING.has(item.status))) timer = setTimeout(poll, 900);
  }

  function poll() {
    if (busy) timer = setTimeout(poll, 900);
    else run(refresh, false);
  }

  function submit(label, id, value, saveDraft, action, caption, disabled) {
    const area = editor(id, label, value);
    area.disabled = disabled;
    const send = el('button', { class: 'btn btn-accent', type: 'submit', disabled: disabled || !value.trim() }, caption);
    area.addEventListener('input', () => { saveDraft(area.value); send.disabled = disabled || !area.value.trim(); });
    const form = el('form', { class: 'manual-cleaner-form', id: `${id}-form` }, field(label, area), send);
    form.addEventListener('submit', (event) => {
      event.preventDefault();
      if (disabled || !area.value.trim()) return;
      run(async () => {
        await action(area.value);
        saveDraft('');
      });
    });
    return form;
  }

  function editReplacements(items) {
    const details = el('details', { class: 'manual-cleaner-rules' }, el('summary', {}, tr("Исправить замены")));
    const selection = el('select', { class: 'input', 'aria-label': tr("Текст запроса") },
      ...items.map((item, index) => el('option', { value: item.id }, tr("Текст {0}", index + 1))));
    selection.value = items.at(-1).id;
    const value = el('input', { class: 'input', maxlength: 2000, autocomplete: 'off',
      'aria-label': tr("Фрагмент текста") });
    const save = (action) => run(async () => {
      if (!value.value.trim()) { value.focus(); throw new Error(tr("Введите фрагмент текста")); }
      await request('POST', `${path}/rules`, { action, value: value.value, item_id: selection.value });
    });
    details.append(el('div', { class: 'manual-cleaner-form' }, selection, field(tr("Фрагмент текста"), value),
      el('div', { class: 'row' }, button(tr("Скрыть фрагмент"), { class: 'btn' }, () => save('mask')),
        button(tr("Снять замену"), { class: 'btn' }, () => save('unmask')))));
    return { details, select(itemId, fragment) {
      details.open = true;
      selection.value = itemId;
      value.value = fragment;
      value.focus();
    } };
  }

  function copyRequest(preview) {
    run(async () => {
      const verified = request('POST', `${path}/copy`, { digest: preview.digest });
      let clipboard;
      if (globalThis.ClipboardItem && navigator.clipboard?.write) {
        try {
          const text = verified.then((result) => new Blob([result.text], { type: 'text/plain' }));
          text.catch(() => {});
          clipboard = navigator.clipboard.write([new ClipboardItem({ 'text/plain': text })])
            .then(() => true, () => false);
        } catch {
          // Some browsers only support writeText.
        }
      }
      const result = await verified;
      const copied = clipboard ? await clipboard : await writeText(result.text);
      await refresh();
      if (copied) tell(tr("Очищенный запрос скопирован"));
      else {
        const full = content.querySelector('#cleaner-manual-full');
        if (full) {
          full.closest('details').open = true;
          full.select();
          tell(tr("Текст выделен. Скопируйте его вручную."));
        }
      }
    }, false);
  }

  function output(preview, transfer) {
    const box = el('div', { class: 'manual-cleaner-transfer' });
    if (preview.digest) {
      const full = editor('cleaner-manual-full', tr("Полный текст для копирования"), preview.text, 9);
      full.readOnly = true;
      box.append(button(tr("Скопировать очищенный запрос"), { class: 'btn btn-accent', id: 'cleaner-manual-copy' },
        () => copyRequest(preview)), el('details', {},
        el('summary', {}, tr("Полный текст для копирования")), full));
    } else if (preview.stale) {
      box.append(el('p', {}, tr("Правила изменились. Очистите тексты заново.")),
        button(tr("Очистить заново"), { class: 'btn' }, () => run(() => request('POST', `${path}/refresh`))));
    } else if (preview.blocked || preview.leaks) {
      box.append(el('p', { class: 'error' }, tr("Копирование заблокировано. Найдено оригиналов: {0}. Запрещённых фрагментов: {1}.",
        preview.leaks, preview.blocked)));
    } else if (preview.error) {
      box.append(el('p', { class: 'error' }, message(preview.error)));
    } else if (transfer) {
      box.append(el('p', { class: 'muted' }, tr("Скопированный запрос больше недоступен для повторного копирования.")));
    }
    return box;
  }

  function cell(title, ...children) {
    return el('section', { class: 'manual-cleaner-cell' }, el('h3', {}, title), ...children);
  }

  function cleanedText(item) {
    if (WORKING.has(item.status)) return el('p', { class: 'muted', role: 'status' }, tr("Cleaner обрабатывает текст…"));
    if (item.status === 'failed') return el('p', { class: 'error' }, message(item.error) || tr("Очистка не выполнена"));
    if (item.blocked) return el('p', { class: 'error' }, tr("Выдача очищенного текста заблокирована."));
    if (typeof item.sanitized !== 'string') return null;
    const text = el('pre', { class: 'manual-cleaner-text manual-cleaner-sanitized' });
    const letters = Array.from(item.sanitized);
    let start = 0;
    for (const mark of item.marks || []) {
      text.append(letters.slice(start, mark.start).join(''),
        el('mark', { class: 'manual-cleaner-mark', title: mark.title }, letters.slice(mark.start, mark.end).join('')));
      start = mark.end;
    }
    text.append(letters.slice(start).join(''));
    return text;
  }

  function pair(item, rules) {
    let left;
    let right;
    if (item.role === 'assistant') {
      const label = tr("Восстановленный ответ");
      const restored = editor(`cleaner-answer-${item.id}`, label, item.text || '', 3);
      restored.readOnly = true;
      const answer = el('div', { class: 'manual-cleaner-answer' }, restored,
        item.unknown ? el('p', { class: 'muted small' }, tr("Неизвестных меток: {0}", item.unknown)) : null,
        button(tr("Копировать ответ"), { class: 'btn btn-sm' }, async () => {
          if (await writeText(item.text)) tell(tr("Ответ скопирован"));
          else { restored.select(); tell(tr("Текст выделен. Скопируйте его вручную.")); }
        }));
      const status = WORKING.has(item.status) || item.status === 'failed';
      left = cell(label, status ? cleanedText(item) : answer);
      if (!status && typeof item.raw === 'string') {
        right = cell(tr("Ответ внешней модели"), el('pre', { class: 'manual-cleaner-text' }, item.raw));
      }
    } else {
      left = cell(tr("Исходный текст"), rules ? source(item, rules.select)
        : el('pre', { class: 'manual-cleaner-source' }, item.text));
      const review = el('div', { class: 'row' });
      if (item.review_digest) {
        review.append(el('span', { class: 'muted small' },
          item.readiness === 'reviewed' ? tr("Проверено") : tr("Требуется проверка")));
        if (item.readiness !== 'reviewed') {
          review.append(button(tr("Отметить проверенным"), { class: 'btn btn-sm' }, () => run(() =>
            request('POST', `${path}/items/${item.id}/reviewed`, { digest: item.review_digest }))));
        }
      }
      right = cell(tr("После очистки"), cleanedText(item), review);
    }
    return el('article', { class: 'manual-cleaner-columns manual-cleaner-pair', 'data-item': item.id }, left, right);
  }

  function draw() {
    const { items, preview, transfer } = conversation;
    const last = items.at(-1);
    const active = WORKING.has(last?.status);
    const failed = last?.status === 'failed';
    const readyInputs = items.filter((item) => item.role === 'user' && item.status === 'done');
    const rules = readyInputs.length ? editReplacements(readyInputs) : null;
    const previousFeed = content.querySelector('.manual-cleaner-history');
    const scroll = previousFeed?.scrollTop ?? 0;
    const atEnd = !previousFeed || previousFeed.scrollHeight - previousFeed.clientHeight - scroll < 24;
    const newRow = last?.id !== previousFeed?.lastElementChild?.dataset.item;
    const feed = el('div', { class: 'manual-cleaner-history', role: 'region', tabindex: 0,
      'aria-label': tr("История диалога") }, ...items.map((item) => pair(item, rules)));
    const headings = el('div', { class: 'manual-cleaner-columns manual-cleaner-headings' },
      el('h2', {}, tr("Оригинал")), el('h2', {}, tr("Очищенный текст")));
    const editors = el('footer', { class: 'manual-cleaner-columns manual-cleaner-editors' },
      el('div', {},
        submit(tr("Текст запроса"), 'cleaner-manual-prompt', draft, (value) => { draft = value; },
          (text) => request('POST', `${path}/texts`, { text, previous: last?.id ?? null }),
          tr("Очистить запрос"), active || failed || !!transfer),
        rules?.details,
        failed ? button(tr("Повторить очистку"), { class: 'btn btn-sm' },
          () => run(() => request('POST', `${path}/refresh`))) : null),
      el('div', {},
        submit(tr("Вставьте ответ с метками"), 'cleaner-manual-reply', answer, (value) => { answer = value; },
          (text) => request('POST', `${path}/restore`, { text, transfer }), tr("Восстановить"), !transfer),
        transfer ? button(tr("Отменить перенос"), { class: 'btn btn-sm' },
          () => run(() => request('DELETE', `${path}/transfer/${transfer}`)))
          : el('p', { class: 'muted small' }, tr("Скопируйте очищенный запрос для восстановления ответа."))));

    const remove = button(tr("Удалить диалог"), { class: 'btn btn-sm' }, () => {
      const confirm = button(tr("Удалить"), { class: 'btn btn-danger' }, () => run(async () => {
        await request('DELETE', path);
        remembered(key, null);
        dialog.close();
        navigate('cleaner');
      }, false));
      const dialog = openDialog(host, { id: 'cleaner-delete-dialog', title: tr("Удалить диалог очистки?"), actions: [confirm] });
    });
    actions.replaceChildren(mobileCreate, reload, remove);
    if (retry) actions.insertBefore(retry, remove);
    const open = el('a', { class: 'btn btn-sm', href: conversation.url, target: '_blank', rel: 'noopener noreferrer' },
      tr("Открыть в Cleaner"));
    content.replaceChildren(el('div', { class: 'manual-cleaner-transfer' },
      el('strong', { class: 'manual-cleaner-title' }, conversation.title), open), headings, feed, output(preview, transfer), editors);
    feed.scrollTop = atEnd || newRow ? feed.scrollHeight : scroll;
  }

  run(() => Promise.all([loadList(), path && refresh()]), false);
}

async function writeText(text) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    return false;
  }
}
