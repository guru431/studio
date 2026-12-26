import { locale, tr } from './i18n.js';
/* Лента чата Open WebUI и поле ввода (спека 2026-11-22-studio-open-webui-design, «Страница», «Вид чата для страницы»,
 * «Пауза», «Поток на страницу»).
 *
 * chatView(host, { account, chatId, created }) → { account, chat(), event(type, data), retry(), unmount() }:
 * - лента — текущая ветка GET /api/owui/accounts/{id}/chats/{chat}: текст ответа — разметкой (renderMarkdownInto,
 *   DOMPurify), пока ответ идёт — простым текстом; рассуждение — свёрнутым блоком, как в «Чате»; инструменты —
 *   плашками, у плашки с результатом — раскрытие; картинки и файлы — GET …/files/{fid}; неизвестный элемент —
 *   строкой «элемент <тип>»; пауза — карточка owui-pending.js;
 * - поток — события SSE учётки (owui.js зовёт event): `delta` дописывает текст или рассуждение, `item` — плашку
 *   инструмента (куски ответа, которого лента ещё не знает, ждут его), `done` / `pending` / `active` — перечитать чат,
 *   `link up` — после `down`, `relogin` или обрыва потока (`lost` от owui.js): первое `up` чат не читает
 *   (пропущенные куски потока не восстанавливаются: итог — из сохранённого чата), `title` — название,
 *   `queued` — «в очереди»;
 * - поле ввода: модель — picker.js (GET …/models; у открытого чата — модель чата, у нового — `default` и стартовые
 *   подсказки выбранной модели, которые вставляют текст в черновик), вложения —
 *   POST …/files (до FILE_MAX, не больше FILES_MAX; файл, который Open WebUI не обработал, — с предупреждением;
 *   убранное до отправки вложение удаляется после окончания загрузки),
 *   «Отправить» (новый чат — POST …/chats, затем created(chat); открытый — POST …/messages с parent_id последнего
 *   сообщения), «Остановить» (POST …/stop) — пока в чате идёт ответ; ответ сервера `queued` — «в очереди».
 * Тексты пользователя, ответы модели, названия чатов и слова Open WebUI — только textContent/разметкой, без перевода. */
import { api } from './api.js';
import { shareMenu } from './chat-share.js';
import { chatTitle } from './chat-title.js';
import { findView } from './code-find.js';
import { isSectionLocked } from './section-clear.js';
import { draftStore, OWUI_DRAFTS, owuiDraftKey } from './dialog-drafts.js';
import { fileDrop } from './chat-drop.js';
import { enterSends, fieldBox } from './field.js';
import { icon, iconButton } from './icons.js';
import { renderMarkdownInto } from './markdown.js';
import { paintOwuiPending } from './owui-pending.js';
import { picker } from './picker.js';
import { signal } from './sound.js';
import { answerTools } from './code-answer-tools.js';
import { quoteChip, selectionQuote } from './quote.js';
import { messageMenu } from './message-menu.js';
import { messageNav } from './message-nav.js';
import { statusActions } from './status-bar.js';
import { button, el, openDialog, words } from './ui.js';
import { guardFiles } from './drafts.js';

