import { api } from './api.js';
import { cleanerAccessBlock } from './cleaner-access.js';
import { message, tr } from './i18n.js';
import { icon, iconButton } from './icons.js';
import { button, el, field, openDialog, words } from './ui.js';

const BASE = '/api/cleaner/manual/chats';
const MAX_TEXT = 500000;
const WORKING = new Set(['queued', 'running']);
const CHAT_ID = /^[0-9a-f]{32}$/;
let stop;

export function unmount() {
  stop?.();
  stop = null;
}

function markedText(value, marks, className = 'manual-cleaner-text', makeMark = (mark, fragment) =>
  el('mark', { class: 'manual-cleaner-mark', 'data-type': mark.type, 'data-kind': mark.kind,
    title: mark.kind ? message(mark.title) : mark.title }, fragment)) {
  const attrs = { class: className };
  if (!marks?.length) return el('pre', attrs, value);
  const text = el('pre', attrs);
  const letters = Array.from(value);
  let start = 0;
  for (const mark of marks) {
    if (mark.start < start || mark.end <= mark.start || mark.end > letters.length) continue;
    text.append(letters.slice(start, mark.start).join(''));
    const fragment = letters.slice(mark.start, mark.end).join('');
    text.append(makeMark(mark, fragment));
    start = mark.end;
  }
  text.append(letters.slice(start).join(''));
  return text;
}

