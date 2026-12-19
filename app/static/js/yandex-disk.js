import { api, ApiError } from './api.js';
import { readSSE } from './sse.js';
import { locale, tr } from './i18n.js';
import { icon } from './icons.js';
import { folderTree } from './media-folders.js';
import { fileFormat } from './file-types.js';
import { dateTime } from './time.js';
import { button, el, field, openDialog, words } from './ui.js';

const SETTINGS = '/api/me/yandex-disk';
const MEDIA = '/api/media-workbench/yandex-disk';
const join = (...parts) => parts.filter(Boolean).join('/');
const parentOf = (path) => path.split('/').slice(0, -1).join('/');
const line = (...children) => el('div', { class: 'media-line' }, ...children);

function diskSize(bytes) {
  if (!Number.isSafeInteger(bytes) || bytes < 0) return '';
  const units = ['byte', 'kilobyte', 'megabyte', 'gigabyte', 'terabyte'];
  const order = bytes ? Math.min(units.length - 1, Math.floor(Math.log10(bytes) / 3)) : 0;
  return new Intl.NumberFormat(locale(), { style: 'unit', unit: units[order], maximumFractionDigits: 1 }).format(bytes / 1000 ** order);
}

export function diskSettingsBlock() {
  const account = el('select', { class: 'input', id: 'yandex-disk-account' });
  const accountField = field(tr("Аккаунт Яндекса"), account);
  const login = el('input', { class: 'input', name: 'yandex-disk-login', maxlength: 254, required: true,
    autocomplete: 'off', spellcheck: 'false' });
  const password = el('input', { class: 'input', name: 'yandex-disk-password', type: 'password', maxlength: 256,
    autocomplete: 'new-password', required: true });
  const heading = el('strong');
  const detail = el('p', { class: 'muted status' });
  const status = el('div', { class: 'disk-account-summary', role: 'status', 'aria-atomic': 'true' }, heading, detail);
  const failure = el('p', { class: 'status error', role: 'alert' });
  const save = button(tr("Подключить"), { class: 'btn btn-accent', type: 'submit' });
  const check = button(tr("Проверить доступ"), { class: 'btn', hidden: true });
  const remove = button(tr("Отключить"), { class: 'btn', hidden: true });
  const fields = el('fieldset', { class: 'disk-settings-fields', disabled: true }, field(tr("Логин Яндекса"), login),
    field(tr("Пароль приложения WebDAV"), password), el('div', { class: 'actions' }, save, check, remove));
  const form = el('form', {}, fields);
  const note = el('p', { class: 'muted' }, tr("Нужен тариф Яндекс 360 и пароль приложения «Файлы WebDAV»."), ' ',
    el('a', { href: 'https://yandex.ru/support/yandex-360/customers/disk/web/ru/upload-and-download/webdav', target: '_blank',
      rel: 'noopener noreferrer' }, tr("Как создать пароль")));
  let accounts = [];
  let loaded = false;
  let busy = false;
  let checking = null;
  const active = () => accounts.find(item => String(item.id) === account.value);

  function showStatus(title, text = '', kind = '') {
    heading.textContent = title;
    heading.className = kind;
    detail.textContent = text;
  }

  function controls() {
    fields.disabled = account.disabled = busy || !loaded;
    remove.hidden = check.hidden = !active();
    check.disabled = !!checking;
  }

  function stopCheck() {
    checking?.abort();
    checking = null;
  }

  async function verify(item) {
    stopCheck();
    const probe = checking = new AbortController();
    showStatus(tr("Проверяем доступ к Яндекс Диску…"), item.login);
    controls();
    try {
      await api('POST', `${SETTINGS}/${item.id}/check`, undefined, { signal: probe.signal });
      if (!probe.signal.aborted) showStatus(tr("Аккаунт подключён"), item.login, 'ok');
    } catch (error) {
      if (!probe.signal.aborted) showStatus(tr("Аккаунт сохранён, доступ не подтверждён"), `${item.login} · ${words(error)}`, 'error');
    } finally {
      if (checking === probe) checking = null;
      controls();
    }
  }

  function choose(verified = false) {
    stopCheck();
    const item = active();
    login.value = item?.login ?? '';
    password.value = '';
    failure.textContent = '';
    save.textContent = item ? tr("Обновить подключение") : tr("Подключить");
    if (item && verified) showStatus(tr("Аккаунт подключён"), item.login, 'ok');
    else if (item) void verify(item);
    else showStatus(accounts.length ? tr("Добавление аккаунта") : tr("Аккаунт не подключён"));
    controls();
  }

  function showAccounts(id, verified = false) {
    account.replaceChildren(...accounts.map(item => el('option', { value: item.id }, item.login)),
      el('option', { value: '' }, tr("Добавить аккаунт")));
    accountField.hidden = !accounts.length;
    account.value = id === undefined ? '' : String(id);
    choose(verified);
  }

  async function change(action, onError = words) {
    busy = true;
    controls();
    failure.textContent = '';
    try {
      await action();
    } catch (error) {
      failure.textContent = onError(error);
    } finally {
      busy = false;
      controls();
    }
  }

  account.onchange = () => choose();
  check.onclick = () => {
    const item = active();
    if (item) void verify(item);
  };
  form.onsubmit = (event) => {
    event.preventDefault();
    if (busy) return;
    const item = active();
    const body = { login: login.value, password: password.value };
    void change(async () => {
      save.textContent = tr("Проверяем доступ…");
      try {
        const saved = await api(item ? 'PUT' : 'POST', item ? `${SETTINGS}/${item.id}` : SETTINGS, body);
        if (item) accounts = accounts.map(account => account.id === item.id ? saved : account);
        else accounts.push(saved);
        showAccounts(saved.id, true);
      } finally {
        save.textContent = active() ? tr("Обновить подключение") : tr("Подключить");
      }
    }, error => tr("Аккаунт не сохранён. {0}", words(error)));
  };
  remove.onclick = () => {
    const item = active();
    if (!item) return;
    void change(async () => {
      await api('DELETE', `${SETTINGS}/${item.id}`, undefined);
      accounts = accounts.filter(account => account.id !== item.id);
      showAccounts(accounts[0]?.id);
    });
  };
  accountField.hidden = true;
  showStatus(tr("Загрузка…"));
  void change(async () => {
    ({ accounts } = await api('GET', SETTINGS, undefined));
    loaded = true;
    showAccounts(accounts[0]?.id);
  }, error => {
    showStatus(tr("Не удалось загрузить аккаунты Яндекс Диска"), '', 'error');
    return words(error);
  });
  return el('section', { class: 'block', id: 'yandex-disk-settings' }, el('h2', {}, tr("Яндекс Диск")), note,
    accountField, status, form, failure);
}

