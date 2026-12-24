import { locale, tr } from './i18n.js';
/* «Мои файлы» (#/myfiles): проекты, результаты разделов и личные папки серверов MCP с контрактом `studio/files`.
 * Папки MCP: загрузка кусками (PUT .../upload: кусок — `chunk` сервера,
 * не больше my_files.CHUNK; отказ связи — повтор куска, 409 `gap` — продолжить с принятого `size`), скачивание и ZIP
 * по адресу с ticket (докачка браузером — Range), удаление — в корзину сервера, «Корзина сервера» с «Вернуть».
 * «Ссылка на сутки» — POST .../links: адрес `/f#<token>` показывается один раз (в базе — только хеш); «Мои ссылки» —
 * действующие ссылки с «Отозвать». Каждый видит только свою папку, администратор — тоже свою. */
import { api, unknownOutcome } from './api.js';
import { dropFiles } from './chat-drop.js';
import { showFilePreview } from './chat-preview.js';
import { chooseProject, projectEditor, projectName, PROJECTS_API } from './chat-projects.js';
import { icon } from './icons.js';
import { copyButton, retention } from './mcp-file-actions.js';
import { createProjectFolder, uploadChecksum, uploadFileTree, uploadProjectFile } from './project-file-uploads.js';
import { sectionName } from './sections-meta.js';
import { sizeText } from './settings.js';
import { dateOnly, dateTime } from './time.js';
import { renderTrash } from './trash.js';
import { studioTools } from './studio-tools.js';
import { mediaLibrary } from './media-library.js';
import { computer, shareProjectItem } from './document-actions.js';
import { button, el, field, openDialog, words } from './ui.js';

const RETRIES = 3;                           // попыток одного куска при обрыве связи
const SELECTION_MAX = 100;
const PROTECTED = tr("Сервер MCP — защищённый источник: ссылкой на его файл поделиться нельзя");   // как my_files.PROTECTED
let controller = null;
let activeUpload = null;
export function hold() {
  if (!activeUpload || location.hash === activeUpload.hash) return false;
  const { report, files, state, hash } = activeUpload;
  const message = tr("Загрузка не завершена. Остановить и уйти?") + '\n' +
    tr("Подтверждено: {0} из {1}", report.saved.length, files.length);
  if (window.confirm(message)) return false;
  if (history.state?.entry) history.pushState(state, '', hash);
  else history.replaceState(state, '', hash);
  return true;
}

function interrupted(report) {
  openDialog(document.body, { id: 'my-files-interrupted', lockSection: '*', title: tr("Загрузка прервана"), cancelText: tr("Закрыть"),
    body: [[tr("Сохранено"), report.saved], [tr("Проверьте в папке"), report.pending],
      [tr("Не отправлено"), report.unsent], [tr("Ошибки"), report.failed]]
      .filter(([, items]) => items.length).map(([title, items]) =>
        el('details', {}, el('summary', {}, title + ' · ' + items.length), ...items.map(name => el('p', {}, name)))) });
}