/** Предел вложения, байт (owui.FILE_MAX) и число вложений сообщения (owui.FILES_MAX). */
const FILE_MAX = 20 * 1024 * 1024;
const FILES_MAX = 10;
const RELOAD_MS = 250;
/** Файл Open WebUI по пути его сервера (как owui_view.FILE_URL): относительный адрес в тексте разметки. */
const OWUI_FILE = /(^|[\s("'<])\/api\/v1\/files\/([A-Za-z0-9_.:-]{1,128})\/content(?:\?[^\s)"'<>]*)?/g;

let localIds = 0;

export function chatView(host, { account, chatId = null, readOnly = false, manage, created = () => {} }) {
  const base = `/api/owui/accounts/${account}`;
  let chat = chatId;
  let meta = null;
  const drafts = draftStore(OWUI_DRAFTS);
  const draftKey = () => owuiDraftKey(account, chat);
  let messages = [];
  let active = false;              // в чате идёт ответ (GET чата, события active/delta, своя отправка)
  let sending = false;
  let picked = false;              // модель выбрана человеком: перечитывание чата её не сбрасывает
  let modelList = [];
  let defaultSuggestions = [];
  let queued = [];                 // сообщения, которые Open WebUI поставил в очередь: { text }
  let attachments = [];            // { name, kind, id?, request?, uploading, removing?, failed, error }
  let gone = false;
  let failed = false;              // чтение чата или моделей не удалось: retry() повторит
  let loaded = !chatId;            // открытый чат прочитан хотя бы раз (до того — без «пока нет сообщений»)
  let loadGen = 0;
  let link = null;                 // последнее `link` учётки: up | down | relogin
  let lost = false;                // поток учётки прерывался: следующее `link up` перечитывает чат
  let reloadTimer = 0;
  let paintFrame = 0;
  const dirty = new Set();         // id сообщений, ждущих перерисовки в следующем кадре
  const rendered = new WeakMap();
  const nodes = new Map();         // id сообщения → узел ленты
  const openThink = new Set();     // id ответов с раскрытым рассуждением
  const openTools = new Set();     // `${id}:${call_id}` раскрытых плашек
  const early = new Map();         // id ответа, которого лента ещё не знает (ответ POST или перечитывание впереди) → куски
  const pendingBoxes = new Map();  // id ответа → узел карточки паузы: перерисовка ленты не теряет выбранное в ней

  /* ---- разметка ---- */
  const title = chatTitle({ prefix: 'owui', heading: 'h2', name: 'owui-feed-title',
    fallback: chat ? '' : tr("Новый чат"), href: (item) => `#/owui/${account}/${encodeURIComponent(item.id)}`,
    rename: (item) => manage.rename(account, item), remove: (item) => manage.remove(account, item),
    pinItem: (item) => manage.pin(account, item), said: (text) => { notice.textContent = text; } });
  const feed = el('div', { class: 'owui-feed-list' });
  const scroller = el('div', { class: 'owui-messages', id: 'owui-messages', tabindex: '-1' }, feed);
  let follow = true;               // вид у последнего сообщения: перерисовка и дорисованная разметка докручивают вниз
  scroller.addEventListener('scroll', () => { follow = nearBottom(); }, { passive: true });
  const notice = el('p', { class: 'error owui-chat-error', id: 'owui-chat-error', 'aria-live': 'polite' });
  const queuedNote = el('p', { class: 'muted small owui-queued', id: 'owui-queued', 'aria-live': 'polite', hidden: true });
  const chips = el('div', { class: 'att-chips', id: 'owui-atts' });
  const input = el('textarea', { id: 'owui-input', rows: '1', placeholder: tr("Напишите сообщение…"), 'aria-label': tr("Сообщение"),
    maxlength: '200000' });
  if (!readOnly) input.value = drafts.saved()[draftKey()]?.text || '';
  input.addEventListener('input', () => {
    if (!isSectionLocked('owui') && !readOnly) drafts.save(draftKey(), input.value.trim() ? input.value : '');
  });
  const file = el('input', { type: 'file', id: 'owui-attach', class: 'sr', multiple: true });
  const clip = el('label', { class: 'icon-btn attach', title: tr("Прикрепить файл") }, icon('clip'),
    el('span', { class: 'sr' }, tr("Прикрепить файл")), file);
  const select = el('select', { id: 'owui-model' });
  const modelPick = picker(host, tr("Модель"), select);
  const send = el('button', { type: 'submit', id: 'owui-send', class: 'btn btn-accent composer-go dialog-send' }, tr("Отправить"));
  const stop = el('button', { type: 'button', id: 'owui-stop', class: 'send composer-go composer-stop', 'aria-label': tr("Остановить"),
    title: tr("Остановить"), hidden: true }, icon('stop'));
  const inputBox = fieldBox(input, { attach: clip, fold: true });
  const form = el('form', { class: 'composer owui-composer', id: 'owui-composer', hidden: readOnly }, chips, inputBox.box, inputBox.error,
    el('div', { class: 'composer-bar' }, el('div', { class: 'composer-opts' }, modelPick.wrap), send, stop));
  const feedHead = el('div', { class: 'owui-feed-head' }, title.label, title.note);
  const findHost = el('div', { class: 'chat-find' });
  const nav = messageNav({ scroller, feed, prefix: 'owui', own: '.owui-msg.user:not(.owui-msg-queued)',
    steps: 'details.owui-tool, details.owui-think', expandLabels: [tr("Развернуть все шаги"), tr("Свернуть все шаги")],
    stuck: () => follow, follow: (on) => { follow = on; } });
  feed.addEventListener('toggle', () => nav.paint(), true);
  const history = el('div', { class: 'chat-history' }, scroller, nav.node);
  const bar = el('div', { class: 'code-status-bar chat-status-bar', hidden: true });
  const activityText = el('span');
  const activity = el('div', { class: 'code-activity' }, el('span', { class: 'code-activity-dot', 'aria-hidden': 'true' }), activityText);
  const root = el('div', { class: 'owui-chat-view', id: 'owui-feed', 'data-account': String(account) },
    feedHead, findHost, history, queuedNote, notice, bar, form);
  if (!readOnly) fileDrop(form, attach, root);
  host.append(root);
  const find = findView(findHost, { scroller, feed, prefix: 'owui', texts: '.owui-msg.user > .bubble, .owui-msg.assistant .md' });
  // «Поделиться и экспортировать» (owui_share.py): ссылка — снимок ветки, файлы — только именами
  const sharing = shareMenu(root, { id: 'owui-share', content: scroller, failed: (err) => { notice.textContent = words(err); } });
  const filesCount = el('span', { class: 'code-changed-count', 'aria-hidden': 'true' }, '0');
  const filesButton = iconButton('folder', tr("Файлы диалога: {0}", 0), { id: 'owui-files-open',
    'aria-haspopup': 'dialog', hidden: true });
  filesButton.append(filesCount);
  filesButton.addEventListener('click', () => openDialog(root, { id: 'owui-files-dialog', title: tr("Файлы диалога"),
    body: [filesNode(dialogFiles)] }));
  const actions = el('div', { class: 'code-chat-actions' }, sharing.button, title.actions, title.menu, find.button, title.pin, filesButton);
  const toolbar = statusActions(root, bar, activity, actions, el('div', { class: 'code-status-fixed' }), { id: 'owui-status' });
  // «Цитировать» и меню сообщения (quote.js, message-menu.js): цитата — чипом над полем, при отправке — в начало поля
  const quote = quoteChip(form, input, { id: 'owui-quote' });
  const quoteText = (node) => messages.find((m) => m.id === node.dataset.id)?.text || '';
  const selQuote = readOnly ? null   // только чтение: поля нет — и кнопки у выделения
    : selectionQuote(scroller, { texts: '.owui-msg > .bubble, .owui-msg .md', quote: quote.set });
  const msgMenu = messageMenu(scroller, { message: '.owui-msg', text: quoteText, quote: readOnly ? null : quote.set });
  function paintMeta() {
    title.set(meta);
    const path = meta ? `${base}/chats/${encodeURIComponent(meta.id)}` : null;
    bar.hidden = sharing.button.hidden = find.button.hidden = !meta;
    sharing.set(path ? { share: `${path}/share`, export: `${path}/export`, title: title.node.textContent, kind: 'owui' } : null);
  }

  function metadata(item) {
    if (!meta) return;
    meta = { ...meta, ...item };
    paintMeta();
    scheduleReload();          // обновляем метаданные и ленту после ответа сервера
  }
  if (readOnly) root.append(stop);

  /* ---- лента ---- */

  const fileUrl = (id) => `${base}/files/${encodeURIComponent(id)}`;
  let dialogFiles = [];

  function filesNode(files) {
    if (!Array.isArray(files) || !files.length) return null;
    return el('div', { class: 'msg-files' }, ...files.map((f) => {
      if (f.kind === 'image') {
        return el('a', { class: 'msg-file msg-file-image', href: fileUrl(f.id), target: '_blank', rel: 'noopener noreferrer',
          title: f.name || '' }, el('img', { src: fileUrl(f.id), alt: f.name || tr("Картинка"), loading: 'lazy' }));
      }
      return el('a', { class: 'msg-file msg-file-link', href: fileUrl(f.id), download: f.name || '' }, icon('file'),
        el('span', { class: 'att-name' }, f.name || tr("Файл")));
    }));
  }

  function thinkNode(m) {
    const r = m.reasoning;
    if (!r || !r.text) return null;
    const running = !m.done && !m.pending && !m.text;
    const summary = running ? tr("Думает…")
      : Number.isFinite(r.seconds) ? tr("💭 Рассуждала {0} с", Math.max(1, Math.round(r.seconds))) : tr("💭 Рассуждение");
    const details = el('details', { class: 'think owui-think' }, el('summary', {}, summary),
      el('div', { class: 'think-text' }, r.text));
    details.open = openThink.has(m.id);
    details.addEventListener('toggle', () => (details.open ? openThink.add(m.id) : openThink.delete(m.id)));
    return details;
  }

  const TOOL_WORDS = { completed: tr("готово"), failed: tr("ошибка"), in_progress: tr("выполняется") };

  function toolsNode(m) {
    if (!Array.isArray(m.tools) || !m.tools.length) return null;
    return el('div', { class: 'owui-tools' }, ...m.tools.map((t) => {
      const status = t.status === 'failed' ? 'failed' : t.status === 'completed' || typeof t.result === 'string' ? 'completed' : 'in_progress';
      const head = [el('span', { class: 'owui-tool-name' }, t.name || tr("инструмент")),
        el('span', { class: 'owui-tool-state' }, TOOL_WORDS[status])];
      if (typeof t.result !== 'string') {
        return el('span', { class: 'owui-tool', 'data-status': status },
          status === 'in_progress' ? el('span', { class: 'spin', 'aria-hidden': 'true' }) : null, ...head);
      }
      const key = `${m.id}:${t.call_id}`;
      const details = el('details', { class: 'owui-tool', 'data-status': status }, el('summary', {}, ...head),
        el('pre', { class: 'owui-tool-result' }, t.result || tr("Пустой результат")));
      details.open = openTools.has(key);
      details.addEventListener('toggle', () => (details.open ? openTools.add(key) : openTools.delete(key)));
      return details;
    }));
  }

  function metaText(m) {
    if (m.error !== null && m.error !== undefined) return { text: m.error || tr("Ответ не получен"), error: true };
    if (m.done || m.pending) return null;
    return { text: active ? tr("ответ идёт…") : tr("ответ не закончен"), error: false };
  }

  function build(m) {
    if (m.role === 'user') {
      return el('div', { class: 'msg user owui-msg', 'data-id': m.id }, filesNode(m.files),
        m.text ? el('div', { class: 'bubble' }, m.text) : null);
    }
    const body = el('div', { class: 'msg-body' });
    const previous = m.done && m.text && nodes.get(m.id)?.querySelector('.msg-body > .md');
    const reuse = previous && rendered.get(previous) === m.text;
    const md = reuse ? previous : el('div', { class: 'md' });
    if (m.done && m.text && !reuse) {
      rendered.set(md, m.text);
      renderMarkdownInto(md, ownFiles(m.text), { valid: () => md.isConnected, update: (change) => {
        const stick = follow;            // разметка дорисовывается после render(): вид у конца — докрутить
        change();
        if (stick) scroller.scrollTop = scroller.scrollHeight;
      } });
    } else if (m.text && !reuse) md.append(el('div', { class: 'owui-stream' }, m.text));
    let pending = pendingBoxes.get(m.id);
    if (!pending) {
      pending = el('div', { class: 'msg-pending' });
      pendingBoxes.set(m.id, pending);
    }
    paintOwuiPending(pending, m.pending || null, (decision) => resolve(m.id, decision));
    const meta = metaText(m);
    body.append(...[thinkNode(m), toolsNode(m),
      ...(Array.isArray(m.other) ? m.other : []).map((type) => el('p', { class: 'muted small owui-other' }, tr("элемент {0}", type))),
      md, filesNode(m.files), pending,
      meta ? el('p', { class: `msg-meta${meta.error ? ' error' : ''}` }, meta.text) : null].filter(Boolean));
    // готовый ответ с текстом — модель и «Копировать» (code-answer-tools.js), иначе только модель
    if (m.done && m.text) answerTools(body, { text: m.text, model: m.model });
    else if (m.model) body.append(el('p', { class: 'msg-model muted small' }, m.model));
    return el('div', { class: 'msg assistant owui-msg', 'data-id': m.id }, el('span', { class: 'mark', 'aria-hidden': 'true' }), body);
  }

  function nearBottom() {
    return scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < 80;
  }

  /** Файлы Open WebUI в тексте ответа (`/api/v1/files/<id>/content` — путь его сервера) — через сервер Студии, полным
   *  адресом своего сайта: относительный путь markdown.js счёл бы путём файла компьютера и убрал бы ссылку. */
  const ownFiles = (text) => text.replace(OWUI_FILE, (_, before, id) => `${before}${location.origin}${fileUrl(id)}`);

  function renderWelcome() {
    const items = chat || readOnly ? [] : modelList.find((m) => m.id === select.value)?.suggestions ?? defaultSuggestions;
    if (!items.length) {
      feed.append(el('p', { class: 'muted owui-feed-empty' }, chat ? tr("В чате пока нет сообщений") : tr("Новый чат: напишите первое сообщение")));
      return;
    }
    const cards = items.map((item) => {
      const card = el('button', { type: 'button', class: 'btn owui-suggestion' }, el('span', {}, item.title),
        item.description ? el('span', { class: 'muted small' }, item.description) : null);
      card.addEventListener('click', () => {
        if (sending) return;
        input.value = input.value.trim() ? `${input.value.trimEnd()}\n\n${item.text}` : item.text;
        input.dispatchEvent(new Event('input', { bubbles: true }));
        input.focus({ preventScroll: true });
        input.setSelectionRange(input.value.length, input.value.length);
      });
      return card;
    });
    feed.append(el('div', { id: 'owui-suggestions', class: 'owui-suggestions', role: 'group', 'aria-label': tr("Подсказки") }, ...cards));
  }

  function render() {
    const stick = follow;
    const visible = new Set(messages.map(m => m.id));
    for (const id of nodes.keys()) if (!visible.has(id)) nodes.delete(id);
    for (const id of pendingBoxes.keys()) if (!visible.has(id)) pendingBoxes.delete(id);
    feed.replaceChildren(...messages.map((m) => {
      const node = build(m);
      nodes.set(m.id, node);
      return node;
    }), ...queued.map((q) => el('div', { class: 'msg user owui-msg owui-msg-queued' },
      el('div', { class: 'bubble' }, q.text), el('span', { class: 'muted small owui-queued-mark' }, tr("в очереди")))));
    if (loaded && !messages.length && !queued.length) renderWelcome();
    queuedNote.hidden = !queued.length;
    queuedNote.textContent = queued.length ? tr("Сообщение в очереди: Open WebUI отправит его после текущего ответа") : '';
    dialogFiles = [...new Map(messages.flatMap((m) => (m.files || []).map((file) => [file.id, file]))).values()];
    const filesLabel = tr("Файлы диалога: {0}", dialogFiles.length);
    filesCount.textContent = String(dialogFiles.length);
    filesButton.title = filesLabel;
    filesButton.setAttribute('aria-label', filesLabel);
    filesButton.hidden = !dialogFiles.length;
    if (stick && chat) scroller.scrollTop = scroller.scrollHeight;
    nav.paint();
    sync();
  }

  /** Перерисовать одно сообщение в следующем кадре (поток: кусок за куском). */
  function repaint(m) {
    dirty.add(m.id);
    if (paintFrame) return;
    paintFrame = requestAnimationFrame(() => {
      paintFrame = 0;
      const stick = nearBottom();
      for (const id of dirty) {
        const m2 = messages.find((x) => x.id === id);
        const old = nodes.get(id);
        if (!m2 || !old) continue;
        const fresh = build(m2);
        old.replaceWith(fresh);
        nodes.set(id, fresh);
      }
      dirty.clear();
      if (stick) scroller.scrollTop = scroller.scrollHeight;
      nav.paint();
    });
  }

  /* ---- чат с сервера ---- */

  /** Сервер ещё не сохранил куски, которые лента уже показала: идущий ответ сохраняет показанное. */
  function merge(fresh) {
    const known = new Map(messages.map((m) => [m.id, m]));
    return fresh.map((m) => {
      const old = known.get(m.id);
      if (!old || m.done || old.role !== 'assistant') return m;
      const text = (old.text || '').length > (m.text || '').length ? old.text : m.text;
      const reasoning = (old.reasoning?.text || '').length > (m.reasoning?.text || '').length ? old.reasoning : m.reasoning;
      const tools = (old.tools || []).length > (m.tools || []).length ? old.tools : m.tools;
      return { ...m, text, reasoning, tools };
    });
  }

  async function load() {
    if (!chat) return;
    const mine = ++loadGen;
    const requestedMeta = meta;
    try {
      const data = await api('GET', `${base}/chats/${encodeURIComponent(chat)}`);
      if (gone || mine !== loadGen) return;
      loaded = true;
      const before = new Set(messages.filter((m) => m.role === 'user').map((m) => m.id));
      messages = merge(Array.isArray(data.messages) ? data.messages : []);
      active = data.active === true;
      // очередь: сообщение, появившееся в ветке, больше не ждёт
      const arrived = messages.filter((m) => m.role === 'user' && !before.has(m.id)).map((m) => m.text);
      queued = queued.filter((q) => {
        const at = arrived.indexOf(q.text);
        if (at < 0) return true;
        arrived.splice(at, 1);
        return false;
      });
      // Пока шёл GET, событие chat:title или правка в списке могли заменить заголовок.
      const currentTitle = meta !== requestedMeta ? meta?.title : data.title;
      meta = { id: chat, title: currentTitle || tr("Без названия"), updated: data.updated, pinned: data.pinned };
      paintMeta();
      chatModel = Array.isArray(data.models) && typeof data.models[0] === 'string' ? data.models[0] : null;
      chooseModel();
      notice.textContent = '';
      render();
      drainEarly(true);
    } catch (err) {
      if (gone || mine !== loadGen) return;
      failed = true;
      notice.textContent = words(err);
    }
  }

  function scheduleReload() {
    clearTimeout(reloadTimer);
    reloadTimer = setTimeout(load, RELOAD_MS);
  }

  /* ---- модели ---- */

  let chatModel = null;            // модель открытого чата (GET чата): умолчание поля, если она есть в списке

  /** Модель поля, пока человек не выбрал свою: модель чата, иначе `default` списка. */
  function chooseModel() {
    if (picked || !select.options.length) return;
    const ids = [...select.options].map((o) => o.value);
    select.value = chatModel && ids.includes(chatModel) ? chatModel : select.dataset.fallback || ids[0];
    modelPick.sync();
    sync();
  }

  async function loadModels() {
    try {
      const query = chat || readOnly ? '' : `?${new URLSearchParams({ suggestions_lang: locale() })}`;
      const data = await api('GET', `${base}/models${query}`);
      if (gone) return;
      modelList = Array.isArray(data.models) ? data.models : [];
      defaultSuggestions = Array.isArray(data.suggestions) ? data.suggestions : [];
      select.replaceChildren(...modelList.map((m) => el('option', { value: m.id }, m.name || m.id)));
      select.dataset.fallback = data.default || modelList[0]?.id || '';
      chooseModel();
      modelPick.sync();
      if (chat) sync();
      else render();
    } catch (err) {
      if (gone) return;
      failed = true;
      notice.textContent = words(err);
    }
  }

  /** Чат или модели не прочитались (нет связи, нужен вход заново) — прочитать снова. */
  function retry() {
    if (!failed || gone) return;
    failed = false;
    notice.textContent = '';
    if (!select.options.length) loadModels();
    load();
  }

  select.addEventListener('change', () => {
    picked = true;
    if (!chat) {
      render();
      scroller.scrollTop = 0;
    }
  });

  /* ---- вложения ---- */

  async function discard(item, unlock = false) {
    await item.request;             // id известен только после завершения загрузки
    if (!item.id) return;
    try {
      await api('DELETE', fileUrl(item.id), undefined, { keepalive: true, unlock });
    } catch (err) {
      if (err?.status !== 404) throw err;     // мог уйти в сообщение после обрыва запроса отправки
    }
  }

  async function removeAttachment(item) {
    if (sending || item.removing) return;
    item.removing = true;
    paintChips();
    sync();
    try {
      await discard(item, true);
      attachments = attachments.filter((x) => x !== item);
    } catch (err) {
      if (!gone) notice.textContent = words(err);
    } finally {
      item.removing = false;
      if (!gone) { paintChips(); sync(); }
    }
  }

  function paintChips() {
    chips.replaceChildren(...attachments.map((a) => {
      const state = a.uploading ? tr("загружается…") : a.error ? a.error
        : a.failed ? tr("Open WebUI не обработал файл: модель может его не увидеть") : '';
      const remove = iconButton('x', tr("Убрать вложение"), { class: 'icon-btn owui-att-remove',
        disabled: !!a.removing || sending });
      remove.addEventListener('click', () => removeAttachment(a));
      return el('span', { class: `att-chip owui-att${a.error || a.failed ? ' bad' : ''}`, 'data-state':
        a.uploading ? 'uploading' : a.error ? 'error' : a.failed ? 'failed' : 'ready' },
      icon(a.kind === 'image' ? 'photo' : 'file'), el('span', { class: 'att-name' }, a.name),
      state ? el('span', { class: `att-state${a.error || a.failed ? ' error' : ' muted'}` }, state) : null,
      a.retry ? button(tr("Повторить"), { class: 'btn btn-sm' }, () => {
        if (!attachments.includes(a) || sending) return;
        attachments = attachments.filter(item => item !== a);
        attach([a.retry]);
      }) : null, remove);
    }));
  }

  function attach(list) {
    if (readOnly) return;
    if (sending) return;
    for (const f of list) {
      if (attachments.length >= FILES_MAX) {
        notice.textContent = tr("Не больше {0} вложений в сообщении", FILES_MAX);
        break;
      }
      const item = { name: f.name, kind: (f.type || '').startsWith('image/') ? 'image' : 'file', uploading: false,
        failed: false, error: '' };
      if (f.size > FILE_MAX) item.error = tr("вложение больше 20 МиБ");
      else if (!f.size) item.error = tr("файл пустой");
      else item.uploading = true;
      attachments.push(item);
      if (!item.uploading) continue;
      item.request = api('POST', `${base}/files`, f, { headers: {
        'x-studio-name': encodeURIComponent(f.name), 'content-type': f.type || 'application/octet-stream' } })
        .then((out) => {
          item.id = out.id;
          item.kind = out.kind === 'image' ? 'image' : 'file';
          item.failed = out.failed === true;
        })
        .catch((err) => { item.retry = f; item.error = words(err); })
        .finally(() => {
          item.uploading = false;
          if (!gone) { paintChips(); sync(); }
        });
    }
    paintChips();
    sync();
  }

  file.addEventListener('change', () => {
    attach([...file.files]);
    file.value = '';
  });

  /* ---- отправка, стоп, пауза ---- */

  function sync() {
    const pending = attachments.some((a) => a.uploading || a.removing || !a.id);
    send.disabled = sending || pending || !select.value;
    stop.hidden = !chat || !active;
    activity.dataset.state = active ? 'running' : 'idle';
    activityText.textContent = active ? tr("идёт ответ") : tr("нет активного ответа");
    input.readOnly = sending;
    file.disabled = sending;
  }

  const localUser = (text, files) => ({ id: `local-${++localIds}`, role: 'user', text, files, tools: [], other: [],
    done: true, error: null, pending: null, reasoning: null });
  const placeholder = (id, model) => ({ id, role: 'assistant', model, text: '', reasoning: null, tools: [], files: [],
    other: [], done: false, error: null, pending: null });

  async function submit() {
    if (readOnly || sending) return;
    quote.fold();                    // цитата — в начало поля: дальше обычное поле
    const text = input.value;
    const ready = attachments.filter((a) => a.id);
    if (attachments.some((a) => a.uploading || a.removing || !a.id)) return;
    if (!text.trim() && !ready.length) { input.focus(); return; }
    const model = select.value;
    if (!model) return;
    sending = true;
    notice.textContent = '';
    paintChips();
    sync();
    const files = ready.map((a) => ({ id: a.id, name: a.name, kind: a.kind }));
    const key = draftKey();
    const saved = drafts.saved()[key];
    const clearSent = () => {
      if (saved && drafts.saved()[key] === saved) drafts.save(key, '');
    };
    try {
      if (!chat) {
        const out = await api('POST', `${base}/chats`, { model, text, files: files.map((f) => f.id) });
        clearSent();
        if (gone) return;
        chat = out.chat_id;
        messages = [localUser(text, files), placeholder(out.message_id, model)];
        active = true;
        follow = true;
        meta = { id: chat, title: tr("Новый чат"), pinned: false };
        paintMeta();
        created(chat);
      } else {
        const parent = messages[messages.length - 1]?.id;
        const out = await api('POST', `${base}/chats/${encodeURIComponent(chat)}/messages`,
          { model, text, files: files.map((f) => f.id), parent_id: parent });
        clearSent();
        if (gone) return;
        if (out.queued) queued.push({ text });
        else {
          messages.push(localUser(text, files), placeholder(out.message_id, model));
          active = true;
        }
      }
      input.value = '';
      input.dispatchEvent(new Event('input', { bubbles: true }));
      attachments = [];
      paintChips();
      render();
      drainEarly();
      scroller.scrollTop = scroller.scrollHeight;
      scheduleReload();
    } catch (err) {
      if (!gone) notice.textContent = words(err);
    } finally {
      sending = false;
      if (!gone) { paintChips(); sync(); }
    }
  }

  form.addEventListener('submit', (event) => {
    event.preventDefault();
    submit();
  });
  enterSends(input, () => submit());

  stop.addEventListener('click', async () => {
    if (!chat) return;
    stop.disabled = true;
    try {
      await api('POST', `${base}/chats/${encodeURIComponent(chat)}/stop`);
      if (gone) return;
      active = false;
      render();
      scheduleReload();
    } catch (err) {
      if (!gone) notice.textContent = words(err);
    } finally {
      stop.disabled = false;
    }
  });

  async function resolve(id, decision) {
    if (readOnly) return;
    try {
      await api('POST', `${base}/chats/${encodeURIComponent(chat)}/resolve`, { message_id: id, ...decision });
    } catch (err) {
      // решили в другом окне: перечитанный чат уберёт карточку; та же пауза ещё в ответе — кнопки снова доступны
      if (err?.code === 'resolved') scheduleReload();
      throw err;
    }
    const m = messages.find((x) => x.id === id);
    if (gone || !m) return;
    m.pending = null;
    active = true;
    repaint(m);
    sync();
  }

  /* ---- события SSE учётки ---- */

  /** Кусок потока (`delta`, `item`) — в ответ `m`. */
  function apply(m, type, data) {
    if (type === 'delta') {
      if (typeof data.text !== 'string') return;
      if (data.kind === 'reasoning') m.reasoning = { text: (m.reasoning?.text || '') + data.text, seconds: null };
      else m.text = (m.text || '') + data.text;
      m.done = false;
    } else if (data.tool && typeof data.tool === 'object') {
      const tools = m.tools || (m.tools = []);
      const found = tools.find((t) => t.call_id === data.tool.call_id);
      if (found) found.status = data.tool.status || found.status;
      else tools.push({ call_id: data.tool.call_id, name: data.tool.name, status: data.tool.status, result: null });
    }
    if (!active) { active = true; sync(); }
    repaint(m);
  }

  function hold(id, type, data) {
    const list = early.get(id) || [];
    if (list.length < 2000) list.push([type, data]);
    early.set(id, list);
  }

  /** Куски, пришедшие раньше ответа POST или перечитывания, — в свои ответы; `drop` — забыть оставшиеся. */
  function drainEarly(drop = false) {
    for (const [id, list] of early) {
      const m = messages.find((x) => x.id === id && x.role === 'assistant');
      if (m) for (const [type, data] of list) apply(m, type, data);
      if (m || drop) early.delete(id);
    }
  }

  function event(type, data) {
    if (gone || !data || typeof data !== 'object') return;
    if (type === 'lost') {             // поток учётки прервался (owui.js): куски и события могли пропасть
      lost = true;
      return;
    }
    if (type === 'link') {
      const before = link;
      link = data.state;
      if (data.state === 'up' && chat && (lost || before === 'down' || before === 'relogin')) {
        lost = false;
        scheduleReload();
      }
      return;
    }
    const id = typeof data.message_id === 'string' ? data.message_id : null;
    const piece = type === 'delta' || type === 'item';
    if (piece && !chat && sending && id) { hold(id, type, data); return; }     // новый чат: id чата ещё не пришёл
    if (!chat || data.chat_id !== chat) return;
    const m = id ? messages.find((x) => x.id === id) : null;
    if (piece) {
      if (m && m.role === 'assistant') apply(m, type, data);
      else if (id) {
        hold(id, type, data);
        scheduleReload();
      }
    } else if (type === 'done') {
      if (m) {
        m.done = true;
        m.error = data.error ?? null;
      }
      signal(data.error ? 'error' : 'done', id);
      active = false;
      render();
      scheduleReload();
    } else if (type === 'pending') {
      signal('ask', id);
      scheduleReload();
    } else if (type === 'active') {
      const was = active;
      active = data.active === true;
      if (!active || messages.some((x) => x.pending) || (active && !was && !messages.some((x) => !x.done))) scheduleReload();
      sync();
    } else if (type === 'title' && typeof data.title === 'string') {
      if (meta) {
        meta = { ...meta, title: data.title || tr("Без названия") };
        paintMeta();
      }
    } else if (type === 'queued') {
      queuedNote.hidden = false;
      queuedNote.textContent = tr("Сообщение в очереди: Open WebUI отправит его после текущего ответа");
    }
  }

  /* ---- начало ---- */

  paintMeta();
  render();
  load();
  loadModels();

  const releaseFiles = guardFiles('owui', () => attachments.length);
  return {
    account,
    chat: () => chat,
    hasDraft: () => !readOnly && !!drafts.saved()[draftKey()]?.text,
    metadata,
    event,
    retry,
    unmount() {
      releaseFiles();
      gone = true;
      if (!sending) {
        for (const a of attachments) if (!a.removing) discard(a).catch(() => {});
      }
      clearTimeout(reloadTimer);
      cancelAnimationFrame(paintFrame);
      sharing.unmount();
      title.unmount();
      toolbar.unmount();
      find.unmount();
      nav.unmount();
      selQuote?.unmount();
      msgMenu.unmount();
      modelPick.unmount();
      root.remove();
    },
  };
}