function source(item, selectFragment) {
  return markedText(item.text, item.replacements, 'manual-cleaner-source', (mark, fragment) =>
    button(fragment, { class: 'manual-cleaner-mark', 'data-type': mark.type, title: mark.replacement },
      () => selectFragment(item.id, fragment)));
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

function columnPreference(key, both) {
  try {
    if (both === undefined) return localStorage.getItem(key) === 'both';
    if (both) localStorage.setItem(key, 'both');
    else localStorage.removeItem(key);
  } catch {
    // The layout still changes for the open dialog.
  }
}

export function mount(host, ctx) {
  const { id, navigate, me } = ctx;
  const signal = new AbortController();
  let timer;
  stop = () => { signal.abort(); clearTimeout(timer); };
  document.addEventListener('studio-signed-out', unmount, { signal: signal.signal });
  const request = (method, path, body) => api(method, path + '?unified=1', body, { signal: signal.signal });
  const path = CHAT_ID.test(id) ? `${BASE}/${id}` : null;
  const key = lastKey(me.id);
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
  function headerAction(node, glyph, caption) {
    const name = node.textContent;
    node.title = name;
    node.setAttribute('aria-label', name);
    node.replaceChildren(el('span', { class: 'cleaner-action-name' }, name),
      el('span', { class: 'cleaner-action-short', 'aria-hidden': 'true' }, glyph ? icon(glyph) : caption));
  }
  headerAction(reload, 'refresh');
  const full = el('a', { class: 'btn btn-sm', hidden: true, target: '_blank', rel: 'noopener noreferrer' },
    tr("Открыть полный интерфейс Cleaner"));
  headerAction(full, null, 'Cleaner');
  actions.append(reload, full);
  const mobile = matchMedia('(max-width: 760px)');
  const columnsKey = `studio:cleaner:columns:${me.id}`;
  let bothColumns = columnPreference(columnsKey) ?? false;
  let column = 'original';
  const originalLabel = tr("Оригинал");
  const cleanedLabel = tr("Очищенный текст");
  const original = button(originalLabel, { class: 'btn btn-sm' }, () => showColumns('original', false));
  const cleaned = button(cleanedLabel, { class: 'btn btn-sm' }, () => showColumns('cleaned', false));
  const picker = el('div', { class: 'manual-cleaner-column-picker', role: 'group',
    'aria-label': tr("Столбец диалога") }, original, cleaned);
  const layout = button(tr("Два столбца"), { class: 'btn btn-sm' }, () => {
    showColumns(column, !bothColumns);
    columnPreference(columnsKey, bothColumns);
  });
  const columnBar = el('div', { class: 'manual-cleaner-column-bar', hidden: true }, picker, layout);
  const header = el('div', { class: 'manual-cleaner-header' },
    el('header', { class: 'head' }, toggle, el('h1', {}, tr("Очистка"))), actions, columnBar);
  const main = el('section', { class: 'split-main' }, header, notice, content);
  const wrap = el('div', { class: 'split manual-cleaner' }, aside, backdrop, main);
  showColumns(column, bothColumns);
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
  const submissions = [];
  let conversation = null;
  let chatItems = [];
  const chatTitle = el('strong', { class: 'manual-cleaner-title' });
  const open = el('a', { class: 'btn btn-sm', target: '_blank', rel: 'noopener noreferrer' }, tr("Открыть в Cleaner"));
  const headings = el('div', { class: 'manual-cleaner-columns manual-cleaner-headings' },
    el('h2', {}, originalLabel), el('h2', {}, cleanedLabel));
  const feed = el('div', { class: 'manual-cleaner-history', role: 'region', tabindex: 0,
    'aria-label': tr("История диалога") });
  const transferBox = el('div', { class: 'manual-cleaner-transfer' });
  const promptOptions = el('div', { class: 'manual-cleaner-editor-options' });
  const replyOptions = el('div', { class: 'manual-cleaner-editor-options' });
  const editors = el('footer', { class: 'manual-cleaner-columns manual-cleaner-editors' },
    el('div', {}, submit(tr("Текст запроса"), 'cleaner-manual-prompt', tr("Очистить запрос"), (text) => {
      const { items, transfer } = conversation;
      return request('POST', `${path}/texts`, { text, previous: items.at(-1)?.id ?? null, transfer });
    }), promptOptions),
    el('div', {}, submit(tr("Вставьте ответ с метками"), 'cleaner-manual-reply', tr("Восстановить"),
      (text) => request('POST', `${path}/restore`, { text, transfer: conversation.transfer })), replyOptions));
  search.addEventListener('input', drawList);

  function showColumns(next, both) {
    const headerBottom = header.getBoundingClientRect().bottom;
    const anchor = mobile.matches && main.scrollTop ? [...content.querySelectorAll(
      '.manual-cleaner-pair, .manual-cleaner-editors')].find((row) =>
      row.getBoundingClientRect().bottom > headerBottom) : null;
    const top = anchor?.getBoundingClientRect().top;
    const focusedColumn = document.activeElement?.closest('[data-column]');
    column = next;
    bothColumns = both;
    wrap.dataset.activeColumn = column;
    wrap.classList.toggle('manual-cleaner-both', both);
    original.setAttribute('aria-pressed', String(column === 'original'));
    cleaned.setAttribute('aria-pressed', String(column === 'cleaned'));
    layout.setAttribute('aria-pressed', String(both));
    if (anchor?.getClientRects().length) main.scrollTop += anchor.getBoundingClientRect().top - top;
    if (!both && mobile.matches && focusedColumn && content.contains(focusedColumn) && focusedColumn.dataset.column !== column) {
      (column === 'original' ? original : cleaned).focus({ preventScroll: true });
    }
  }

  let touch;
  let swiped = false;
  content.addEventListener('pointerdown', (event) => {
    swiped = false;
    touch = mobile.matches && !bothColumns && path && event.pointerType === 'touch' && event.isPrimary
      && !event.target.closest('input, textarea, select, [contenteditable]') ? event : null;
  });
  content.addEventListener('pointercancel', () => { touch = null; });
  content.addEventListener('pointerup', (event) => {
    const start = touch;
    touch = null;
    if (!start || start.pointerId !== event.pointerId || !mobile.matches || bothColumns || getSelection()?.isCollapsed === false) return;
    const dx = event.clientX - start.clientX;
    if (Math.abs(dx) < 48 || Math.abs(dx) < Math.abs(event.clientY - start.clientY) * 1.5) return;
    const next = dx < 0 ? 'cleaned' : 'original';
    if (next !== column) {
      swiped = true;
      showColumns(next, false);
    }
  });
  content.addEventListener('click', (event) => {
    if (!swiped || !event.detail) return;
    event.preventDefault();
    event.stopPropagation();
  }, true);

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

  async function run(action, reload = true, failed = (err) => tell(words(err), true)) {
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
      await failed(err);
    } finally {
      busy = false;
      wrap.removeAttribute('aria-busy');
      sendNext();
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
    const links = chatItems.filter((item) => (item.title || '').toLocaleLowerCase().includes(needle)).map(chatLink);
    list.replaceChildren(...links);
    if (!links.length) list.append(el('p', { class: 'muted small' }, tr("Диалогов пока нет")));
  }

  async function loadList() {
    const data = await request('GET', BASE);
    if (signal.signal.aborted) return;
    create.disabled = !data.configured;
    mobileCreate.disabled = !data.configured;
    full.hidden = !data.workspace_origin;
    if (data.workspace_origin) full.href = data.workspace_origin + '/login/studio';
    else full.removeAttribute('href');
    chatItems = data.items;
    drawList();
    if (!path) {
      const legacyKey = data.workspace_origin && lastKey(me.id, data.workspace_origin);
      const saved = remembered(key) || (legacyKey && remembered(legacyKey));
      if (legacyKey) remembered(legacyKey, null);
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

  function sendNext() {
    if (!busy && submissions.length && !signal.signal.aborted) run(submissions.shift());
  }

  function submit(label, id, caption, action) {
    const area = editor(id, label, '');
    const send = el('button', { class: 'btn btn-accent', type: 'submit', disabled: true }, caption);
    let submitting = false;
    const update = () => { send.disabled = submitting || !area.value.trim(); };
    area.addEventListener('input', update);
    const form = el('form', { class: 'manual-cleaner-form', id: `${id}-form` }, field(label, area), send);
    form.addEventListener('submit', (event) => {
      event.preventDefault();
      const sent = area.value;
      if (submitting || !sent.trim()) return;
      submitting = true;
      update();
      submissions.push(async () => {
        try {
          await action(sent);
          if (area.value === sent) area.value = '';
        } finally {
          submitting = false;
          update();
        }
      });
      sendNext();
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

  function copyVerified(endpoint, body, caption, select) {
    run(async () => {
      const verified = request('POST', `${path}${endpoint}`, body);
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
      const copied = (await clipboard) || await writeText(result.text);
      if (result.transfer && result.transfer !== conversation.transfer) await refresh();
      if (copied) tell(caption);
      else select();
    }, false, async (err) => {
      if (err.status === 409) await refresh().catch(() => {});
      tell(words(err), true);
    });
  }

  function selectText(node) {
    if (!node?.isConnected) return;
    if (node instanceof HTMLTextAreaElement) {
      node.closest('details').open = true;
      node.focus();
      node.select();
    } else {
      const range = document.createRange();
      range.selectNodeContents(node);
      const selection = window.getSelection();
      selection.removeAllRanges();
      selection.addRange(range);
    }
    tell(tr("Текст выделен. Скопируйте его вручную."));
  }

  function copyText(text, node) {
    return button(tr("Копировать"), { class: 'btn btn-sm' }, async () => {
      if (await writeText(text)) tell(tr("Скопировано"));
      else selectText(node);
    });
  }

  function editText(item, label) {
    if (!item.edit_digest) return null;
    return button(tr("Изменить"), { class: 'btn btn-sm' }, () => {
      const area = editor('cleaner-edit-text', label, item.text, 12);
      const error = el('p', { class: 'error', role: 'alert' });
      const save = button(tr("Сохранить"), { class: 'btn btn-accent', disabled: !area.value.trim() }, () => {
        if (busy || !area.value.trim()) return;
        area.disabled = save.disabled = true;
        run(async () => {
          await request('PATCH', `${path}/items/${item.id}`, { text: area.value, digest: item.edit_digest });
          dialog.close();
          await refresh();
        }, false, (err) => {
          if (!dialog.open) { tell(words(err), true); return; }
          error.textContent = words(err);
          area.disabled = save.disabled = false;
        });
      });
      area.addEventListener('input', () => { save.disabled = !area.value.trim(); });
      const dialog = openDialog(host, { id: 'cleaner-edit-dialog', title: label, body: [area, error],
        actions: [save], guard: () => !area.disabled });
      area.focus();
    });
  }

  function showTransfer(preview, transfer) {
    transferBox.replaceChildren();
    if (preview.digest) {
      const full = editor('cleaner-manual-full', tr("Полный текст для копирования"), preview.text, 9);
      full.readOnly = true;
      transferBox.append(button(tr("Скопировать очищенный запрос"), { class: 'btn btn-accent', id: 'cleaner-manual-copy' },
        () => copyVerified('/copy', { digest: preview.digest }, tr("Очищенный запрос скопирован"),
          () => selectText(content.querySelector('#cleaner-manual-full')))), el('details', {},
        el('summary', {}, tr("Полный текст для копирования")), full));
    } else if (preview.stale) {
      transferBox.append(el('p', {}, tr("Правила изменились. Очистите тексты заново.")),
        button(tr("Очистить заново"), { class: 'btn' }, () => run(() => request('POST', `${path}/refresh`))));
    } else if (preview.blocked || preview.leaks) {
      transferBox.append(el('p', { class: 'error' }, tr("Копирование заблокировано. Найдено оригиналов: {0}. Запрещённых фрагментов: {1}.",
        preview.leaks, preview.blocked)));
    } else if (preview.error) {
      transferBox.append(el('p', { class: 'error' }, message(preview.error)));
    } else if (transfer) {
      transferBox.append(el('p', { class: 'muted' }, tr("Скопированный запрос больше недоступен для повторного копирования.")));
    }
  }

  function cell(title, ...children) {
    return el('section', { class: 'manual-cleaner-cell' }, el('h3', {}, title), ...children);
  }

  function cleanedText(item) {
    if (WORKING.has(item.status)) return el('p', { class: 'muted', role: 'status' }, tr("Cleaner обрабатывает текст…"));
    if (item.status === 'failed') return el('p', { class: 'error' }, message(item.error) || tr("Очистка не выполнена"));
    if (item.blocked) return el('p', { class: 'error' }, tr("Выдача очищенного текста заблокирована."));
    if (typeof item.sanitized !== 'string') return null;
    // Cleaner sends types at original offsets and marks at redacted offsets (both in code points).
    const types = new Map();
    let shift = 0;
    for (const mark of item.replacements || []) {
      types.set(mark.start + shift, mark.type);
      shift += Array.from(mark.replacement).length - (mark.end - mark.start);
    }
    const marks = (item.marks || []).map((mark) => ({ ...mark, type: types.get(mark.start) }));
    return markedText(item.sanitized, marks, 'manual-cleaner-text manual-cleaner-sanitized');
  }

  function pair(item, rules) {
    let left;
    let right;
    if (item.role === 'assistant') {
      const label = tr("Восстановленный ответ");
      const restored = markedText(item.text, item.marks);
      const answer = el('div', { class: 'manual-cleaner-answer' }, restored,
        item.unknown ? el('p', { class: 'muted small' }, tr("Неизвестных меток: {0}", item.unknown)) : null,
        el('div', { class: 'row' }, editText(item, label), copyText(item.text, restored)));
      const status = WORKING.has(item.status) || item.status === 'failed';
      left = cell(label, status ? cleanedText(item) : answer);
      if (!status && typeof item.raw === 'string') {
        const raw = markedText(item.raw, item.raw_marks);
        right = cell(tr("Ответ внешней модели"), raw, el('div', { class: 'row' },
          editText(item, label), copyText(item.raw, raw)));
      }
    } else {
      const label = tr("Исходный текст");
      const input = rules ? source(item, rules.select) : el('pre', { class: 'manual-cleaner-source' }, item.text);
      left = cell(label, input, el('div', { class: 'row' }, editText(item, label),
        item.text ? copyText(item.text, input) : null));
      const review = el('div', { class: 'row' });
      const controls = el('div', { class: 'row' }, editText(item, label));
      if (item.review_digest) {
        controls.append(button(tr("Копировать"), { class: 'btn btn-sm' }, () =>
          copyVerified(`/items/${item.id}/copy`, { digest: item.review_digest, transfer: conversation.transfer }, tr("Скопировано"),
            () => selectText(content.querySelector(`[data-item="${item.id}"] .manual-cleaner-sanitized`)))));
        review.append(el('span', { class: 'muted small' },
          item.readiness === 'reviewed' ? tr("Проверено") : tr("Требуется проверка")));
        if (item.readiness !== 'reviewed') {
          review.append(button(tr("Отметить проверенным"), { class: 'btn btn-sm' }, () => run(() =>
            request('POST', `${path}/items/${item.id}/reviewed`, { digest: item.review_digest }))));
        }
      }
      right = cell(tr("После очистки"), cleanedText(item), controls.childElementCount ? controls : null,
        review.childElementCount ? review : null);
    }
    left.dataset.column = 'original';
    if (right) right.dataset.column = 'cleaned';
    return el('article', { class: 'manual-cleaner-columns manual-cleaner-pair', 'data-item': item.id }, left, right);
  }

  function draw() {
    const { items, preview, transfer } = conversation;
    const last = items.at(-1);
    const failed = last?.role === 'user' && last.status === 'failed';
    const readyInputs = items.filter((item) => item.role === 'user' && item.status === 'done');
    const rules = readyInputs.length ? editReplacements(readyInputs) : null;
    const scroll = feed.scrollTop;
    const atEnd = feed.scrollHeight - feed.clientHeight - scroll < 24;
    const newRow = last?.id !== feed.lastElementChild?.dataset.item;
    feed.replaceChildren(...items.map((item) => pair(item, rules)));
    promptOptions.replaceChildren();
    if (rules) promptOptions.append(rules.details);
    if (failed) promptOptions.append(button(tr("Повторить очистку"), { class: 'btn btn-sm' },
      () => run(() => request('POST', `${path}/refresh`))));
    replyOptions.replaceChildren();
    if (transfer) replyOptions.append(button(tr("Отменить перенос"), { class: 'btn btn-sm' },
      () => run(() => request('DELETE', `${path}/transfer/${transfer}`))));

    const remove = button(tr("Удалить диалог"), { class: 'btn btn-sm btn-danger' }, () => {
      const confirm = button(tr("Удалить"), { class: 'btn btn-danger' }, () => run(async () => {
        await request('DELETE', path);
        remembered(key, null);
        dialog.close();
        navigate('cleaner');
      }, false));
      const dialog = openDialog(host, { id: 'cleaner-delete-dialog', title: tr("Удалить диалог очистки?"), actions: [confirm] });
    });
    headerAction(remove, 'trash');
    actions.replaceChildren(mobileCreate, reload, full, remove);
    chatTitle.textContent = conversation.title;
    open.href = conversation.url;
    columnBar.hidden = false;
    showTransfer(preview, transfer);
    if (!editors.isConnected) content.append(el('div', { class: 'manual-cleaner-transfer' }, chatTitle, open),
      headings, feed, transferBox, editors);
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
