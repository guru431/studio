/* Объём, экспорт и удаление данных учётки. */
import { locale, message, tr } from './i18n.js';
import { api, loadMe, me, toLogin } from './api.js';
import { dateOnly } from './time.js';
import { button, el, field, openDialog, plural, words } from './ui.js';
import { NAMES, SECTIONS as RAIL_SECTIONS, sectionName, sectionPairs } from './sections-meta.js';
import { filesText, queueText, recordsText, say, sizeText, status } from './settings-fields.js';

/* «Хранилище»: свои файлы по видам (из базы: размер оригиналов, без миниатюр), итог и очередь удаления —
 * «ждут удаления: N (с …)» или «очередь пуста». Квот и автоудаления нет. Панель берёт отсюда же подписи. */
const KIND_NAMES = { image: tr("Картинки"), video: tr("Ролики"), audio: tr("Аудио"), document: tr("Документы и расшифровки"), other: tr("Прочее") };

/* «Выгрузить мою историю»: окно с галочками разделов (все отмечены) → «Подготовить» (POST /api/me/export,
 * токен на час) → ссылка «Скачать: N файлов, X» на ZIP по токену. Ссылка — настоящая <a download> (на iPhone
 * загрузка уйдёт в «Файлы»); нажатие сначала спрашивает GET …/check, затем идёт по ней, как save.js `link`.
 * Отказ — словами в окне. */
const EXPORT_SECTIONS = [...sectionPairs(['chat', 'photo', 'video', 'transcribe', 'speech']), ['voices', tr("Голоса озвучки")],
  ...sectionPairs(['ocr', 'translate']), ['knowledge', tr("Личные базы знаний")],
  ['code', tr("{0}: чаты", NAMES.code)], ['agents', tr("{0}: подключения", NAMES.code)],
  ['security', tr("Журнал безопасности")]];

let exportSections = EXPORT_SECTIONS.map(([key]) => key);

function exportSummary(summary, wiping = false) {
  const rows = EXPORT_SECTIONS.filter(([key]) => !wiping || !['agents', 'security'].includes(key))
    .map(([key, name]) => el('li', {}, `${name} · ${recordsText(summary.counts[key] || 0)} · `,
      summary.selected.includes(key) ? tr("В выбранной выгрузке") : tr("Вне выбранной выгрузки")));
  if (summary.tree) rows[0].append(' · ', tr("Проектов: {0}, папок: {1}, файлов: {2}",
    summary.tree.projects, summary.tree.folders, summary.tree.files));
  rows.push(el('li', {}, tr("Корзина: {0}. Записи исключены из ZIP.", recordsText(summary.trash))));
  if (summary.protected_chats) rows.push(el('li', {},
    tr("Диалоги с защищёнными источниками: {0}. Доступны только сведения о диалоге.", recordsText(summary.protected_chats))));
  if (wiping) rows.push(el('li', {}, tr("Задания «Медиа» и ссылки на файлы удалятся. В ZIP их нет.")));
  return el('ul', {}, ...rows);
}

