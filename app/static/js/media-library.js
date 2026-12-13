import { api } from './api.js';
import { tr, locale } from './i18n.js';
import { icon } from './icons.js';
import { sizeText } from './settings.js';
import { button, el, openDialog, words } from './ui.js';

const BASE = '/api/media-workbench/library';
const action = (name, handler, glyph = null) => {
  const b = button(name, { type: 'button', class: 'btn btn-sm' }, handler);
  if (glyph) b.prepend(icon(glyph));
  return b;
};
const compare = (a, b) => a.localeCompare(b, locale(), { numeric: true });

export function mediaLibrary(signal, edit = null, changed = null) {
  let parent = '', snapshot, revision = 0;
  const selection = new Map();
  const note = el('div', { class: 'muted small', role: 'status' });
  const capacity = el('span', { class: 'small muted' });
  const quota = el('meter', { min: 0, 'aria-label': tr("Хранилище Медиа") });
  const crumbs = el('nav', { class: 'media-line media-crumbs', 'aria-label': tr("Путь") });
  const destinations = el('datalist', { id: 'media-folders' });
  const list = el('ul', { class: 'media-file-list' });
  const all = el('input', { type: 'checkbox', 'aria-label': tr("Выбрать все показанные") });
  const mkdir = action(tr("Новая папка"), () => dialog('mkdir'), 'plus');
  const reload = action(tr("Обновить"), () => load(), 'refresh');
  const count = el('span', { class: 'small' });
  const download = el('a', { class: 'btn btn-sm', download: '' }, icon('save'));
  const move = action(tr("Переместить"), () => dialog('move'));
  const remove = action(tr("Удалить"), () => dialog('delete'), 'trash');
  remove.classList.add('btn-danger');
  const use = action(tr("В редактор"), () => {
    const files = [...selection.values()];
    if (edit) edit(files);
    else location.hash = '#/media/edit?' + new URLSearchParams(files.map(f => ['source', f.id]));
  }, 'pencil');
  const selected = el('div', { class: 'media-line media-selected' }, count, download, use, move, remove);
  const title = el('h2', { class: 'media-card-title' }, icon('folder'), tr("Хранилище Медиа"));
  const node = el('section', { class: 'media-library media-card' },
    el('div', { class: 'media-line' }, title, capacity, quota),
    el('div', { class: 'media-line' }, crumbs, mkdir, reload),
    el('label', { class: 'media-line' }, all, tr("Выбрать все показанные")), selected, note, list, destinations);

  function sync() {
    const items = [...selection.values()];
    count.textContent = tr("Выбрано: {0}", items.length);
    selected.hidden = !items.length;
    const total = snapshot?.items.length || 0;
    all.parentElement.hidden = !total;
    all.checked = !!total && items.length === total;
    all.indeterminate = !!items.length && !all.checked;
    use.hidden = items.some(f => f.size == null);
    const single = items.length === 1 && items[0].size != null;
    download.replaceChildren(icon('save'), single ? tr("Скачать") : tr("Скачать ZIP"));
    download.href = single ? BASE + '/' + items[0].id : BASE + '/zip?' + new URLSearchParams(items.map(f => ['item', f.id]));
    for (const box of list.querySelectorAll('input')) {
      box.checked = selection.has(box.value);
      box.disabled = !box.checked && items.length >= 100;
    }
  }
  all.onchange = () => {
    selection.clear();
    if (all.checked) for (const item of snapshot.items.slice(0, 100)) selection.set(item.id, item);
    sync();
  };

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
    const control = action === 'move' ? dest : action === 'mkdir' ? name
      : el('p', {}, tr("Будут безвозвратно удалены выбранные файлы и содержимое папок. Выбрано: {0}", ids.length));
    const modal = openDialog(node, { id: 'media-' + action, title: label, body: [control, error], actions: [confirm] });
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
    capacity.textContent = tr("Занято {0} из {1}", sizeText(data.size), sizeText(data.limit));
    quota.max = data.limit;
    quota.value = data.size;
    quota.title = capacity.textContent;
    data.folders.sort((a, b) => compare(a.path, b.path));
    if (edit) destinations.replaceChildren(...data.folders.map(f => el('option', { value: f.path })));
    crumbs.replaceChildren(action(tr("Медиа"), () => load('')));
    for (const folder of data.folders) {
      if (data.path === folder.path || data.path.startsWith(folder.path + '/'))
        crumbs.append('/', action(folder.path.split('/').at(-1), () => load(folder.id)));
    }
    data.items.sort((a, b) => Number(a.size != null) - Number(b.size != null) || compare(a.name, b.name));
    for (const id of selection.keys()) if (!data.items.some(item => item.id === id)) selection.delete(id);
    list.replaceChildren(...data.items.map(item => {
      const box = el('input', { type: 'checkbox', value: item.id, 'aria-label': item.name });
      box.onchange = () => {
        if (box.checked) selection.set(item.id, item);
        else selection.delete(item.id);
        sync();
      };
      const child = item.size == null;
      const link = child ? button(item.name, { class: 'media-folder' }, () => load(item.id))
        : el('a', { download: item.name, href: BASE + '/' + item.id }, item.name);
      link.prepend(icon(child ? 'folder' : 'file'));
      return el('li', { class: 'media-entry' }, el('label', {}, box), link,
        child ? icon('next') : el('span', { class: 'muted small' }, sizeText(item.size)));
    }));
    sync();
    note.textContent = !data.items.length ? tr("В этой папке пока нет файлов") :
      data.items.length > 100 ? tr("За раз можно выбрать до 100 файлов и папок") : '';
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
  return { node, load };
}