async function readDirectory(handle, path, entries) {
  entries.push({ path });
  for await (const [name, child] of handle.entries()) {
    const next = join(path, name);
    if (child.kind === 'directory') await readDirectory(child, next, entries);
    else entries.push({ path: next, file: await child.getFile() });
  }
}

function fromPicker(files) {
  const entries = [], folders = new Set();
  for (const file of files) {
    const path = file.webkitRelativePath || file.name;
    const parts = path.split('/');
    for (let depth = 1; depth < parts.length; depth += 1) {
      const folder = parts.slice(0, depth).join('/');
      if (!folders.has(folder)) {
        folders.add(folder);
        entries.push({ path: folder });
      }
    }
    entries.push({ path, file });
  }
  return entries;
}

const diskCall = (connection, suffix, body, signal) => api('POST', MEDIA + suffix, body,
  { signal, headers: { 'x-studio-disk-connection': connection } });

function chooseDiskFolder(host, signal, title, submit, count, perform, fixed = null) {
  const account = el('select', { class: 'input' });
  const here = el('strong', { class: 'disk-path' });
  const folders = el('div', { class: 'disk-choices' });
  const note = el('p', { class: 'status', role: 'status' });
  const up = button(tr("На уровень выше"));
  const accept = button(submit, { class: 'btn btn-accent' });
  const stop = button(tr("Остановить"), { class: 'btn', hidden: true });
  const controller = new AbortController();
  const active = AbortSignal.any([signal, controller.signal]);
  stop.onclick = () => controller.abort();
  const modal = openDialog(host, { id: 'media-disk-target', title,
    body: [el('p', {}, tr("Выбрано: {0}", count)), field(tr("Аккаунт Яндекса"), account),
      line(up, here), folders, note], actions: [accept, stop], guard: () => stop.hidden });
  modal.addEventListener('close', () => controller.abort(), { once: true });
  let path = '', connection = '';
  function lock(busy) {
    account.disabled = busy || !!fixed;
    up.disabled = busy || !path;
    accept.disabled = folders.inert = busy;
  }
  async function browse(next) {
    lock(true);
    note.textContent = tr("Загрузка…");
    try {
      const { items } = await diskCall(connection, '/folders/list', { path: next }, active);
      path = next;
      here.textContent = path ? '/' + path : tr("Корень Яндекс Диска");
      folders.replaceChildren(...items.filter(item => item.kind === 'folder').map(({ name }) => {
        const open = button(name, { class: 'disk-entry-open' }, () => browse(join(path, name)));
        open.prepend(icon('folder'));
        return open;
      }));
      note.textContent = '';
      lock(false);
    } catch (error) {
      note.textContent = words(error);
      account.disabled = !!fixed;
      up.disabled = !path;
    }
  }
  up.onclick = () => browse(parentOf(path));
  account.onchange = () => {
    connection = account.value;
    folders.replaceChildren();
    here.textContent = path = '';
    void browse('');
  };
  accept.onclick = async () => {
    lock(true);
    stop.hidden = false;
    const warn = event => {
      event.preventDefault();
      if (event.type === 'beforeunload') event.returnValue = '';
    };
    window.addEventListener('beforeunload', warn);
    document.addEventListener('studio-before-auto-refresh', warn);
    try {
      await perform(connection, path, active, note);
      if (fixed) modal.close();
      else {
        accept.hidden = true;
        modal.querySelector('.dialog-close').textContent = tr("Закрыть");
      }
    } catch (error) {
      note.textContent = [note.textContent, active.aborted ? tr("Остановлено") : words(error)].join(' · ');
      if (!active.aborted) lock(false);
    } finally {
      stop.hidden = true;
      window.removeEventListener('beforeunload', warn);
      document.removeEventListener('studio-before-auto-refresh', warn);
    }
  };
  lock(true);
  void (async () => {
    try {
      const accounts = fixed ? [fixed] : (await api('GET', MEDIA, undefined, { signal: active })).accounts;
      if (!accounts.length) {
        note.replaceChildren(el('a', { href: '#/settings/data' }, tr("Настройки Яндекс Диска")));
        return;
      }
      account.replaceChildren(...accounts.map(a => el('option', { value: a.connection }, a.login)));
      account.onchange();
    } catch (e) { note.textContent = words(e); }
  })();
}