function exportDialog(host, onSelection = () => {}) {
  const boxes = EXPORT_SECTIONS.map(([key, name]) => el('label', { class: 'check' },
    el('input', { type: 'checkbox', name: 'export-section', value: key, checked: exportSections.includes(key) }), name));
  const fail = el('p', { class: 'error', id: 'export-error', 'aria-live': 'polite' });
  const ready = el('div', { id: 'export-ready', hidden: true });
  const prepare = button(tr("Подготовить"), { class: 'btn btn-accent', id: 'export-prepare' });
  openDialog(host, { id: 'export-dialog', title: tr("Выгрузить мою историю"), cancelText: tr("Закрыть"), actions: [prepare],
    body: [el('p', { class: 'muted small' }, tr("Один ZIP: чаты, промпты, цепочки, расшифровки и файлы, с описанием и списком сумм sha256. Ключей подключений и пароля в нём нет. Ссылка живёт час.")), ...boxes, fail, ready] });
  prepare.addEventListener('click', async () => {
    const sections = boxes.map((b) => b.querySelector('input')).filter((i) => i.checked).map((i) => i.value);
    fail.textContent = '';
    ready.hidden = true;
    if (!sections.length) {
      fail.textContent = tr("Отметьте хотя бы один раздел");
      return;
    }
    prepare.disabled = true;
    try {
      const { id, files, bytes, summary } = await api('POST', '/api/me/export', { sections });
      exportSections = sections;
      onSelection();
      const count = `${files.toLocaleString(locale())} ${plural(files, [tr("файл"), tr("файла"), tr("файлов")])}`;
      const link = el('a', { class: 'btn btn-accent', id: 'export-download', download: '',
        href: `/api/me/export/${encodeURIComponent(id)}` }, tr("Скачать: {0}, {1}", count, sizeText(bytes)));
      link.addEventListener('click', (event) => checkExport(event, id, link));
      ready.replaceChildren(link, ...(summary ? [exportSummary(summary)] : []));
      ready.hidden = false;
    } catch (err) {
      fail.textContent = words(err);
    } finally {
      prepare.disabled = false;
    }
  });

  /* отказ загрузки (другая выгрузка идёт, ссылка истекла или служба перезапускалась, шара пропала) пришёл бы
   * телом JSON в загрузку файла — браузер показал бы сбой; сначала те же проверки сервера, отказ — словами */
  let checked = false;
  async function checkExport(event, id, link) {
    if (checked) return;                             // проверено — этот щелчок (link.click ниже) идёт по ссылке
    event.preventDefault();
    fail.textContent = '';
    try {
      await api('GET', `/api/me/export/${encodeURIComponent(id)}/check`);
    } catch (err) {
      if (err.code === 'gone') {
        ready.hidden = true;
        fail.textContent = tr("Ссылка устарела — нажмите «Подготовить» ещё раз");
      } else fail.textContent = words(err);
      return;
    }
    checked = true;                                  // click() вызывает обработчик синхронно
    link.click();
    checked = false;
  }
}

/** Адрес записи из «Самых тяжёлых»: чат — #/chat/<id>, голос — настройки «Озвучки», прочее — #/<раздел>?id=<id>. */
function heavyHref(item) {
  if (item.kind === 'chats') return `#/chat/${encodeURIComponent(item.id)}`;
  if (item.kind === 'voices') return '#/settings/speech';
  return `#/${item.section}?id=${encodeURIComponent(item.id)}`;
}

export function storageBlock(host) {
  const list = el('dl', { class: 'storage', id: 'storage' });
  const queue = status('storage-queue');
  // корзина (trash.py) и неудачные записи разделов без результата (trash.FAILED): перенос в корзину обратим —
  // без окна подтверждения
  const trashLine = el('p', { id: 'storage-trash', class: 'small' });
  const failedLine = el('p', { id: 'storage-failed', class: 'small' });
  // «Мои файлы» на серверах MCP (my_files.storage): объём личной папки на каждом — не в итоге Студии
  const mcpLine = el('p', { id: 'storage-mcp-files', class: 'small', hidden: true });
  const moveFailed = button(tr("Перенести в корзину"), { class: 'btn btn-sm', id: 'storage-failed-move', hidden: true });
  const heavy = el('ol', { id: 'storage-heaviest', class: 'storage-heaviest' });
  const heavyBox = el('details', { class: 'storage-heavy', hidden: true }, el('summary', {}, tr("Самые тяжёлые записи")), heavy);
  let failedSections = [];

  async function reload() {
    try {
      const { kinds, total, pending, cleaner_pending, cleaner_stalled, heaviest = [], trash = {}, failed = {},
        mcp_files: mcpFiles = [] } = await api('GET', '/api/me/storage');
      mcpLine.replaceChildren(...(mcpFiles.length ? [tr("Мои файлы на серверах MCP: {0}. ",
        mcpFiles.map((s) => `${s.name} — ${sizeText(s.bytes)}`).join(', ')),
      el('a', { href: '#/myfiles', id: 'storage-mcp-files-open' }, tr("Открыть «Мои файлы»"))] : []));
      mcpLine.hidden = !mcpFiles.length;
      const line = (key, name, n) => [el('dt', {}, name),
        el('dd', { 'data-kind': key }, `${filesText(n.files)} · ${sizeText(n.bytes)}`)];
      list.replaceChildren(...kinds.filter((k) => k.files).flatMap((k) => line(k.kind, KIND_NAMES[k.kind] || k.kind, k)),
        ...line('total', tr("Всего"), total));
      say(queue, ...queueText(pending));
      if (cleaner_pending) queue.textContent += tr(" Контекстов Cleaner в очереди удаления: {0}.", cleaner_pending);
      for (const s of cleaner_stalled || []) queue.textContent += tr(" Отложено после неудачи ({0}): {1}.", s.base_url, s.count);
      const trashed = Object.values(trash).reduce((sum, t) => ({ count: sum.count + t.count, bytes: sum.bytes + t.bytes }),
        { count: 0, bytes: 0 });
      trashLine.textContent = (trashed.count
        ? tr("В корзине: {0} · {1} — удалятся через 14 дней после удаления. ", recordsText(trashed.count), sizeText(trashed.bytes))
        : tr("Корзина пуста. ")).trimEnd();
      failedSections = Object.keys(failed);
      failedLine.textContent = failedSections.length
        ? tr("Неудачные без результата: {0}", failedSections.map((s) => `${sectionName(s)} — ${failed[s]}`).join(', ')) : '';
      moveFailed.hidden = !failedSections.length;
      heavy.replaceChildren(...heaviest.map((item) => el('li', { 'data-section': item.section },
        el('a', { href: heavyHref(item) }, item.title), el('span', { class: 'muted small' },
          ` · ${sectionName(item.section)} · ${sizeText(item.bytes)}`))));
      heavyBox.hidden = !heaviest.length;
    } catch (err) {
      say(queue, words(err), 'error');
    }
  }

  moveFailed.addEventListener('click', async () => {
    moveFailed.disabled = true;
    try {
      const { moved } = await api('POST', '/api/me/storage/failed', { sections: failedSections });
      say(queue, tr("В корзину перенесено: {0}", recordsText(moved)), 'ok');
      await reload();
    } catch (err) {
      say(queue, words(err), 'error');
    } finally {
      moveFailed.disabled = false;
    }
  });

  reload();
  return { reload, el: el('section', { class: 'block storage-block' }, el('h2', {}, tr("Хранилище")), list, queue,
    trashLine, mcpLine, el('div', { class: 'row' }, failedLine, moveFailed), heavyBox,
    el('p', { class: 'muted small' }, tr("Счёт — по записям истории, без миниатюр. Удалённые тексты остаются в ночных копиях базы, пока их не вытеснят 7 более новых копий. Снимки перед обновлением схемы хранятся отдельно для отката до удаления администратором.")),
    el('div', { class: 'row' }, button(tr("Выгрузить мою историю"), { class: 'btn', id: 'export-open' },
      () => exportDialog(host)))) };
}

