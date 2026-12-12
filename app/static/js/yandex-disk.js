import { api } from './api.js';
import { tr } from './i18n.js';
import { icon } from './icons.js';
import { button, el, field, openDialog, words } from './ui.js';

const SETTINGS = '/api/me/yandex-disk';
const MEDIA = '/api/media-workbench/yandex-disk';
const join = (...parts) => parts.filter(Boolean).join('/');
const parentOf = (path) => path.split('/').slice(0, -1).join('/');
const line = (...children) => el('div', { class: 'media-line' }, ...children);

export function diskSettingsBlock() {
  const login = el('input', { class: 'input', name: 'yandex-disk-login', maxlength: 254, required: true,
    autocomplete: 'off', spellcheck: 'false' });
  const password = el('input', { class: 'input', name: 'yandex-disk-password', type: 'password', maxlength: 256,
    autocomplete: 'new-password', required: true });
  const status = el('p', { class: 'muted', role: 'status' });
  const save = button(tr("Сохранить"), { class: 'btn btn-accent', type: 'submit' });
  const remove = button(tr("Отключить"), { class: 'btn', hidden: true });
  const fields = el('fieldset', { disabled: true }, field(tr("Логин Яндекса"), login),
    field(tr("Пароль приложения WebDAV"), password), el('div', { class: 'actions' }, save, remove));
  const form = el('form', {}, fields);
  const note = el('p', { class: 'muted' }, tr("Нужен тариф Яндекс 360 и пароль приложения «Файлы WebDAV»."), ' ',
    el('a', { href: 'https://yandex.ru/support/yandex-360/customers/disk/web/ru/upload-and-download/webdav', target: '_blank',
      rel: 'noopener noreferrer' }, tr("Как создать пароль")));
  function show(data) {
    login.value = data.login;
    password.value = '';
    remove.hidden = !data.configured;
  }
  async function change(action, message) {
    fields.disabled = true;
    status.textContent = '';
    try {
      show(await action());
      status.textContent = message;
    } catch (error) {
      status.textContent = words(error);
    } finally {
      fields.disabled = false;
    }
  }
  form.onsubmit = (event) => {
    event.preventDefault();
    const body = { login: login.value, password: password.value };
    void change(() => api('PUT', SETTINGS, body, { unlock: false }), tr("Сохранено"));
  };
  remove.onclick = () => change(async () => {
    await api('DELETE', SETTINGS, undefined, { unlock: false });
    return { login: '', configured: false };
  }, tr("Яндекс Диск отключён"));
  void change(() => api('GET', SETTINGS, undefined, { unlock: false }), '');
  return el('section', { class: 'block', id: 'yandex-disk-settings' }, el('h2', {}, tr("Яндекс Диск")), note, form, status);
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

export function diskPanel(signal) {
  let connection = '';
  const request = (method, suffix = '', body, headers, requestSignal = signal) =>
    api(method, MEDIA + suffix, body, { signal: requestSignal, unlock: false,
      headers: { ...(connection ? { 'x-studio-disk-connection': connection } : {}), ...headers } });
  const ctl = (label, action, cls = 'btn') => button(label, { class: cls }, action);
  const title = (glyph, text) => el('h2', { class: 'media-card-title' }, icon(glyph), text);
  let path = '';
  let ready = false;
  let busy = false;
  let transfer = null;
  let uploadMax = Infinity;
  let entries = [];

  const destination = el('p', { class: 'disk-path' });
  const folders = el('div', { class: 'disk-folders' });
  const diskStatus = el('p', { class: 'muted', role: 'status' });
  const settings = el('a', { class: 'btn', href: '#/settings/data', hidden: true }, tr("Настройки Яндекс Диска"));
  const up = ctl(tr("На уровень выше"), () => browse(parentOf(path)));
  const refresh = ctl(tr("Обновить"), load);
  const create = ctl(tr("Создать папку"), () => folderDialog(false));
  const rename = ctl(tr("Переименовать папку"), () => folderDialog(true));
  const browser = el('section', { class: 'media-card' }, title('folder', tr("Папка на Яндекс Диске")), destination,
    line(up, refresh), folders, line(create, rename), diskStatus, settings);

  const status = el('p', { class: 'muted', role: 'status' });
  const selection = el('p', { class: 'muted' });
  const files = el('input', { type: 'file', multiple: true, hidden: true, 'aria-label': tr("Выбрать файлы") });
  const directory = el('input', { type: 'file', webkitdirectory: '', multiple: true, hidden: true, 'aria-label': tr("Выбрать папку") });
  const pickFiles = ctl(tr("Выбрать файлы"), () => files.click());
  const pickFolder = ctl(tr("Выбрать папку"), pickDirectory);
  const send = ctl(tr("Выгрузить на Яндекс Диск"), upload, 'btn btn-accent');
  const cancel = ctl(tr("Прервать выгрузку"), () => transfer?.abort());
  const source = el('section', { class: 'media-card' }, title('save', tr("Выгрузка файлов")),
    line(pickFiles, pickFolder), files, directory, selection, line(send, cancel), status);
  const panel = el('section', { class: 'media-layout', id: 'media-yandex-disk', role: 'tabpanel',
    'aria-labelledby': 'media-tab-yandex-disk' }, browser, source);

  function controls() {
    refresh.disabled = busy;
    up.disabled = busy || !path;
    create.disabled = busy || !ready;
    rename.disabled = busy || !ready || !path;
    send.disabled = busy || !ready || !entries.length;
    cancel.hidden = !transfer;
    pickFiles.disabled = pickFolder.disabled = busy;
    folders.inert = busy;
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
    busy = true;
    ready = false;
    controls();
    diskStatus.textContent = tr("Загрузка…");
    try {
      const { folders: names } = await request('POST', '/folders/list', { path: next });
      path = next;
      destination.textContent = path ? `/${path}` : tr("Корень Яндекс Диска");
      folders.replaceChildren(...names.map((name) => ctl(name, () => browse(join(path, name)))));
      diskStatus.textContent = names.length ? '' : tr("В этой папке нет подпапок");
      settings.hidden = true;
      ready = true;
    } catch (error) {
      if (signal.aborted) return;
      folders.replaceChildren();
      settings.hidden = !['yandex_disk_settings', 'yandex_disk_refused'].includes(error.code);
      diskStatus.textContent = words(error);
    } finally {
      busy = false;
      controls();
    }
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
      if (config.connection !== connection) {
        path = '';
        destination.textContent = '';
        folders.replaceChildren();
      }
      connection = config.connection;
      if (config.configured) await browse(path);
      else {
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

  showEntries([]);
  return { panel, load, transferring: () => !!transfer, cancelTransfer: () => transfer?.abort() };
}