export function sendMediaToDisk(host, signal, ids) {
  chooseDiskFolder(host, signal, tr("На Яндекс Диск"), tr("Выгрузить на Яндекс Диск"), ids.length,
    async (connection, path, active, note) => {
      const post = (route, body) => diskCall(connection, route, body, active);
      const { items } = await post('/library/list', { ids });
    let sent = 0, created = 0;
    const skipped = [];
      for (const [i, item] of items.entries()) {
        const target = join(path, item.path);
        const label = tr("Выгрузка: {0} из {1}…", i + 1, items.length) + ' · ' + item.path;
        note.textContent = label;
        if (item.id) {
          try {
            const response = await post('/upload/media', { id: item.id, path: target });
            let done = false;
            for await (const { event, data } of readSSE(response)) {
              if (event === 'error') throw new ApiError(0, data.code, data.message);
              if (event === 'done') done = true;
              if (event === 'progress') note.textContent = label + ' · ' + data + '%';
            }
            if (!done) throw new Error(tr("Нет связи с сервером"));
          sent++;
          } catch (e) {
            if (e.code !== 'yandex_disk_conflict') throw e;
          skipped.push(item.path);
          }
        } else {
        const folder = await post('/folders', { path: parentOf(target), name: target.split('/').at(-1), existing: true, report: true });
        if (folder?.created) created++;
        }
      }
    note.textContent = !skipped.length && !created && sent ? tr("Выгрузка завершена") : [
      sent ? tr("Выгружено {0}, пропущено {1}", sent, skipped.length) : tr("Ничего не выгружено. Пропущено: {0}", skipped.length),
      tr("Создано папок: {0}", created), ...skipped].join(' · ');
      document.dispatchEvent(new Event('studio-disk-changed'));
    });
}