/* Личная память чата (memory.py): выключатель `PATCH /api/me {memory_on}` — пока он выключен, модели не предлагаются
 * memory_save / memory_forget и записи не уходят в системное сообщение; список — `GET /api/memory`, удаление записи
 * и «Очистить всё» — `DELETE /api/memory[/{id}]`. Записи хранятся шифром и видны только владельцу. */
export function memoryBlock(host) {
  const enabled = el('input', { type: 'checkbox', id: 'memory-enabled', checked: !!me?.memory_on });
  const list = el('ul', { class: 'memory-items', id: 'memory-items' });
  const note = status('memory-status');
  const clear = button(tr("Очистить всё"), { class: 'btn btn-danger', id: 'memory-clear', hidden: true });
  async function run(action) {
    try {
      await action();
      await load();
    } catch (err) {
      say(note, words(err), 'error');
      load().catch(() => {});                      // выключатель и список — как на сервере
    }
  }
  async function load() {
    const { on, items } = await api('GET', '/api/memory');
    enabled.checked = on;
    clear.hidden = !items.length;
    list.replaceChildren(...(items.length ? items.map((item) => el('li', { class: 'memory-item', 'data-id': item.id },
      el('span', { class: 'memory-text' }, message(item.text)), el('span', { class: 'muted small' }, dateOnly(item.created)),
      button(tr("Удалить"), { class: 'btn btn-sm', 'aria-label': tr("Удалить запись памяти") }, () => run(async () => {
        await api('DELETE', `/api/memory/${encodeURIComponent(item.id)}`);
        say(note, tr("Запись удалена"), 'ok');
      })))) : [el('li', { class: 'muted' }, tr("Записей пока нет"))]));
  }
  enabled.addEventListener('change', () => run(async () => {
    enabled.disabled = true;
    try {
      const fresh = await api('PATCH', '/api/me', { memory_on: enabled.checked });
      if (me) me.memory_on = fresh.memory_on;
      say(note, fresh.memory_on ? tr("Память включена") : tr("Память выключена"), 'ok');
    } finally {
      enabled.disabled = false;
    }
  }));
  clear.addEventListener('click', () => {
    const yes = button(tr("Очистить"), { class: 'btn btn-danger solid', id: 'memory-clear-confirm' });
    const dialog = openDialog(host, { id: 'memory-clear-dialog', title: tr("Очистить память?"), actions: [yes],
      body: [el('p', {}, tr("Все записи памяти будут удалены без возможности вернуть."))] });
    yes.addEventListener('click', () => run(async () => {
      yes.disabled = true;
      try { await api('DELETE', '/api/memory'); }
      finally { yes.disabled = false; }
      dialog.close();
      say(note, tr("Память очищена"), 'ok');
    }));
  });
  load().catch((err) => say(note, words(err), 'error'));
  return el('section', { class: 'block', id: 'chat-memory-settings' }, el('h2', {}, tr("Память")),
    el('label', { class: 'check' }, enabled, tr("Память: модель запоминает факты о вас между диалогами")),
    el('p', { class: 'muted small' }, tr("Личная память используется в диалогах «Без проекта». У каждого другого проекта свои записи и переключатель памяти.")),
    list, el('div', { class: 'row' }, clear, note));
}