const moment = (ts) => dateTime(ts, { day: 'numeric', month: 'long', hour: '2-digit', minute: '2-digit' });
const fileDate = (ts) => Number.isFinite(ts)
  ? dateTime(ts, { day: 'numeric', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit' }) : '—';
const join = (path, name) => (path ? `${path}/${name}` : name);

function folderFacts({ size, files, folders }) {
  return [tr("Размер: {0}", sizeText(size)),
    Number.isSafeInteger(files) ? tr("Файлов: {0}", files.toLocaleString(locale())) : null,
    Number.isSafeInteger(folders) ? tr("Подпапок: {0}", folders.toLocaleString(locale())) : null];
}

function sortFileEntries(entries, { sort, direction }) {
  const collator = new Intl.Collator(locale(), { numeric: true, sensitivity: 'base' });
  const nameOf = (entry) => entry.dir && entry.from_chat ? tr("Файлы диалогов") : entry.name;
  const byName = (a, b) => collator.compare(nameOf(a), nameOf(b));
  const sign = direction === 'asc' ? 1 : -1;
  return [...entries].sort((a, b) => {
    if (a.dir !== b.dir) return a.dir ? -1 : 1;
    if (sort === 'name') return sign * byName(a, b);
    const left = a[sort], right = b[sort];
    if (Number.isFinite(left) !== Number.isFinite(right)) return Number.isFinite(left) ? -1 : 1;
    return (Number.isFinite(left) ? sign * (left - right) : 0) || byName(a, b);
  });
}

/** Скачивание по адресу службы: ответ — вложением, страница остаётся на месте. */
function fetchFile(url, name) {
  const link = el('a', { href: url, download: name, rel: 'noopener', hidden: true });
  document.body.append(link);
  link.click();
  link.remove();
}

export function mount(view, ctx) {
  controller = new AbortController();
  const { signal } = controller;
  const host = view;
  const trash = ctx.query.has('trash');
  let quickZip = !trash && ctx.query.get('action') === 'zip';
  let quickResults = !trash && ctx.query.get('action') === 'results';
  const studio = { sid: 0, name: tr("Записи Studio"), local: true };
  const projectsSection = { key: 'projects', name: tr("Проекты"), glyph: 'project' };
  const mediaSection = (section) => ({ sid: 0, key: section, local: true, section, name: sectionName(section), glyph: section });
  const mainSections = [projectsSection, mediaSection('photo'), mediaSection('video'), mediaSection('media')];
  const library = mediaLibrary(signal);
  library.node.hidden = true;
  const linksSection = { key: 'links', name: tr("Мои ссылки"), glyph: 'share' };
  const state = { servers: trash ? [studio] : [...mainSections, linksSection],
    sid: trash ? 0 : ctx.query.has('links') ? 'links' : 'projects', project: null, path: '', folders: [], projects: [] };
  const note = el('p', { id: 'myfiles-status', class: 'status', role: 'status', 'aria-live': 'polite' });
  const tabs = el(trash ? 'div' : 'nav', { class: trash ? 'row myfiles-tabs' : 'myfiles-nav', id: 'myfiles-tabs',
    role: trash ? 'tablist' : null, 'aria-label': tr("Хранилища") });
  const crumbs = el('nav', { class: 'row myfiles-path', id: 'myfiles-path', 'aria-label': tr("Путь") });
  const picker = el('input', { type: 'file', multiple: true, hidden: true, id: 'myfiles-picker' });
  const dirPicker = el('input', { type: 'file', webkitdirectory: true, multiple: true, hidden: true, id: 'myfiles-directory' });
  const uploadFiles = button(tr("Загрузить"), { class: 'btn btn-accent', id: 'myfiles-upload' }, () => picker.click());
  const uploadFolder = button(tr("Импортировать папку"), { class: 'btn', id: 'myfiles-import' }, () => dirPicker.click());
  const toolbar = el('div', { class: 'row myfiles-actions' }, uploadFiles, uploadFolder,
    button(tr("Новая папка"), { class: 'btn', id: 'myfiles-mkdir' }, () => mkdirDialog()),
    button(tr("ZIP папки"), { class: 'btn', id: 'myfiles-zip' }, () => zip(state.path)), picker, dirPicker);
  const projectPicker = el('input', { type: 'file', multiple: true, hidden: true, id: 'project-files-picker' });
  const projectDirPicker = el('input', { type: 'file', webkitdirectory: true, multiple: true, hidden: true,
    id: 'project-files-directory' });
  const projectUpload = button(tr("Загрузить"), { class: 'btn btn-accent' }, () => projectPicker.click());
  const projectImport = button(tr("Импортировать папку"), { class: 'btn', id: 'project-files-import' }, () => projectDirPicker.click());
  const projectMkdir = button(tr("Новая папка"), { class: 'btn' }, () => projectFolderDialog());
  const projectTrash = button(tr("Корзина проекта"), { class: 'btn' }, () => act(async () => {
    const url = projectBase() + '/trash';
    const { items } = await api('GET', url, undefined, { signal });
    if (signal.aborted || state.project == null || url !== projectBase() + '/trash') return;
    const message = el('p', { role: 'status' });
    const dialog = openDialog(host, { title: tr("Корзина проекта"), cancelText: tr("Закрыть"),
      body: [el('p', {}, tr("Срок хранения — 14 дней. Старые ссылки не восстанавливаются.")), message,
        !items.length ? el('p', {}, tr("Корзина пуста")) : null,
        ...items.map(item => el('div', { class: 'block' }, el('strong', {}, item.name),
          el('p', {}, [moment(item.deleted), tr("Файлов: {0}", item.files), sizeText(item.bytes)].join(' · ')),
          button(tr("Вернуть"), { class: 'btn' }, async event => {
            const restore = event.currentTarget;
            restore.disabled = true;
            try {
              const restored = await api('POST', url + '/' + item.id + '/restore', {}, { signal });
              dialog.close();
              await load();
              say(tr("Возвращено: {0}", restored.name), 'ok');
            } catch (e) { message.textContent = words(e); restore.disabled = false; }
          })))] });
  }));
  const projectToolbar = el('div', { class: 'row myfiles-actions', role: 'group', 'aria-label': tr("Действия"), hidden: true },
    projectUpload, projectImport, projectMkdir,
    projectTrash,
    button(tr("Скачать ZIP"), { class: 'btn' }, () => {
      const parent = folder();
      fetchFile(`${projectBase()}/zip${parent ? `?parent=${parent}` : ''}`, '');
    }), projectPicker, projectDirPicker);
  const projectSearch = el('input', { type: 'search', class: 'input myfiles-project-search', placeholder: tr("Поиск проектов"),
    'aria-label': tr("Поиск проектов"), hidden: true });
  const searchProjects = iconButton('search', tr("Поиск проектов"), () => {
    projectSearch.hidden = !projectSearch.hidden;
    searchProjects.setAttribute('aria-expanded', String(!projectSearch.hidden));
    if (!projectSearch.hidden) projectSearch.focus();
    else {
      projectSearch.value = '';
      paintProjects();
    }
  });
  searchProjects.setAttribute('aria-expanded', 'false');
  let alphabetical = false;
  const sortProjects = iconButton('sort', tr("Сортировка проектов"), () => {
    alphabetical = !alphabetical;
    sortProjects.setAttribute('aria-pressed', String(alphabetical));
    paintProjects();
  });
  sortProjects.setAttribute('aria-pressed', 'false');
  const createProject = button(tr("Новый проект"), { class: 'btn btn-sm myfiles-new-project', disabled: true }, () => {
    projectEditor(host, null, (item) => {
      if (signal.aborted) return;
      const made = item;
      state.projects.push(made);
      openProject(made);
    });
  });
  const projectGrid = el('ul', { class: 'myfiles-project-grid', id: 'myfiles-projects' });
  const projectGallery = el('section', { id: 'myfiles-project-gallery', hidden: trash },
    el('div', { class: 'myfiles-project-head' }, el('h2', {}, tr("Проекты")),
      el('div', { class: 'row' }, searchProjects, sortProjects, createProject)), projectSearch, projectGrid);
  const sortField = el('select', { class: 'input', id: 'myfiles-sort', 'aria-label': tr("Сортировка файлов") },
    el('option', { value: 'name' }, tr("По имени")),
    el('option', { value: 'size' }, tr("По размеру")),
    el('option', { value: 'created' }, tr("По дате создания / загрузки")),
    el('option', { value: 'mtime' }, tr("По дате изменения")));
  const sortDirection = el('select', { class: 'input', id: 'myfiles-sort-direction', 'aria-label': tr("Порядок сортировки") },
    el('option', { value: 'asc' }, tr("По возрастанию")),
    el('option', { value: 'desc' }, tr("По убыванию")));
  const sortFiles = el('div', { class: 'row myfiles-sort', hidden: true }, sortField, sortDirection);
  let fileOrder = null;
  sortFiles.addEventListener('change', () => {
    fileOrder = { sort: sortField.value, direction: sortDirection.value };
    say('');
    load(null, Boolean(state.project));
  });
  const list = el('ul', { class: 'agents myfiles-list', id: 'myfiles-list' });
  const choices = new Map();
  let selecting = false;
  let working = false;
  const selectCount = el('span', { class: 'small', 'aria-live': 'polite', id: 'myfiles-selected' });
  const selectToggle = button(tr("Выбрать"), { class: 'btn btn-sm', id: 'myfiles-select', 'aria-pressed': 'false' }, () => {
    selecting = !selecting;
    if (!selecting) selectAll(false);
    else paintSelection();
  });
  const chooseAll = button(tr("Выбрать все показанные"), { class: 'btn btn-sm' }, () => selectAll(true));
  const clearSelection = button(tr("Снять выделение"), { class: 'btn btn-sm' }, () => selectAll(false));
  const downloadSelection = button(tr("Скачать ZIP"), { class: 'btn btn-sm', id: 'myfiles-selection-zip' }, () => {
    const items = selected();
    if (state.project) {
      const query = new URLSearchParams(items.map((item) => ['item', item.id]));
      if (folder() === 'chats') query.set('parent', 'chats');
      fetchFile(`${projectBase()}/zip?${query}`, '');
    } else {
      batch(async () => {
        const { id } = await api('POST', '/api/media/archives', { media_ids: items.map((item) => item.id) }, { signal });
        fetchFile(`/api/media/archives/${encodeURIComponent(id)}`, '');
        return [];
      });
    }
  });
  const addSelection = button(tr("Добавить в проект"), { class: 'btn btn-sm' }, () => {
    const items = selected();
    chooseProject(host, tr("Добавить в проект"), editableProjects(), (pid) => batch(() => each(items, (entry) =>
      api('POST', `${PROJECTS_API}/${pid}/files/from-section`, { media_id: entry.id, section: entry.section }, { signal }))));
  });
  const deleteSelection = button(tr("Удалить"), { class: 'btn btn-sm btn-danger', id: 'myfiles-selection-delete' }, () => {
    const items = selected();
    const project = Boolean(state.project);
    const local = Boolean(server()?.local);
    const url = project ? `${projectBase()}/delete-selection` : local ? null : `${base()}/delete`;
    const confirm = button(tr("Удалить"), { class: 'btn btn-danger', id: 'myfiles-confirm-selection' });
    const dialog = openDialog(host, { id: 'myfiles-delete-selection', title: tr("Удалить выбранное?"),
      body: [el('p', {}, tr("Выбрано: {0}", items.length)), el('p', {}, project
        ? tr("В корзину проекта на 14 дней. Файлов: {0}. Ссылки перестанут действовать.",
          items.reduce((count, item) => count + (item.dir ? item.files : 1), 0)) : local
          ? tr("Записи Studio, к которым относятся файлы, будут перемещены в корзину.")
          : tr("Файлы и папки будут перемещены в корзину сервера."))],
      actions: [confirm] });
    confirm.addEventListener('click', () => {
      dialog.close();
      batch(async () => {
        if (local) {
          const targets = new Map(items.flatMap((item) => item.delete_urls.map((url) => [url, { name: item.name, url }])));
          return each(targets.values(), (item) => api('DELETE', item.url, undefined, { signal }));
        }
        if (!project) return each(items, (item) => api('POST', url, { path: item.path }, { signal }));
        await api('POST', url, { ids: items.map((item) => item.id) }, { signal });
        return [];
      }, true);
    });
  });
  const batchTools = el('div', { class: 'row', hidden: true }, selectCount, chooseAll, clearSelection,
    downloadSelection, addSelection, deleteSelection);
  const selectionBar = el('div', { class: 'row myfiles-selection', hidden: true }, selectToggle, batchTools);
  const more = button(tr("Ещё"), { class: 'btn btn-sm', hidden: true });
  let loadVersion = 0;
  let next = null;
  const fresh = el('div', { class: 'myfiles-fresh', id: 'myfiles-link', hidden: true });
  const links = el('ul', { class: 'agents', id: 'myfiles-links' });
  const studioTrash = el('div', { id: 'myfiles-studio-trash', hidden: true });
  let stopTrash = null;
  signal.addEventListener('abort', () => stopTrash?.(), { once: true });
  const linksBox = el('section', { hidden: trash },
    el('h2', {}, tr("Мои ссылки")),
    el('p', { class: 'muted small' }, tr("Получатели и срок задаются при создании ссылки на файл или папку проекта.")), links);
  const browser = el('div', { id: 'myfiles-browser', hidden: !trash }, crumbs, toolbar, projectToolbar, sortFiles, selectionBar,
    fresh, studioTrash, list, more, linksBox);
  const trashLink = el('a', { class: 'btn btn-sm', id: trash ? 'myfiles-back' : 'myfiles-trash',
    href: trash ? '#/myfiles' : '#/myfiles?trash=1' }, icon(trash ? 'prev' : 'trash'),
  trash ? tr("Вернуться к файлам") : tr("Корзина"));
  view.append(el('header', { class: 'head' }, el('h1', {}, sectionName(trash ? 'trash' : 'myfiles'))),
    el('div', { class: `page myfiles-page${trash ? '' : ' myfiles-layout'}` },
      el('div', { class: 'myfiles-switches' }, tabs, trashLink),
      el('div', { class: 'myfiles-pane' }, trash ? null :
        button(tr("Встроенные инструменты"), { class: 'btn btn-sm', id: 'myfiles-tools' }, tools),
      note, projectGallery, browser, library.node)));

  function tools() {
    const project = state.sid === 'projects' && state.project && writable();
    const target = place();
    studioTools(host, { admin: ctx.me.is_admin, project: project ? async items => {
      if (target !== place()) throw new Error(tr("Выберите проект"));
      const url = projectBase();
      const root = folder();
      const { issues } = await api('POST', url + '/import-preview', { parent: root,
        files: items.map(({ name, file }) => ({ path: name, size: file.size })) }, { signal });
      const conflicts = items.filter((_, i) => issues[i]).map(item => item.name);
      if (conflicts.length && !window.confirm(tr("Эти пути будут пропущены. Продолжить без перезаписи?") + '\n' + conflicts.join('\n'))) return;
      const available = items.filter((_, i) => !issues[i]);
      const report = { saved: [], failed: [], pending: [], unsent: [...conflicts] };
      const upload = activeUpload = { report, files: items, hash: location.hash, state: history.state };
      try {
        await uploadFileTree(available.map(({ name, file }) => new File([file], name, { type: file.type,
          lastModified: file.lastModified })), { root, directory: false, signal, report,
          ensureFolder: async (parent, name) => (await createProjectFolder(url, name, parent, signal, true)).id,
          upload: (parent, name, file) => uploadProjectFile(url, file, name, parent, signal) });
      } finally {
        if (activeUpload === upload) activeUpload = null;
        if (signal.aborted) interrupted(report);
        else if (target === place()) await load();
      }
      return report;
    } : null });
  }

  const thumbs = new WeakMap();
  const visible = new IntersectionObserver((entries) => {
    for (const { target, isIntersecting } of entries) {
      if (!isIntersecting) continue;
      visible.unobserve(target);
      const show = thumbs.get(target);
      thumbs.delete(target);
      show?.();
    }
  });
  signal.addEventListener('abort', () => visible.disconnect(), { once: true });

  const say = (text, kind) => {
    note.textContent = text;
    note.classList.toggle('error', kind === 'error');
    note.classList.toggle('ok', kind === 'ok');
  };
  const keyOf = (s) => s.key ?? s.sid;
  const server = () => state.servers.find((s) => keyOf(s) === state.sid);
  const base = () => `/api/my-files/${server()?.sid}`;
  const projectBase = () => `${PROJECTS_API}/${state.project.id}/files`;
  const folder = () => state.folders.at(-1)?.id || null;
  const writable = () => state.project?.role !== 'viewer' && folder() !== 'chats';
  const editableProjects = () => state.projects.filter((project) => project.role !== 'viewer');
  const place = () => JSON.stringify([state.sid, state.project?.id, folder(), state.path]);

  function selected() {
    return [...choices].filter(([input]) => input.checked).map(([, item]) => item);
  }

  function selectAll(checked) {
    let count = selected().length;
    for (const input of choices.keys()) {
      if (!checked) input.checked = false;
      else if (!input.checked && count < SELECTION_MAX) {
        input.checked = true;
        count += 1;
      }
    }
    paintSelection();
  }

  function paintSelection() {
    const items = selected();
    const count = items.length;
    const cannotTrash = server()?.local && items.some((item) => !item.delete_urls?.length);
    selectionBar.hidden = !choices.size;
    selectToggle.setAttribute('aria-pressed', String(selecting));
    selectToggle.disabled = working;
    batchTools.hidden = !selecting;
    selectCount.textContent = tr("Выбрано: {0}", count);
    chooseAll.disabled = working || count >= Math.min(choices.size, SELECTION_MAX);
    chooseAll.title = choices.size > SELECTION_MAX ? tr("Не больше {0} за раз", SELECTION_MAX) : '';
    clearSelection.disabled = working || !count;
    downloadSelection.hidden = !state.project && !server()?.local;
    addSelection.hidden = !server()?.local || !editableProjects().length;
    deleteSelection.hidden = Boolean(state.project && !writable());
    deleteSelection.title = cannotTrash ? tr("Некоторые выбранные файлы нельзя переместить в корзину.") : '';
    deleteSelection.disabled = working || !count || cannotTrash;
    for (const action of [downloadSelection, addSelection]) action.disabled = working || !count;
    for (const input of choices.keys()) {
      input.hidden = !selecting;
      input.disabled = working || (!input.checked && count >= SELECTION_MAX);
      input.closest('li').toggleAttribute('data-selected', input.checked);
    }
  }

  function selectable(row, item) {
    const input = el('input', { type: 'checkbox', class: 'myfiles-checkbox', hidden: true,
      'aria-label': tr("Выбрать: {0}", item.name) });
    input.addEventListener('change', paintSelection);
    row.prepend(input);
    choices.set(input, item);
    return row;
  }

  async function each(items, operation) {
    const failed = [];
    for (const item of items) {
      if (signal.aborted) break;
      try {
        await operation(item);
      } catch (err) {
        failed.push(`${item.name} — ${words(err)}`);
      }
    }
    return failed;
  }

  async function batch(operation, refresh = false) {
    if (working) return;
    const target = place();
    working = true;
    paintSelection();
    say('');
    try {
      const failures = await operation();
      if (signal.aborted || target !== place()) return;
      if (refresh) await load();
      if (target === place()) say(failures.length ? failures.join('\n') : tr("Готово"), failures.length ? 'error' : 'ok');
    } catch (err) {
      if (!signal.aborted && target === place()) say(words(err), 'error');
    } finally {
      working = false;
      paintSelection();
    }
  }

  async function act(work, done) {
    say('');
    try {
      await work();
      if (done) say(done, 'ok');
    } catch (err) {
      if (!signal.aborted) say(words(err), 'error');
    }
  }

  function paintTabs() {
    tabs.replaceChildren(...state.servers.map((s) => {
      const key = keyOf(s);
      const active = key === state.sid;
      const tab = button(s.name, { class: `btn btn-sm${trash ? (active ? ' btn-accent' : '') : ' myfiles-nav-button'}`,
        role: trash ? 'tab' : null, 'aria-selected': trash ? String(active) : null,
        'aria-current': !trash && active ? 'page' : null, 'data-sid': String(key), 'data-storage': s.sid > 0 ? 'mcp' : null }, () => {
        selectSection(key);
        [...tabs.children].find((item) => item.dataset.sid === String(key))?.focus();
      });
      if (!trash) tab.prepend(icon(s.glyph || 'folder'));
      return tab;
    }));
  }

  function selectSection(key) {
    state.sid = key;
    state.project = null;
    state.path = '';
    state.folders = [];
    say('');
    load();
  }

  function openProject(project) {
    state.sid = 'projects';
    state.project = project;
    state.folders = [];
    say('');
    load();
  }

  function iconButton(glyph, label, action) {
    const control = button('', { class: 'icon-btn', 'aria-label': label, title: label }, action);
    control.append(icon(glyph));
    return control;
  }

  function paintProjects() {
    const lang = locale();
    const query = projectSearch.value.trim().toLocaleLowerCase(lang);
    const byName = (left, right) => projectName(left).localeCompare(projectName(right), lang, { numeric: true });
    const items = state.projects.filter((item) => projectName(item).toLocaleLowerCase(lang).includes(query))
      .sort((left, right) => Number(right.inbox) - Number(left.inbox)
        || (alphabetical ? 0 : right.created - left.created) || byName(left, right));
    projectGrid.replaceChildren(...items.map((item) => {
      const name = projectName(item);
      const card = button('', { class: 'myfiles-project-card', 'data-project': item.id, title: name }, () => openProject(item));
      const detail = item.inbox ? el('span', { class: 'project-system-label' }, tr("Служебный проект"))
        : item.created ? el('span', { class: 'muted small' }, dateOnly(item.created, { day: 'numeric', month: 'short' })) : null;
      card.append(el('span', { class: 'myfiles-project-icon' }, icon('project')),
        el('span', { class: 'myfiles-project-caption' }, el('span', { class: 'myfiles-project-name' }, name), detail));
      return el('li', {}, card);
    }));
    if (!items.length && !createProject.disabled) projectGrid.append(el('li', { class: 'muted' }, tr("Проекты не найдены")));
  }
  projectSearch.addEventListener('input', paintProjects);

  function paintCrumbs() {
    if (state.project) {
      const names = [projectName(state.project), ...state.folders.map((entry) => entry.name)];
      const root = el('li', {}, button(tr("Проекты"), { class: 'btn-link' }, () => selectSection('projects')));
      const locations = names.map((name, index) => {
        const item = index === names.length - 1
          ? el('span', { class: 'small', 'aria-current': 'location' }, name)
          : button(name, { class: 'btn-link' }, () => {
            state.folders = state.folders.slice(0, index);
            load();
          });
        return el('li', {}, el('span', { class: 'muted', 'aria-hidden': 'true' }, '›'), item);
      });
      crumbs.replaceChildren(el('ol', { class: 'row myfiles-project-path' }, root, ...locations));
      return;
    }
    const parts = state.path ? state.path.split('/') : [];
    const items = [button(server()?.name || tr("Мои файлы"), { class: 'btn-link', 'data-path': '' }, () => open(''))];
    parts.forEach((part, i) => {
      const target = parts.slice(0, i + 1).join('/');
      items.push(el('span', { class: 'muted', 'aria-hidden': 'true' }, ' / '),
        button(part, { class: 'btn-link', 'data-path': target }, () => open(target)));
    });
    crumbs.replaceChildren(...items);
  }

  function open(path) {
    state.path = path;
    load();
  }

  function preview(ticket, name) {
    return showFilePreview(host, { ...ticket, name }, () => !signal.aborted, signal);
  }

  async function paintThumbnail(tile, kind, getPreview, local) {
    if (signal.aborted || !tile.isConnected) return;
    try {
      const ticket = await getPreview(false);
      if (signal.aborted || !tile.isConnected) return;
      const video = kind === 'video';
      const visual = video
        ? el('video', { preload: 'metadata', playsinline: true, muted: true, 'aria-hidden': 'true' })
        : el('img', { alt: '', decoding: 'async' });
      visual.addEventListener('error', () => visual.remove(), { once: true });
      visual.addEventListener(video ? 'loadeddata' : 'load', () => tile.classList.add('has-preview'), { once: true });
      if (video) {
        visual.muted = true;
        visual.addEventListener('loadedmetadata', () => {
          if (Number.isFinite(visual.duration)) visual.currentTime = Math.min(0.1, visual.duration / 2);
        }, { once: true });
      }
      tile.append(visual);
      visual.src = local && kind === 'image' ? `${ticket.url}?thumb=1` : ticket.url;
    } catch {
      // Превью в списке необязательно. Значок остаётся, полное открытие покажет причину отказа.
    }
  }

  function fileInfo(entry, facts, getPreview, openFolder = null) {
    const kind = (entry.preview?.kind || entry.preview_kind || '').split('/')[0];
    const glyph = entry.dir ? 'folder' : { image: 'photo', video: 'video', audio: 'speech', pdf: 'doc' }[kind] || 'file';
    const tile = el('span', { class: 'myfiles-thumb', 'aria-hidden': 'true' }, icon(glyph));
    if (getPreview && ['image', 'video', 'pdf'].includes(kind)) {
      thumbs.set(tile, () => paintThumbnail(tile, kind, getPreview, !!entry.preview));
      visible.observe(tile);
    }
    const openFile = getPreview ? () => act(async () => preview(await getPreview(), entry.name)) : null;
    const info = openFolder || openFile
      ? button('', { class: `myfiles-file-info btn-link${openFolder ? ' myfiles-folder' : ''}`,
        title: openFile ? tr("Предпросмотр") : null }, openFolder || openFile)
      : el('div', { class: 'myfiles-file-info' });
    const dates = entry.dir && entry.from_chat ? null : el('span', { class: 'muted small myfiles-dates' },
      el('span', {}, entry.dir ? tr("Создано: {0}", fileDate(entry.created)) : tr("Загружено: {0}", fileDate(entry.created))),
      el('span', {}, tr("Изменено: {0}", fileDate(entry.mtime))));
    info.append(tile, el('span', {}, el('span', { class: 'myfiles-name' }, entry.name),
      el('span', { class: 'muted small myfiles-meta' }, facts.filter(Boolean).join(' · ')), dates));
    return el('div', { class: 'session-info' }, info);
  }

  function studioRow(entry) {
    const name = entry.title || entry.name;
    const transcript = entry.section === 'transcribe' && entry.title;
    const facts = [transcript ? tr("Диалог") : sectionName(entry.section), transcript ? 'JSON' : null, sizeText(entry.size)];
    return el('li', { class: 'agent session myfiles-item', 'data-name': entry.name, 'data-dir': 'false' },
      fileInfo({ ...entry, name }, facts, entry.preview ? () => entry.preview : null),
      el('div', { class: 'session-actions' },
        editableProjects().length && entry.section !== 'chat' && !entry.protected ? button(tr("Добавить в проект"), { class: 'btn btn-sm' }, () =>
          chooseProject(host, tr("Добавить в проект"), editableProjects(), async (pid) => {
            await api('POST', `${PROJECTS_API}/${pid}/files/from-section`, { media_id: entry.id, section: entry.section }, { signal });
            say(tr("Файл добавлен в проект"), 'ok');
          })) : null,
        !entry.protected ? button(tr("На ПК"), { class: 'btn btn-sm' }, () => computer(host, [{ name: entry.name, href: entry.download }])) : null,
        button(tr("Скачать"), { class: 'btn btn-sm myfiles-download', 'aria-label': tr("Скачать: {0}", name) },
          () => fetchFile(entry.download, entry.name))));
  }

  function projectRow(entry) {
    const name = entry.dir && entry.from_chat ? tr("Файлы диалогов") : entry.name;
    const actions = el('div', { class: 'session-actions' });
    if (!entry.dir) actions.append(button(tr("Скачать"), { class: 'btn btn-sm' }, () => fetchFile(entry.download, name)));
    if (!entry.from_chat && !state.project?.role && !entry.protected) actions.append(
      button(tr("Поделиться"), { class: 'btn btn-sm', title: tr("Создать ссылку на файл или папку") },
        () => shareProjectItem(host, entry, loadLinks)));
    if (!entry.dir && !entry.from_chat && !state.project?.role && !entry.protected) actions.append(
      button(tr("Срок хранения"), { class: 'btn btn-sm' }, () => {
        const path = projectBase() + '/' + entry.id + '/retention';
        const days = el('input', { type: 'number', class: 'input', min: 0, max: 3650, required: true,
          value: entry.ttl_days || 0 });
        const save = button(tr("Сохранить"), { class: 'btn btn-accent' }, () => {
          if (days.reportValidity()) apply({ days: days.valueAsNumber });
        });
        const copy = button(tr("Создать постоянную копию"), { class: 'btn btn-sm' }, () => apply({ permanent_copy: true }));
        const dialog = openDialog(host, { id: 'project-retention', title: tr("Срок хранения"), actions: [save],
          body: [el('p', {}, name), field(tr("Дней до перемещения в корзину (0 — бессрочно)"), days),
            el('p', { class: 'muted small' }, tr("После истечения срока ссылка перестанет действовать. Восстановление из корзины доступно 14 дней и запускает срок заново.")),
            copy], cancelText: tr("Закрыть") });
        function apply(body) {
          dialog.close();
          act(async () => { await api('POST', path, body, { signal }); await load(); });
        }
      }));
    if (!entry.from_chat && writable()) actions.append(button(tr("Удалить"), { class: 'btn btn-sm btn-danger' }, () => {
      const remove = button(tr("Удалить"), { class: 'btn btn-danger' });
      const dialog = openDialog(host, { id: 'project-file-delete', title: tr("Удалить из проекта?"),
        body: [el('p', {}, name), el('p', {}, entry.dir && (entry.files || entry.folders)
          ? tr("Чтобы удалить папку с содержимым, отметьте её через «Выбрать». Файлов: {0}.", entry.files)
          : tr("В корзину проекта на 14 дней. Файлов: {0}. Ссылки перестанут действовать.", entry.dir ? 0 : 1))],
        actions: entry.dir && (entry.files || entry.folders) ? [] : [remove] });
      const url = `${projectBase()}/${entry.id}`;
      remove.addEventListener('click', () => {
        dialog.close();
        act(async () => {
          await api('DELETE', url, undefined, { signal });
          await load();
        });
      });
    }));
    return el('li', { class: 'agent session myfiles-item', 'data-name': name, 'data-dir': String(entry.dir) },
      fileInfo({ ...entry, name }, entry.dir ? folderFacts(entry) : [sizeText(entry.size),
        entry.expires_at ? tr("Хранится до {0}", moment(entry.expires_at)) : ''], entry.preview ? () => entry.preview : null,
        entry.dir ? () => {
          state.folders.push({ id: entry.id, name });
          say('');
          load();
        } : null), actions);
  }

  function projectFolderDialog() {
    const input = el('input', { class: 'input', maxlength: '180', required: true });
    const error = el('p', { class: 'error' });
    const save = button(tr("Создать"), { class: 'btn btn-accent' });
    const dialog = openDialog(host, { id: 'project-file-folder', title: tr("Новая папка"),
      body: [field(tr("Название"), input), error], actions: [save] });
    const url = projectBase();
    const parent = folder();
    save.addEventListener('click', async () => {
      if (!input.reportValidity()) return;
      save.disabled = true;
      try {
        await createProjectFolder(url, input.value, parent, signal);
        dialog.close();
        await load();
      } catch (err) {
        error.textContent = words(err);
        save.disabled = false;
      }
    });
  }

  function entryRow(entry) {
    const path = join(state.path, entry.name);
    const endpoint = `${base()}/ticket`;
    const actions = el('div', { class: 'session-actions' });
    const facts = entry.dir ? folderFacts(entry) : [sizeText(entry.size), retention(entry)];
    if (entry.expires_at) actions.append(copyButton(host, server().sid, {...entry, path}, load));
    if (entry.dir) {
      actions.append(button(tr("ZIP"), { class: 'btn btn-sm', 'aria-label': tr("ZIP: {0}", entry.name) }, () => zip(path)));
    } else {
      actions.append(
        button(tr("Скачать"), { class: 'btn btn-sm myfiles-download', 'aria-label': tr("Скачать: {0}", entry.name) },
          () => act(async () => fetchFile((await api('POST', `${base()}/ticket`, { path }, { signal })).url, entry.name))),
        // защищённый источник: ссылки на его файл нет (сервер ответил бы 409 `protected`), скачать можно
        button(tr("Ссылка на сутки"), { class: 'btn btn-sm myfiles-share', 'aria-label': tr("Ссылка на сутки: {0}", entry.name),
          disabled: server()?.protected || null, title: server()?.protected ? PROTECTED : null },
          () => act(() => share(path, entry.name))));
    }
    actions.append(button(tr("Удалить"), { class: 'btn btn-sm btn-danger', 'aria-label': tr("Удалить: {0}", entry.name) },
      () => act(async () => {
        await api('POST', `${base()}/delete`, { path }, { signal });
        await load();
      }, tr("В корзине сервера: {0}", entry.name))));
    const getPreview = entry.preview_kind ? (unlock = true) =>
      api('POST', endpoint, { path, preview: true }, { signal, unlock }) : null;
    return el('li', { class: 'agent session myfiles-item', 'data-name': entry.name, 'data-dir': String(entry.dir) },
      fileInfo(entry, facts, getPreview, entry.dir ? () => open(path) : null),
      actions);
  }

  function trashRow(item) {
    return el('li', { class: 'agent session myfiles-trash-item', 'data-id': item.id },
      el('div', { class: 'session-info' }, el('b', {}, item.path),
        el('p', { class: 'muted small' }, [item.deleted ? tr("удалено {0}", moment(item.deleted)) : null,
          sizeText(item.size)].filter(Boolean).join(' · '))),
      el('div', { class: 'session-actions' }, button(tr("Вернуть"), { class: 'btn btn-sm', 'aria-label': tr("Вернуть: {0}", item.path) },
        () => act(async () => {
          const sid = state.sid;
          const back = await api('POST', `${base()}/restore`, { id: item.id }, { signal });
          if (sid !== state.sid) return;
          await load();
          if (sid === state.sid) say(tr("Возвращено: {0}", back.path), 'ok');
        }))));
  }

  async function load(after = null, keep = false) {
    const retained = keep && selecting ? new Set(selected().map(item => item.id)) : null;
    const version = ++loadVersion;
    const local = Boolean(server()?.local);
    const project = state.project;
    const gallery = state.sid === 'projects' && !project;
    const linkList = state.sid === 'links';
    const remote = !local && !project && !gallery && !linkList;
    const paginated = local || folder() === 'chats';
    const order = fileOrder || (paginated ? { sort: 'created', direction: 'desc' } : { sort: 'name', direction: 'asc' });
    sortFiles.hidden = trash || gallery || linkList;
    sortField.value = order.sort;
    sortDirection.value = order.direction;
    if (!after) {
      visible.disconnect();
      list.replaceChildren();
      next = null;
      more.hidden = true;
      choices.clear();
      selecting = !!retained;
      paintSelection();
    }
    stopTrash?.();
    stopTrash = null;
    library.node.hidden = state.sid !== 'media';
    browser.hidden = gallery || !library.node.hidden;
    projectGallery.hidden = !gallery;
    toolbar.hidden = !remote || trash;
    projectToolbar.hidden = !project;
    projectUpload.hidden = projectImport.hidden = projectMkdir.hidden = !writable();
    projectTrash.hidden = state.project?.role === 'viewer';
    crumbs.hidden = trash || linkList;
    studioTrash.hidden = !(trash && local);
    list.hidden = linkList || (trash && local);
    linksBox.hidden = !(linkList || (remote && !trash));
    if (!remote) fresh.hidden = true;
    paintTabs();
    if (!library.node.hidden) return library.load();
    if (gallery) {
      paintProjects();
      return;
    }
    if (linkList) return;
    paintCrumbs();
    if (!studioTrash.hidden) {
      stopTrash = renderTrash(studioTrash);
      return;
    }
    let result;
    try {
      result = trash
        ? { entries: await api('POST', `${base()}/trash`, {}, { signal }) }
        : project ? await api('GET', `${projectBase()}?${new URLSearchParams({
          ...order, ...(folder() ? { parent: folder() } : {}), ...(after ? { after } : {}) })}`, undefined, { signal })
        : await api('POST', `${base()}/list?${new URLSearchParams({
          ...order, ...(after ? { after } : {}), ...(server()?.section ? { section: server().section } : {}) })}`, { path: state.path }, { signal });
    } catch (err) {
      if (!signal.aborted && version === loadVersion) say(words(err), 'error');
      return;
    }
    if (signal.aborted || version !== loadVersion) return;
    const entries = fileOrder && !paginated && !trash ? sortFileEntries(result.entries, fileOrder) : result.entries;
    if (quickResults && project) {
      quickResults = false;
      const results = entries.find(entry => entry.chat_results);
      if (results) {
        state.folders.push({ id: results.id, name: results.name });
        return load();
      }
    }
    const rows = entries.map((entry) => {
      const row = project ? projectRow(entry) : local ? studioRow(entry) : trash ? trashRow(entry) : entryRow(entry);
      return trash || (entry.from_chat && entry.dir) ? row : selectable(row, remote ? { ...entry, path: join(state.path, entry.name) } : entry);
    });
    if (retained) for (const [input, item] of choices) input.checked = retained.has(item.id);
    if (after) list.append(...rows);
    else list.replaceChildren(...(rows.length ? rows
      : [el('li', { class: 'muted', id: 'myfiles-none' }, trash ? tr("Корзина сервера пуста") : tr("Папка пуста"))]));
    next = result.next;
    more.hidden = !next;
    if (quickZip && choices.size && (project || local)) {
      quickZip = false;
      selecting = true;
    }
    paintSelection();
  }

  more.addEventListener('click', async () => {
    more.disabled = true;
    try {
      if (next) await load(next);
    } finally {
      more.disabled = false;
    }
  });

  async function loadLinks() {
    let items;
    try {
      items = await api('GET', '/api/my-files/links', undefined, { signal });
    } catch (err) {
      if (!signal.aborted) say(words(err), 'error');
      return;
    }
    if (signal.aborted) return;
    links.replaceChildren(...(items.length ? items.map((item) => el('li', { class: 'agent session myfiles-link-item', 'data-id': item.id },
      el('div', { class: 'session-info' }, el('b', {}, item.name),
        el('p', { class: 'muted small' }, [item.server, tr("действует до {0}", moment(item.expires))].join(' · '))),
      el('div', { class: 'session-actions' },
        item.url ? button(tr("Копировать"), { class: 'btn btn-sm' }, () => act(async () => {
          await navigator.clipboard.writeText(item.url);
          say(tr("Скопировано"), 'ok');
        })) : null,
        button(tr("Отозвать"), { class: 'btn btn-sm btn-danger', 'aria-label': tr("Отозвать: {0}", item.name) },
        () => act(async () => {
          await api('DELETE', `/api/my-files/links/${encodeURIComponent(item.id)}`, undefined, { signal });
          fresh.hidden = true;
          await loadLinks();
        }, tr("Ссылка отозвана: {0}", item.name))))))
      : [el('li', { class: 'muted', id: 'myfiles-links-none' }, tr("Действующих ссылок нет"))]));
  }

  async function share(path, name) {
    const made = await api('POST', `${base()}/links`, { path }, { signal });
    const input = el('input', { class: 'input', id: 'myfiles-link-url', readonly: true, value: made.url });
    const copy = button(tr("Копировать"), { class: 'btn btn-sm', id: 'myfiles-link-copy' }, async () => {
      input.select();
      try {
        await navigator.clipboard.writeText(made.url);
        say(tr("Ссылка скопирована"), 'ok');
      } catch {
        say(tr("Скопируйте ссылку из поля"), 'error');
      }
    });
    fresh.replaceChildren(el('p', {}, tr("Ссылка на «{0}» действует до {1}. Она видна только сейчас — скопируйте её.", name, moment(made.expires))),
      el('p', { class: 'muted small', id: 'myfiles-link-note' }, tr("Ссылка ведёт к этому файлу: если его заменить или изменить, она перестанет открываться — тогда создайте новую.")),
      el('div', { class: 'row' }, input, copy));
    fresh.hidden = false;
    await loadLinks();
  }

  async function zip(path) {
    const target = base();
    await act(async () => {
      const { entries, zip_exclude } = await api('POST', target + '/list', { path }, { signal });
      if (target !== base() || signal.aborted) return;
      const total = el('p', {role:'status'});
      const download = button(tr("Скачать ZIP"), {class:'btn btn-accent'});
      const items = entries.map(entry => {
        const input = el('input', {type:'checkbox', checked:true, disabled:!zip_exclude || null});
        const label = el('label', {class:'check'}, input,
          el('span', {}, entry.name + (entry.dir ? '/' : '') + ' · ' + sizeText(entry.size)));
        return {entry, input, label};
      });
      const update = () => {
        const chosen = items.filter(item => item.input.checked);
        total.textContent = tr("Данные в архиве · {0}", sizeText(chosen.reduce((sum, item) => sum + item.entry.size, 0)));
        download.disabled = items.length > 0 && !chosen.length;
      };
      for (const {input} of items) input.addEventListener('change', update);
      update();
      const dialog = openDialog(host, {id:'myfiles-zip-preview', title:tr("Состав ZIP"),
        body:[total, el('div', {class:'stack'}, ...items.map(item => item.label))], actions:[download]});
      download.addEventListener('click', () => {
        dialog.close();
        pack(target, path, items.filter(item => !item.input.checked).map(item => item.entry.name));
      });
    });
  }

  async function pack(target, path, exclude) {
    await act(async () => {
      say(tr("Собираю ZIP…"));
      const made = await api('POST', target + '/zip', { path, exclude }, { signal });
      fetchFile(made.url, `${path.split('/').pop() || 'files'}.zip`);
      say(tr("ZIP готов: {0}", sizeText(made.size)), 'ok');
    });
  }

  async function uploadOne(file, path, url, { chunk, max_upload: limit }, target) {
    if (file.size > limit) throw new Error(tr("Файл «{0}» больше предела сервера ({1})", file.name, sizeText(limit)));
    const checksum = await uploadChecksum(file, signal);
    const uploadId = crypto.randomUUID().replaceAll('-', '');
    const send = (body, range) => api('PUT', `${url}/upload`, body, { signal, headers: {
      'content-type': 'application/octet-stream', 'x-studio-name': encodeURIComponent(path), 'content-range': range,
      'x-studio-upload-id': uploadId, 'x-studio-upload-checksum': checksum } });
    if (!file.size) {
      await send(new Blob([]), 'bytes */0');
      return;
    }
    let start = 0;
    let corrections = 0;
    while (start < file.size) {
      const end = Math.min(start + chunk, file.size) - 1;
      for (let tries = 1; ; tries += 1) {
        try {
          const reply = await send(file.slice(start, end + 1), `bytes ${start}-${end}/${file.size}`);
          if (!Number.isSafeInteger(reply.size) || reply.size < end + 1 || reply.size > file.size
              || reply.done !== (reply.size === file.size)) throw new Error(tr("Сервер MCP не принял кусок"));
          start = reply.done ? file.size : reply.size;
          corrections = 0;
          break;
        } catch (err) {
          if (signal.aborted) throw err;
          const offset = err.detail?.size;
          if (err.code === 'gap' && Number.isSafeInteger(offset) && offset >= 0 && offset < file.size
              && offset !== start && corrections < RETRIES) {
            start = offset;
            corrections += 1;
            break;
          }
          if (tries >= RETRIES || !unknownOutcome(err)) throw err;
        }
      }
      if (target === place()) say(tr("Загрузка «{0}»: {1}%", file.name, Math.floor((start * 100) / file.size)));
    }
  }

  let uploading = false;
  const uploadButtons = [uploadFiles, uploadFolder, projectUpload, projectImport];
  const canUpload = () => !trash && !uploading && (state.project ? writable() : server()?.sid > 0);
  document.addEventListener('studio-before-auto-refresh', (event) => {
    if (uploading || activeUpload) event.preventDefault();
  }, { signal });
  async function receive(files, project, directory) {
    if (!files.length || !canUpload()) return;
    const target = place();
    const source = server();
    const url = project ? projectBase() : base();
    const root = project ? folder() : state.path;
    uploading = true;
    const report = { saved: [], failed: [], pending: [], unsent: [] };
    const upload = activeUpload = { hash: location.hash, state: history.state, files, report };
    uploadButtons.forEach((control) => { control.disabled = true; });
    say('');
    try {
      const failures = await uploadFileTree(files, { root, directory, signal, report,
        ensureFolder: async (parent, name) => {
          if (project) return (await createProjectFolder(url, name, parent, signal, true)).id;
          const path = join(parent, name);
          await api('POST', `${url}/mkdir`, { path }, { signal });
          return path;
        },
        upload: (parent, name, file) => {
          if (target === place()) say(tr("Загружаю {0}…", file.name));
          return project ? uploadProjectFile(url, file, name, parent, signal)
            : uploadOne(file, join(parent, name), url, source, target);
        },
      });
      if (signal.aborted || target !== place()) return;
      await load();
      if (target === place()) say([tr("Загружено файлов: {0}", files.length - failures.length), ...failures].join('\n'),
        failures.length ? 'error' : 'ok');
    } finally {
      if (activeUpload === upload) activeUpload = null;
      if (signal.aborted) interrupted(report);
      uploading = false;
      uploadButtons.forEach((control) => { control.disabled = false; });
    }
  }
  for (const [input, project, directory] of [[picker, false, false], [dirPicker, false, true],
    [projectPicker, true, false], [projectDirPicker, true, true]]) input.addEventListener('change', () => {
    const files = [...input.files];
    input.value = '';
    receive(files, project, directory);
  });
  dropFiles(browser, (files) => receive(files, Boolean(state.project), false), canUpload);

  function mkdirDialog() {
    const input = el('input', { class: 'input', id: 'myfiles-folder-name', maxlength: '255', autocomplete: 'off' });
    const fail = el('p', { class: 'error', 'aria-live': 'polite' });
    const yes = button(tr("Создать"), { class: 'btn btn-accent solid', id: 'myfiles-folder-create' });
    const dialog = openDialog(host, { id: 'myfiles-folder-dialog', title: tr("Новая папка"), actions: [yes],
      body: [field(tr("Имя папки"), input, 'name'), fail] });
    const submit = async () => {
      const name = input.value.trim();
      if (!name || name.includes('/') || name === '.' || name === '..') {
        fail.textContent = tr("Введите имя папки без «/»");
        return;
      }
      yes.disabled = true;
      try {
        await api('POST', `${base()}/mkdir`, { path: join(state.path, name) }, { signal });
        dialog.close();
        await load();
      } catch (err) {
        if (signal.aborted) return;
        fail.textContent = words(err);
        yes.disabled = false;
      }
    };
    yes.addEventListener('click', submit);
    input.addEventListener('keydown', (event) => {
      if (event.key === 'Enter') {
        event.preventDefault();
        submit();
      }
    });
    input.focus();
  }

  (async () => {
    if (trash) load();
    try {
      const [available, projects] = await Promise.all([
        api('GET', '/api/my-files/servers?sections=true', undefined, { signal, unlock: !trash }),
        trash ? null : api('GET', PROJECTS_API, undefined, { signal }),
      ]);
      if (signal.aborted) return;
      if (trash) {
        state.servers = [studio, ...available.filter(server => !server.local)];
      } else {
        state.projects = projects.items;
        createProject.disabled = false;
        const extra = available.flatMap((s) => s.local
          ? (s.sections || []).filter((section) => !['photo', 'video'].includes(section)).map(mediaSection) : [s]);
        state.servers = [...mainSections, ...extra, linksSection];
        if (state.sid === 'projects') state.project = state.projects.find((item) => item.id === ctx.query.get('p')) || null;
      }
    } catch (err) {
      if (!signal.aborted && (!trash || err.status !== 423)) say(words(err), 'error');
      return;
    }
    if (trash) {
      paintTabs();
      return;
    }
    await Promise.all([load(), loadLinks()]);
  })();
}

export function unmount() {
  controller?.abort();
  controller = null;
}