export function diskPanel(signal) {
  let connection = '';
  let accounts = [];
  const request = (method, suffix = '', body, headers, requestSignal = signal) =>
    api(method, MEDIA + suffix, body, { signal: requestSignal,
      headers: { ...(connection ? { 'x-studio-disk-connection': connection } : {}), ...headers } });
  const ctl = (label, action, cls = 'btn') => button(label, { class: cls }, action);
  const title = (glyph, text) => el('h2', { class: 'media-card-title' }, icon(glyph), text);
  let path = '';
  let ready = false;
  let busy = false;
  let transfer = null;
  let uploadMax = Infinity;
  let entries = [];
  const selected = new Map();
  let listed = [];
  const known = new Map();
  const tree = folderTree(tr("Яндекс Диск"), item => browse(item.path));

  const destination = el('p', { class: 'disk-path' });
  const account = el('select', { id: 'media-disk-account' });
  const accountField = el('label', {}, el('span', {}, tr("Аккаунт Яндекса")), account);
  accountField.hidden = true;
  const rows = el('tbody');
  const all = el('input', { type: 'checkbox', 'aria-label': tr("Выбрать все показанные") });
  const listing = el('table', { class: 'disk-list', hidden: true }, el('thead', {}, el('tr', {},
    el('th', { class: 'disk-check' }, el('label', {}, all)),
    el('th', { scope: 'col' }, tr("Название")), el('th', { scope: 'col', class: 'disk-date' }, tr("Дата изменения")),
    el('th', { scope: 'col', class: 'disk-size' }, tr("Размер")),
    el('th', { scope: 'col', class: 'disk-link-col' }, el('span', { class: 'sr' }, tr("Публичная ссылка"))))), rows);
  const diskStatus = el('p', { class: 'muted', role: 'status' });
  const settings = el('a', { class: 'btn', href: '#/settings/data', hidden: true }, tr("Настройки Яндекс Диска"));
  const up = ctl(tr("На уровень выше"), () => browse(parentOf(path)));
  const refresh = ctl(tr("Обновить"), load);
  const create = ctl(tr("Создать папку"), () => folderDialog(false));
  const rename = ctl(tr("Переименовать папку"), () => folderDialog(true));
  const count = el('span', { class: 'small' });
  const download = ctl(tr("Скачать"), downloadSelected, 'btn btn-sm');
  const selectedActions = el('div', { class: 'media-line media-selected', hidden: true }, count, download,
    ctl(tr("Переместить"), () => relocate('move'), 'btn btn-sm'),
    ctl(tr("Копировать"), () => relocate('copy'), 'btn btn-sm'),
    ctl(tr("Публичные ссылки"), () => confirmBatch('share'), 'btn btn-sm'),
    ctl(tr("Удалить"), () => confirmBatch('delete'), 'btn btn-sm btn-danger'));
  const report = el('div', { class: 'disk-report', role: 'status' });
  const browser = el('section', { class: 'media-card disk-browser' },
    el('div', { class: 'disk-toolbar' }, title('folder', tr("Папка на Яндекс Диске")), line(up, refresh)),
    destination, selectedActions, report, listing, diskStatus);

  const status = el('p', { class: 'muted', role: 'status' });
  const selection = el('p', { class: 'muted' });
  const files = el('input', { type: 'file', multiple: true, hidden: true, 'aria-label': tr("Выбрать файлы") });
  const directory = el('input', { type: 'file', webkitdirectory: '', multiple: true, hidden: true, 'aria-label': tr("Выбрать папку") });
  const pickFiles = ctl(tr("Выбрать файлы"), () => files.click());
  const pickFolder = ctl(tr("Выбрать папку"), pickDirectory);
  const send = ctl(tr("Выгрузить на Яндекс Диск"), upload, 'btn btn-accent');
  const cancel = ctl(tr("Прервать выгрузку"), () => transfer?.abort());
  const source = el('aside', { class: 'media-card disk-actions' }, title('folder', tr("Яндекс Диск")), accountField,
    line(create, rename), settings, tree.toggle, tree.box, el('div', { class: 'disk-upload-controls' }, el('h3', {}, tr("Выгрузка файлов")),
      line(pickFiles, pickFolder), files, directory, selection, line(send, cancel), status));
  const panel = el('section', { class: 'media-layout disk-layout', id: 'media-yandex-disk', role: 'tabpanel',
    'aria-labelledby': 'media-tab-yandex-disk' }, source, browser);

  function controls() {
    account.disabled = refresh.disabled = busy;
    up.disabled = busy || !path;
    create.disabled = busy || !ready;
    rename.disabled = busy || !ready || !path;
    send.disabled = busy || !ready || !entries.length;
    cancel.hidden = !transfer;
    pickFiles.disabled = pickFolder.disabled = busy;
    selectedActions.inert = listing.inert = tree.box.inert = busy;
  }

  function showEntries(list) {
    entries = list;
    const fileCount = entries.filter((entry) => entry.file).length;
    selection.textContent = entries.length
      ? tr("Выбрано файлов: {0}, папок: {1}", fileCount, entries.length - fileCount)
      : tr("Выберите файлы или папку на устройстве");
    controls();
  }

  function picked(input) {
    if (input.files.length) {
      status.textContent = '';
      showEntries(fromPicker(input.files));
    }
    input.value = '';
  }
  files.onchange = () => picked(files);
  directory.onchange = () => picked(directory);

  async function pickDirectory() {
    if (!window.showDirectoryPicker) {
      directory.click();
      return;
    }
    busy = true;
    controls();
    try {
      const handle = await window.showDirectoryPicker();
      const selected = [];
      await readDirectory(handle, handle.name, selected);
      status.textContent = '';
      showEntries(selected);
    } catch (error) {
      if (error.name !== 'AbortError') status.textContent = words(error);
    } finally {
      busy = false;
      controls();
    }
  }

  async function browse(next) {
    selected.clear();
    selectedActions.hidden = true;
    report.replaceChildren();
    busy = true;
    ready = false;
    controls();
    diskStatus.textContent = tr("Загрузка…");
    try {
      const { items } = await request('POST', '/folders/list', { path: next });
      path = next;
      if (path) known.set(path, { path });
      const children = new Set(items.filter(item => item.kind === 'folder').map(item => join(path, item.name)));
      for (const key of known.keys()) {
        const child = key.slice(path ? path.length + 1 : 0).split('/')[0];
        if ((!path || key.startsWith(path + '/')) && !children.has(join(path, child))) known.delete(key);
      }
      for (const key of children) known.set(key, { path: key });
      tree.paint([...known.values()], path);
      destination.textContent = path ? `/${path}` : tr("Корень Яндекс Диска");
      listed = items;
      rows.replaceChildren(...items.map(diskRow));
      selectItems();
      listing.hidden = !items.length;
      diskStatus.textContent = items.length ? '' : tr("Папка пуста");
      settings.hidden = true;
      ready = true;
    } catch (error) {
      if (signal.aborted) return;
      rows.replaceChildren();
      listing.hidden = true;
      settings.hidden = !['yandex_disk_settings', 'yandex_disk_refused'].includes(error.code);
      diskStatus.textContent = words(error);
    } finally {
      busy = false;
      controls();
    }
  }

  function diskRow(item) {
    const box = el('input', { type: 'checkbox', 'aria-label': item.name, value: item.name });
    box.onchange = () => {
      if (box.checked) selected.set(item.name, item);
      else selected.delete(item.name);
      selectItems();
    };
    const folder = item.kind === 'folder';
    const name = folder ? ctl(item.name, () => browse(join(path, item.name)), 'disk-entry-open') : el('span', {}, item.name);
    const share = button('', { class: 'btn disk-share', title: tr("Публичная ссылка"),
      'aria-label': tr("Публичная ссылка для «{0}»", item.name) }, () => shareItem(item));
    share.append(icon('share'));
    const modified = Date.parse(item.modified);
    const date = Number.isFinite(modified) ? dateTime(modified / 1000, { dateStyle: 'short' }) : '';
    const size = diskSize(item.size);
    return el('tr', {}, el('td', { class: 'disk-check' }, el('label', {}, box)),
      el('td', {}, el('div', { class: 'disk-entry' }, icon(folder ? 'folder' : fileFormat(item.name).icon), name),
        el('span', { class: 'disk-facts muted small' }, [size, date].filter(Boolean).join(' · '))),
      el('td', { class: 'disk-date' }, date),
      el('td', { class: 'disk-size' }, size), el('td', { class: 'disk-link-col' }, share));
  }

  function selectItems() {
    const inputs = rows.querySelectorAll('input');
    count.textContent = tr("Выбрано: {0}", selected.size);
    selectedActions.hidden = !selected.size;
    all.checked = selected.size > 0 && selected.size === Math.min(inputs.length, 100);
    all.indeterminate = !!selected.size && !all.checked;
    all.title = inputs.length > 100 ? tr("За раз можно выбрать до 100 файлов и папок") : '';
    download.textContent = selected.size === 1 && [...selected.values()][0].kind === 'file'
      ? tr("Скачать") : tr("Скачать ZIP");
    for (const input of inputs) input.disabled = !input.checked && selected.size >= 100;
  }
  all.onchange = () => {
    const checked = all.checked;
    selected.clear();
    for (const [i, input] of [...rows.querySelectorAll('input')].entries()) {
      input.checked = checked && i < 100;
      if (input.checked) selected.set(input.value, listed[i]);
    }
    selectItems();
  };
  const chosen = () => [...selected.values()].map(item => ({ path: item.name, folder: item.kind === 'folder' }));
  async function watchDownload(url, key, note) {
    const deadline = AbortSignal.timeout(15 * 60 * 1000);
    const active = AbortSignal.any([signal, deadline]);
    let delay = 2000;
    while (!signal.aborted && connection === key && note.isConnected) {
      await new Promise(resolve => setTimeout(resolve, delay));
      if (signal.aborted || connection !== key || !note.isConnected) return;
      try {
        const result = await api('GET', url + '/status', undefined, { signal: active, unlock: false });
        if (result.state === 'ready' || result.state === 'streaming') {
          delay = Math.min(delay * 2, 15000);
          continue;
        }
        if (result.message) note.textContent = words(result.message);
        else note.remove();
      } catch (err) {
        if (!signal.aborted && connection === key) note.textContent = deadline.aborted
          ? tr("Ожидание завершено. Проверьте скачивание в браузере.") : words(err);
      }
      return;
    }
  }
  async function downloadSelected() {
    busy = true;
    controls();
    const note = el('p', { role: 'status' }, tr("Подготовка скачивания…"));
    report.replaceChildren(note);
    try {
      const { id } = await request('POST', '/downloads', { path, items: chosen() });
      const url = MEDIA + '/downloads/' + encodeURIComponent(id);
      const link = el('a', { href: url, download: '', hidden: true });
      panel.append(link);
      link.click();
      link.remove();
      note.textContent = tr("Скачивание началось");
      void watchDownload(url, connection, note);
    } catch (e) { note.textContent = words(e); }
    finally { busy = false; controls(); }
  }

  async function batch(action, items, destination, selectedConnection, active, note) {
    const links = [];
    let done = 0;
    busy = true;
    controls();
    const source = path;
    let failure = '';
    try {
      for (const item of items) {
        note.textContent = tr("Обработка: {0} из {1}", done + 1, items.length) + ' · ' + item.path;
        const body = { ...item, path: join(source, item.path) };
        if (action === 'share') {
          const { url } = await diskCall(selectedConnection, '/public-link', body, active);
          links.push(el('a', { href: url, target: '_blank', rel: 'noreferrer' }, item.path + ' · ' + url));
        } else {
          await diskCall(selectedConnection, '/operation', { ...body, action, destination }, active);
        }
        done++;
      }
    } catch (e) {
      failure = (active.aborted ? tr("Остановлено") : words(e)) + ' · ' + items[done].path;
    } finally {
      if (!signal.aborted) {
        await browse(source);
        report.replaceChildren(el('span', { class: failure ? 'error' : 'muted' },
          tr("Выполнено: {0} из {1}", done, items.length) + (failure ? ' · ' + failure : '')), ...links);
      }
      busy = false;
      controls();
    }
  }
  function relocate(action) {
    const items = chosen();
    const caption = action === 'copy' ? tr("Копировать") : tr("Переместить");
    chooseDiskFolder(panel, signal, caption, caption, items.length,
      (key, target, active, note) => batch(action, items, target, key, active, note),
      accounts.find(a => a.connection === connection));
  }
  function confirmBatch(action) {
    const items = chosen(), key = connection;
    const share = action === 'share';
    const submit = ctl(share ? tr("Создать ссылки") : tr("Удалить"), async () => {
      submit.disabled = true;
      await batch(action, items, '', key, signal, note);
      dialog.close();
    }, share ? 'btn btn-accent' : 'btn btn-danger');
    const note = el('p', { role: 'status' }, tr("Выбрано: {0}", items.length));
    const dialog = openDialog(panel, { id: 'disk-confirm-selection', guard: () => !submit.disabled,
      title: share ? tr("Публичные ссылки") : tr("Удалить выбранное?"),
      body: [el('p', {}, share ? tr("Любой, у кого есть ссылка, сможет открыть этот объект.")
        : tr("Выбранные файлы и папки со всем содержимым будут удалены с Яндекс Диска.")),
      el('ul', { class: 'disk-choices' }, ...items.map(item => el('li', {}, item.path))), note], actions: [submit] });
  }

  function shareItem(item) {
    const target = join(path, item.name);
    const selected = connection;
    const result = el('input', { class: 'input', type: 'url', readonly: true });
    const resultField = field(tr("Публичная ссылка"), result);
    resultField.hidden = true;
    const feedback = el('p', { class: 'status', role: 'status' });
    const explainer = el('p', { class: 'muted' }, tr("Любой, у кого есть ссылка, сможет открыть этот объект."));
    const copy = button(tr("Скопировать адрес"), { class: 'btn btn-accent', hidden: true }, async () => {
      try {
        await navigator.clipboard.writeText(result.value);
        feedback.textContent = tr("Ссылка скопирована");
      } catch {
        result.select();
      }
    });
    const publish = ctl(tr("Создать ссылку"), async () => {
      publish.disabled = true;
      feedback.className = 'status';
      feedback.textContent = tr("Создаём ссылку…");
      try {
        const { url } = await request('POST', '/public-link', { path: target, folder: item.kind === 'folder' },
          { 'x-studio-disk-connection': selected });
        result.value = url;
        feedback.textContent = '';
        resultField.hidden = copy.hidden = false;
        publish.hidden = explainer.hidden = true;
        copy.focus();
      } catch (error) {
        feedback.className = 'status error';
        feedback.textContent = words(error);
      } finally {
        publish.disabled = false;
      }
    }, 'btn btn-accent');
    openDialog(panel, { id: 'yandex-disk-public-link', title: tr("Публичная ссылка"),
      body: [el('p', { class: 'disk-path' }, `/${target}`), explainer, resultField, feedback], actions: [publish, copy],
      guard: () => !publish.disabled });
  }

  function folderDialog(renaming) {
    const current = path;
    const input = el('input', { class: 'input', maxlength: 255, autofocus: true, required: true,
      value: renaming ? current.split('/').at(-1) : '' });
    const error = el('p', { class: 'error', role: 'status' });
    const form = el('form', {}, field(tr("Название папки"), input), error);
    const save = ctl(tr("Сохранить"), () => form.requestSubmit(), 'btn btn-accent');
    const dialog = openDialog(panel, { id: 'yandex-disk-folder-dialog', guard: () => !save.disabled,
      title: renaming ? tr("Переименовать папку") : tr("Создать папку"), body: [form], actions: [save] });
    form.onsubmit = async (event) => {
      event.preventDefault();
      if (save.disabled) return;
      save.disabled = true;
      try {
        const name = input.value.trim();
        await request(renaming ? 'PATCH' : 'POST', '/folders', { path: current, name });
        if (renaming) {
          for (const key of known.keys()) if (key === current || key.startsWith(current + '/')) known.delete(key);
        }
        dialog.close();
        await browse(join(renaming ? parentOf(current) : current, name));
      } catch (err) {
        error.textContent = words(err);
        if (err.code === 'yandex_disk_changed') ready = false;
      } finally {
        save.disabled = false;
        controls();
      }
    };
  }

  function conflict(active, uploadSignal) {
    return new Promise(resolve => {
      const input = el('input', { class: 'input', value: active.split('/').at(-1), required: true });
      const answer = value => { resolve(value); dialog.close(); };
      const dialog = openDialog(panel, { id: 'disk-conflict', title: tr("Имя уже занято"),
        body: [el('p', {}, active), field(tr("Новое имя"), input)], actions: [
           ctl(tr("Пропустить"), () => answer('skip')),
           ctl(tr("Пропускать остальные совпадения"), () => answer('skip-all')),
           ctl(tr("Повторить"), () => answer('retry')),
          ctl(tr("Сохранить под другим именем"), () => {
            const name = input.value.trim();
            if (name && !/[\\/]/.test(name) && !['.', '..'].includes(name)) answer({ name });
            else input.focus();
          })] });
      const abort = () => dialog.close();
      dialog.addEventListener('close', () => {
        uploadSignal.removeEventListener('abort', abort);
        resolve(null);
      }, { once: true });
      uploadSignal.addEventListener('abort', abort, { once: true });
    });
  }

  async function upload() {
    busy = true;
    const controller = transfer = new AbortController();
    const uploadSignal = AbortSignal.any([signal, controller.signal]);
    controls();
    const pending = [...entries];
    let done = 0;
    let skipped = 0;
    let active = '';
    try {
      const oversized = pending.find(({ file }) => file?.size > uploadMax);
      if (oversized) throw new Error(`${oversized.path} · ${tr("Файл слишком большой для загрузки на Яндекс Диск")}`);
      let skipAll = false;
      for (const [index, item] of pending.entries()) {
        active = item.path;
        status.textContent = tr("Выгрузка: {0} из {1}…", index + 1, pending.length);
        while (true) {
          const target = join(path, active);
          try {
            if (item.file) {
              await request('PUT', '/upload', item.file, { 'x-studio-filename': encodeURIComponent(target) }, uploadSignal);
            } else {
              await request('POST', '/folders', { path: parentOf(target), name: active.split('/').at(-1), existing: true },
                undefined, uploadSignal);
            }
            item.complete = true;
            done++;
            break;
          } catch (error) {
            if (error.code !== 'yandex_disk_conflict' || !item.file || uploadSignal.aborted) throw error;
            const choice = skipAll ? 'skip' : await conflict(active, uploadSignal);
            if (!choice) throw error;
            if (choice === 'skip-all') skipAll = true;
            if (choice === 'skip' || skipAll) { item.complete = true; skipped++; break; }
            if (choice !== 'retry') active = item.path = join(parentOf(active), choice.name);
          }
        }
      }
      showEntries([]);
      status.textContent = skipped ? tr("Выгружено {0}, пропущено {1}", done, skipped) : tr("Выгрузка завершена");
      await browse(path);
    } catch (error) {
      status.textContent = active
        ? tr("Выгружено позиций: {0} из {1}. {2} · {3}", done, pending.length, active, words(error)) : words(error);
      showEntries(pending.filter(item => !item.complete));
      if (['yandex_disk_settings', 'yandex_disk_group', 'yandex_disk_changed'].includes(error.code)) ready = false;
    } finally {
      transfer = null;
      busy = false;
      controls();
    }
  }

  async function load() {
    busy = true;
    ready = false;
    controls();
    try {
      const config = await request('GET');
      uploadMax = config.upload_max;
      const selected = account.value;
      accounts = config.accounts;
      account.replaceChildren(...accounts.map(item => el('option', { value: item.id }, item.login)));
      accountField.hidden = !accounts.length;
      account.value = String(accounts.find(item => String(item.id) === selected)?.id ?? accounts[0]?.id ?? '');
      if (accounts.length) await browseAccount();
      else {
        selectConnection('');
        diskStatus.textContent = tr("Укажите логин и пароль приложения в настройках учётки");
        settings.hidden = false;
      }
    } catch (error) {
      if (!signal.aborted) diskStatus.textContent = words(error);
    } finally {
      busy = false;
      controls();
    }
  }

  function selectConnection(next) {
    if (next !== connection) {
      known.clear();
      tree.box.replaceChildren();
      selected.clear();
      selectedActions.hidden = tree.toggle.hidden = true;
      report.replaceChildren();
      path = '';
      destination.textContent = '';
      rows.replaceChildren();
      listing.hidden = true;
    }
    connection = next;
    tree.toggle.hidden = !connection;
  }

  function browseAccount() {
    selectConnection(accounts.find(item => String(item.id) === account.value).connection);
    return browse(path);
  }

  account.onchange = browseAccount;
  document.addEventListener('studio-disk-changed', () => { if (!busy && ready) void browse(path); }, { signal });

  showEntries([]);
  return { panel, load, transferring: () => !!transfer, cancelTransfer: () => transfer?.abort() };
}