/** Что уносит «Удалить всю историю» (history._delete_all): записи разделов с историей — имена из реестра разделов —
 * с их файлами, образцы голосов, ссылки «Поделиться», личные базы знаний (общие остаются) и рабочее место «Агентов». */
function wipeWhat() {
  // «Агенты» и «Open WebUI» истории в Studio не держат (`history: false` реестра)
  const sections = RAIL_SECTIONS.filter((s) => s.id === 'media' || s.history !== false || s.eraseRemote).map((s) => `«${s.name}»`).join(', ');
  return tr("Удалятся безвозвратно: вся история разделов {0} вместе с файлами, образцы голосов, все ссылки ", sections)
    + tr("«Поделиться», личные базы знаний с документами (и из корзины), а в разделе «{0}» — вкладки, отметки чатов и непрочитанные завершения. Сами чаты Claude Code, ", NAMES.code)
    + tr("Codex, OpenCode, DeepSeek Harness, Antigravity и Pi хранятся на компьютерах и останутся.");
}

export function accountNameBlock() {
  const input = el('input', { class: 'input', id: 'profile-name', maxlength: '64', value: me.name, required: true,
    autocomplete: 'name' });
  const save = button(tr("Сохранить"), { class: 'btn btn-accent', id: 'profile-name-save', type: 'submit' });
  const note = el('p', { class: 'status', role: 'status' });
  const form = el('form', {}, field(tr("Имя"), input, input.id), el('div', { class: 'row' }, save), note);
  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    if (save.disabled) return;
    save.disabled = true;
    try {
      await api('PATCH', '/api/me', { name: input.value });
      await loadMe();
      input.value = me.name;
      document.dispatchEvent(new Event('studio-me'));
      say(note, tr("Имя сохранено"), 'ok');
    } catch (err) {
      say(note, words(err), 'error');
    } finally {
      save.disabled = false;
    }
  });
  return el('section', { class: 'block' }, el('h2', {}, tr("Имя в Студии")), form);
}

export function deleteAccountBlock(host) {
  const start = button(tr("Удалить учётку"), { class: 'btn btn-danger', id: 'delete-own-account' }, () => {
    const login = el('input', { class: 'input', id: 'delete-account-login', autocomplete: 'off', spellcheck: 'false' });
    const password = el('input', { class: 'input', id: 'delete-account-password', type: 'password',
      autocomplete: 'current-password', maxlength: '1024' });
    const fail = el('p', { class: 'error', role: 'status' });
    const confirm = button(tr("Удалить учётку"), { class: 'btn btn-danger solid', id: 'delete-account-confirm',
      disabled: true });
    openDialog(host, { id: 'delete-account-dialog', title: tr("Удалить учётку?"), actions: [confirm], body: [
      el('p', {}, tr("Учётка, её подключения и история будут удалены. Для подтверждения введите {0} и пароль.", me.login)),
      field(tr("Логин"), login, login.id), field(tr("Пароль учётки"), password, password.id), fail] });
    let sending = false;
    const sync = () => { confirm.disabled = sending || login.value !== me.login || !password.value; };
    login.addEventListener('input', sync);
    password.addEventListener('input', sync);
    confirm.addEventListener('click', async () => {
      if (confirm.disabled) return;
      sending = true;
      sync();
      try {
        await api('DELETE', '/api/me/account', { login: login.value, password: password.value });
        password.value = '';
        toLogin();
      } catch (err) {
        fail.textContent = words(err);
        sending = false;
        sync();
      }
    });
  });
  return el('section', { class: 'block' }, el('h2', {}, tr("Учётка")), start);
}

