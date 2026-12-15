import { api, me } from './api.js';
import { tr, locale } from './i18n.js';
import { icon } from './icons.js';
import { fileExtension, fileFormat } from './file-types.js';
import { showFilePreview } from './chat-preview.js';
import { dateTime } from './time.js';
import { folderTree } from './media-folders.js';
import { sendMediaToDisk } from './yandex-disk.js';
import { sizeText } from './settings.js';
import { button, el, openDialog, words } from './ui.js';

const BASE = '/api/media-workbench/library';
export const MEDIA_SOURCE_MAX = 100;
const action = (name, handler, glyph = null) => {
  const b = button(name, { type: 'button', class: 'btn btn-sm' }, handler);
  if (glyph) b.prepend(icon(glyph));
  return b;
};
const compare = (a, b) => a.localeCompare(b, locale(), { numeric: true });
const columns = [['name', tr("Имя")], ['ext', tr("Расш.")], ['bytes', tr("Размер")], ['files', tr("Файлы")],
  ['folders', tr("Папки")], ['created', tr("Создан")], ['modified', tr("Изменён")]];
const stamp = time => Number.isFinite(time) ? dateTime(time,
  { day: '2-digit', month: '2-digit', year: 'numeric', hour: '2-digit', minute: '2-digit' }) : '—';

export async function mediaSources(ids, signal) {
  const query = new URLSearchParams(ids.map(id => ['source', id]));
  const { items } = await api('GET', BASE + '?' + query, undefined, { signal, unlock: false });
  return items;
}

export function openMediaPicker(host, signal, add) {
  const controller = new AbortController();
  const picker = mediaLibrary(AbortSignal.any([signal, controller.signal]), (files) => {
    if (!dialog.open) return;
    add(files);
    dialog.close();
  }, null, { picker: true });
  const dialog = openDialog(host, { id: 'media-source-picker', title: tr("Хранилище Медиа"),
    body: [picker.node], actions: [picker.use] });
  const close = () => dialog.close();
  signal.addEventListener('abort', close, { once: true });
  dialog.addEventListener('close', () => {
    controller.abort();
    signal.removeEventListener('abort', close);
  }, { once: true });
  void picker.load();
}

export function mediaLibrary(signal, edit = null, changed = null, { picker = false } = {}) {
  let parent = '', snapshot, revision = 0;
  let choosing = false;
  const selection = new Map();
  const note = el('div', { class: 'muted small', role: 'status' });
  const sourceError = el('div', { class: 'error', role: 'alert', hidden: true });
  const capacity = el('span', { class: 'small muted' });
  const space = el('span', { class: 'small muted media-space' });
  const quota = el('meter', { min: 0, 'aria-label': tr("Хранилище Медиа") });
  const crumbs = el('nav', { class: 'media-line media-crumbs', 'aria-label': tr("Путь") });
  const destinations = picker ? null : el('datalist', { id: 'media-folders' });
  const tree = folderTree(tr("Медиа"), item => load(item.id));
  const list = el('tbody');
  let order = 'name', descending = false;
  const sortBy = el('select', { class: 'input', 'aria-label': tr("Сортировка файлов") },
    ...columns.map(([value, name]) => el('option', { value }, name)));
  sortBy.onchange = () => {
    order = sortBy.value;
    descending = false;
    renderList();
  };
  const reverse = action('', () => { descending = !descending; renderList(); });
  const compactSort = el('div', { class: 'media-compact-sort' }, sortBy, reverse);
  const headers = columns.map(([key, label]) => {
    const sort = button(label, { class: 'media-sort', 'data-column': key }, () => {
      descending = order === key && !descending;
      order = key;
      renderList();
    });
    return el('th', { scope: 'col', class: 'media-col-' + key }, sort);
  });
  const table = el('table', { class: 'media-file-list' },
    el('thead', {}, el('tr', {}, el('th', { class: 'media-col-check' }, el('span', { class: 'sr' }, tr("Выбрать"))), ...headers)), list);
  const all = el('input', { type: 'checkbox', 'aria-label': tr("Выбрать все показанные") });
  const mkdir = action(tr("Новая папка"), () => dialog('mkdir'), 'plus');
  const reload = action(tr("Обновить"), () => load(), 'refresh');
  const count = el('span', { class: 'small' });
  const download = el('a', { class: 'btn btn-sm', download: '' }, icon('save'));
  const move = action(tr("Переместить"), () => dialog('move'));
  const remove = action(tr("Удалить"), () => dialog('delete'), 'trash');
  remove.classList.add('btn-danger');
  const use = action(picker ? tr("Добавить выбранное") : tr("В редактор"), async () => {
    const ids = [...selection.keys()];
    if (!edit) {
      location.hash = '#/media/edit?' + new URLSearchParams(ids.map(id => ['source', id]));
      return;
    }
    choosing = sourceError.hidden = true;
    sync();
    try {
      const files = await mediaSources(ids, signal);
      if (!signal.aborted) edit(files);
    } catch (err) {
      if (!signal.aborted) {
        sourceError.textContent = words(err);
        sourceError.hidden = false;
      }
    } finally {
      choosing = false;
      sync();
    }
  }, picker ? 'plus' : 'pencil');
  if (picker) use.classList.add('btn-accent');
  const send = !picker && me?.yandex_disk ? action(tr("На Яндекс Диск"),
    () => sendMediaToDisk(node, signal, [...selection.keys()]), 'send') : null;
  const selected = el('div', { class: 'media-line media-selected' }, count,
    ...(picker ? [] : [download, use, send, move, remove]));
  let pageStart = 0;
  const batch = button(tr("Следующие 100"), { class: 'btn btn-sm' }, () => {
    pageStart = pageStart + 100 >= snapshot.items.length ? 0 : pageStart + 100;
    selectPage();
  });
  const allText = el('span');
  const title = el('h2', { class: 'media-card-title' }, icon('folder'), tr("Хранилище Медиа"));
  const node = el('section', { class: 'media-library media-card' },
    picker ? null : el('div', { class: 'media-line' }, title, capacity, quota, space),
    el('div', { class: 'media-line' }, crumbs, picker ? null : mkdir, reload),
    el('label', { class: 'media-line' }, all, allText), batch, selected, sourceError,
    el('div', { class: 'media-library-body' }, tree.toggle, tree.box,
      el('div', { class: 'media-table-wrap' }, note, compactSort, table)),
    destinations);

  function sync() {
    const items = [...selection.values()];
    selected.hidden = !items.length;
    const total = snapshot?.items.length || 0;
    count.textContent = total > 100 ? tr("{0} из {1}", items.length, total) : tr("Выбрано: {0}", items.length);
    allText.textContent = total > 100 ? tr("Выбрать первые 100") : tr("Выбрать все показанные");
    all.setAttribute('aria-label', allText.textContent);
    batch.hidden = total <= 100;
    batch.textContent = pageStart + 100 >= total ? tr("Первые 100") :
      tr("Выбрать {0}–{1}", pageStart + 101, Math.min(total, pageStart + 200));
    all.parentElement.hidden = !total;
    all.checked = !!total && items.length === total;
    all.indeterminate = !!items.length && !all.checked;
    use.disabled = !items.length || choosing;
    const single = items.length === 1 && items[0].size != null;
    download.replaceChildren(icon('save'), single ? tr("Скачать") : tr("Скачать ZIP"));
    download.href = single ? BASE + '/' + items[0].id : BASE + '/zip?' + new URLSearchParams(items.map(f => ['item', f.id]));
    for (const box of list.querySelectorAll('input')) {
      box.checked = selection.has(box.value);
      box.disabled = !box.checked && items.length >= 100;
    }
  }
  all.onchange = () => {
    pageStart = 0;
    if (all.checked) selectPage();
    else { selection.clear(); sync(); }
  };
  function selectPage() {
    selection.clear();
    for (const item of snapshot.items.slice(pageStart, pageStart + 100)) selection.set(item.id, item);
    sync();
  }

  function dialog(action) {
    const ids = [...selection.keys()];
    const folder = parent;
    const label = { mkdir: tr("Новая папка"), move: tr("Переместить"), delete: tr("Удалить выбранное?") }[action];
    const confirm = button(({ mkdir: tr("Создать"), move: tr("Переместить"), delete: tr("Удалить") })[action],
      { class: action === 'delete' ? 'btn btn-danger' : 'btn btn-accent' });
    const error = el('div', { class: 'error', role: 'status' });
    const name = el('input', { class: 'input', maxlength: 100, 'aria-label': tr("Название") });
    const dest = el('select', { class: 'input', 'aria-label': tr("Папка") },
      el('option', { value: '' }, tr("Медиа")),
      ...snapshot.folders.filter(f => !ids.includes(f.id)).map(f => el('option', { value: f.id }, f.path)));
    const items = [...selection.values()];
    const details = el('details', { open: items.length === 1 },
      el('summary', {}, tr("Файлов: {0}, папок: {1}", items.reduce((n, item) => n + (item.size == null ? item.files : 1), 0),
        items.reduce((n, item) => n + (item.size == null ? 1 + (item.folders || 0) : 0), 0)),
      ' · ', sizeText(items.reduce((n, item) => n + (item.bytes || 0), 0))),
      ...items.map(item => el('p', {}, [snapshot.path, item.name].filter(Boolean).join('/') + ' · ' +
        (item.size == null ? tr("Файлов: {0}", item.files) + ' · ' : '') + sizeText(item.bytes))));
    const control = action === 'move' ? dest : action === 'mkdir' ? name
      : el('p', {}, tr("Будут безвозвратно удалены выбранные файлы и содержимое папок. Выбрано: {0}", ids.length));
    const modal = openDialog(node, { id: 'media-' + action, title: label, body: [control, action === 'delete' ? details : null, error], actions: [confirm] });
    if (action === 'mkdir') {
      name.focus();
      name.onkeydown = e => { if (e.key === 'Enter' && !e.isComposing) confirm.click(); };
    }
    confirm.onclick = async () => {
      confirm.disabled = true;
      try {
        await api('POST', BASE, { action, ids, name: name.value, parent: action === 'move' ? dest.value : folder }, { signal });
        modal.close();
        await load();
        changed?.();
      } catch (e) { error.textContent = words(e); }
      finally { confirm.disabled = false; }
    };
  }

  function paint(data) {
    snapshot = data;
    pageStart = 0;
    capacity.textContent = tr("Занято {0} из {1}", sizeText(data.size), sizeText(data.limit));
    quota.max = data.limit;
    quota.value = data.size;
    quota.title = capacity.textContent;
    const lowSpace = data.disk_free <= data.disk_floor;
    space.textContent = !Number.isFinite(data.disk_free) ? '' : lowSpace
      ? tr("На диске обработки осталось {0}. Достигнут резерв свободного места.", sizeText(data.disk_free))
      : tr("На диске сервера свободно {0}", sizeText(data.disk_free));
    space.classList.toggle('error', lowSpace);
    tree.paint(data.folders, data.path);
    data.folders.sort((a, b) => compare(a.path, b.path));
    if (edit && destinations) destinations.replaceChildren(...data.folders.map(f => el('option', { value: f.path })));
    crumbs.replaceChildren(action(tr("Медиа"), () => load('')));
    for (const folder of data.folders) {
      if (data.path === folder.path || data.path.startsWith(folder.path + '/'))
        crumbs.append('/', action(folder.path.split('/').at(-1), () => load(folder.id)));
    }
    for (const item of data.items) {
      item.ext = item.size == null ? '' : fileExtension(item.name);
      item.bytes ??= item.size;
      item.modified ??= item.created;
    }
    for (const id of selection.keys()) if (!data.items.some(item => item.id === id)) selection.delete(id);
    renderList();
    note.textContent = !data.items.length ? tr("В этой папке пока нет файлов") :
      data.items.length > 100 ? tr("За раз можно выбрать до 100 файлов и папок") : '';
  }
  function renderList() {
    sortBy.value = order;
    reverse.replaceChildren(icon(descending ? 'downward' : 'upward'));
    reverse.setAttribute('aria-label', descending ? tr("По возрастанию") : tr("По убыванию"));
    compactSort.hidden = !snapshot.items.length;
    headers.forEach((head, i) => {
      const [key, label] = columns[i];
      head.setAttribute('aria-sort', order !== key ? 'none' : descending ? 'descending' : 'ascending');
      head.firstChild.replaceChildren(label, icon(order !== key ? 'sort' : descending ? 'downward' : 'upward'));
    });
    snapshot.items.sort((a, b) => {
      if ((a.size == null) !== (b.size == null)) return a.size == null ? -1 : 1;
      const diff = ['name', 'ext'].includes(order) ? compare(a[order], b[order]) : a[order] - b[order];
      return (descending ? -diff : diff) || compare(a.name, b.name);
    });
    table.hidden = !snapshot.items.length;
    list.replaceChildren(...snapshot.items.map(item => {
      const box = el('input', { type: 'checkbox', value: item.id, 'aria-label': item.name });
      box.onchange = () => {
        if (box.checked) selection.set(item.id, item);
        else selection.delete(item.id);
        sync();
      };
      const child = item.size == null;
      const url = BASE + '/' + item.id;
      const link = child ? button(item.name, { class: 'media-folder' }, () => load(item.id))
        : item.preview ? el('a', { href: url + '?preview=true', title: tr("Открыть {0}", item.name) }, item.name)
        : el('a', { href: url, download: item.name }, item.name);
      if (item.preview) {
        link.addEventListener('click', (event) => {
          if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
          event.preventDefault();
          showFilePreview(node, { url: link.href, kind: item.preview, name: item.name, downloadUrl: url },
            () => !signal.aborted, signal);
        });
      }
      const playable = item.preview?.startsWith('audio/') || item.preview?.startsWith('video/');
      link.prepend(icon(child ? 'folder' : playable ? 'play' : fileFormat(item.name).icon));
      const values = { ext: item.ext || '—', bytes: Number.isFinite(item.bytes) ? sizeText(item.bytes) : '—',
        files: child ? item.files ?? '—' : '—', folders: child ? item.folders ?? '—' : '—',
        created: stamp(item.created), modified: stamp(item.modified) };
      const summary = child ? tr("Файлов: {0}, папок: {1}", values.files, values.folders) : values.ext;
      const compact = el('div', { class: 'media-compact-info muted' }, [summary, values.bytes].join(' · '),
        el('div', {}, tr("Создан") + ' ' + values.created), el('div', {}, tr("Изменён") + ' ' + values.modified));
      return el('tr', { class: 'media-entry' }, el('td', {}, el('label', {}, box)),
        el('td', { class: 'media-col-name' }, link, compact),
        ...columns.slice(1).map(([key]) => el('td', { class: 'media-col-' + key,
          title: key === 'bytes' && Number.isFinite(item.bytes) ? item.bytes.toLocaleString(locale()) + tr(" Б") : null },
        String(values[key]))));
    }));
    sync();
  }
  async function load(id = parent) {
    const mine = ++revision;
    try {
      const data = await api('GET', BASE + (id ? '?parent=' + id : ''), undefined, { signal, unlock: false });
      if (mine !== revision || signal.aborted) return;
      if (data.available === false) {
        note.textContent = tr("Обработчик медиа на сервере недоступен");
        quota.hidden = mkdir.disabled = true;
        return;
      }
      quota.hidden = false;
      if (id !== parent) selection.clear();
      parent = id;
      paint(data);
      mkdir.disabled = false;
    } catch (e) {
      if (signal.aborted || mine !== revision) return;
      if (e.status === 404 && id) return load('');
      note.textContent = words(e);
      mkdir.disabled = true;
    }
  }
  sync();
  mkdir.disabled = true;
  return { node, load, use };
}