export function wipeBlock(host, onWiped) {
  const note = status('wipe-status');
  const start = button(tr("Удалить всю историю"), { class: 'btn btn-danger', id: 'history-wipe' }, () => {
    say(note, '');
    const text = el('p', {}, wipeWhat());
    const kept = el('p', { class: 'muted small' }, tr("Останутся настройки, подключения, ключи, журнал безопасности, компьютеры и доступы «Агентов». Доступы к вашим проектам чата будут удалены вместе с проектами и готовыми результатами «Медиа»."));
    const summary = el('p', { role: 'status' });
    const coverage = el('div');
    let snapshot;
    async function preview() {
      const n = await api('GET', `/api/history?${new URLSearchParams({ export_sections: exportSections.join(',') })}`);
      summary.textContent = tr("Удалится проектов {0}, доступов {1}, файлов {2}, заданий «Медиа» {3}. В личные папки авторов перейдёт файлов {4}. Останется компьютеров {5}. Ожидают Cleaner {6}.",
        n.projects, n.access, n.files, n.jobs, n.moved, n.agents, n.external);
      if (n.export) coverage.replaceChildren(exportSummary(n.export, true));
      const changed = snapshot !== JSON.stringify(n);
      snapshot = JSON.stringify(n);
      return changed;
    }
    const fail = el('p', { class: 'error' });
    // окончательно, с корзиной — только паролем учётки (те же паузы, что у выключения блокировки)
    const password = el('input', { class: 'input', id: 'wipe-password', type: 'password',
      autocomplete: 'current-password', maxlength: '1024' });
    const passwordRow = field(tr("Пароль учётки"), password, 'password');
    passwordRow.hidden = true;
    const next = button(tr("Удалить"), { class: 'btn btn-danger', id: 'wipe-next' });
    const confirm = button(tr("Да, удалить навсегда"), { class: 'btn btn-danger solid', id: 'wipe-confirm', hidden: true });
    const dialog = openDialog(host, { id: 'wipe-dialog', title: tr("Удалить всю историю?"),
      body: [text, kept, summary, coverage, button(tr("Выгрузить мою историю"), { class: 'btn' },
        () => exportDialog(host, load)), passwordRow, fail], actions: [next, confirm] });
    next.disabled = true;
    const load = () => preview().then(() => { next.disabled = false; fail.replaceChildren(); })
      .catch(err => fail.replaceChildren(words(err), button(tr("Повторить"), { class: 'btn' }, load)));
    load();
    next.addEventListener('click', () => {
      text.textContent = tr("Точно? Отменить удаление нельзя: корзина тоже очистится. Введите пароль учётки.");
      next.hidden = true;
      confirm.hidden = false;
      passwordRow.hidden = false;
      password.focus();
    });
    confirm.addEventListener('click', async () => {
      fail.textContent = '';
      if (!password.value) {
        fail.textContent = tr("Введите пароль учётки");
        password.focus();
        return;
      }
      confirm.disabled = true;
      try {
        if (await preview()) {
          fail.textContent = tr("Состав изменился. Проверьте числа и подтвердите ещё раз.");
          confirm.disabled = false;
          return;
        }
        const { pending_files: left, cleaner_pending } = await api('DELETE', '/api/history', { password: password.value });
        password.value = '';
        dialog.close();
        // хранилище было недоступно: файлы ждут в очереди удаления — сказать как есть
        say(note, left ? tr("История удалена, но файлов на хранилище ещё {0}: удалятся, когда оно станет доступно", left)
          : tr("История удалена"), 'ok');
        if (cleaner_pending) note.textContent += tr(" Контекстов Cleaner в очереди удаления: {0}.", cleaner_pending);
        onWiped();
      } catch (err) {
        fail.textContent = words(err);
        confirm.disabled = false;
      }
    });
  });
  return el('section', { class: 'block' }, el('h2', {}, tr("История")),
    el('p', { class: 'muted small' }, tr("История всех разделов с файлами, образцы голосов, личные базы знаний и ссылки «Поделиться» этого профиля. Подключения, пресеты и ключи не удаляются.")),
    el('div', { class: 'row' }, start, note));
}
