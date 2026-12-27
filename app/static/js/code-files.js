import { locale, tr } from './i18n.js';
/* Вкладки «Файлы» и «Git» проекта Claude Code (#/code/<aid>/<pid>) — спека 2026-10-28-studio-claude-code-design
 * 6.7, протокол канала §4 (files, read, raw, save, git) и §6 (пути).
 *
 * filesView(host, { aid, pid, name, failed, path, git }) → { open(path), leave(go), dirty(), unmount() }:
 * - путь #code-path (корень — имя проекта, части — к своей папке), дерево #code-files — li[data-path] с сортировкой
 *   на каждом уровне (папки сначала); папки раскрываются на месте, Git помечает файлы и их родителей; на узком экране, пока открыт
 *   файл, список папки скрыт (назад ведёт путь), на широком — рядом;
 *   дерево и содержимое файла прокручиваются независимо в пределах рабочей области;
 * - текстовый — #code-editor и «Сохранить» (#code-save): PUT …/file с version открытого — файл изменился на
 *   машине (его мог поправить Claude) — 409 conflict и слова в #code-file-status, на машине ничего не
 *   затирается; файл читается заново, #code-conflict сравнивает версии и даёт взять версию компьютера, сохранить
 *   свою поверх (с прочитанным version) или скопировать свою; textarea приводит концы строк к \n — у файла с \r\n они возвращаются при сохранении;
 *   «Скачать PDF» — снимок текущего текста, включая несохранённые правки, без записи на компьютере;
 *   .md — «Разметка» / «Исходный» (#code-md-view, markdown.js), сначала разметка
 *   (HTML разметки очищается, пути разрешаются внутри проекта, длинный текст — Worker и кадры по 6 мс);
 *   binary и too_large — слова, файл не открывается;
 * - .pdf — страница картинкой (#code-pdf img из POST …/pdf, число страниц — X-Studio-Pages), «‹» «›» и
 *   «Страница N из M»; прежний blob URL освобождается при смене страницы, файла и уходе;
 * - open(path) — папка файла и сам файл (ссылка «Открыть файл» шага чата); { dir } — только папка после PIN;
 * - текст правлен и не сохранён, а уходят на другой файл, папку (путь, список) или вкладку (leave(go) из
 *   code.js) — окно «Изменения не сохранены»: «Уйти без сохранения» (правка отброшена) или «Остаться»; уход с
 *   уровня проекта и из раздела ловит code.js (dirty, тот же leave), закрытие вкладки — beforeunload;
 * - «Сохранить» получило 409 closed — правка и её version ждут в памяти модуля (edits, ключ aid/pid/путь), а
 *   failed(err, box, path) уводит к PIN; файл, открытый снова (code.js возвращает к нему после PIN), берёт
 *   правку поверх прочитанного с прежним version: изменил его за это время Claude — «Сохранить» скажет
 *   conflict. В хранилище браузера правка не попадает.
 * gitView(host, { git, failed }) → { unmount() }: общий снимок проекта, #code-git — «Ветка», «впереди на N» / «позади на N»
 * (если есть upstream; нулевые не показываются), изменённые файлы (status, path); пусто — «Изменений нет», 409 not_git — «Не
 * репозиторий git».
 * - «Скачать» в «⋯» файла — POST …/files/download (до 10 МиБ), имя — из Content-Disposition, blob и ссылка download;
 *   «Загрузить файл» (#code-upload и «⋯» папки, мост с file_upload) — PUT …/files/upload телом-файлом, путь — заголовком
 *   X-Studio-Name; имя занято (409 exists) — окно «Заменить?», повтор с X-Studio-Replace: 1;
 * - поиск по содержимому (#code-files-search, мост с file_search) — POST …/files/search в открытой папке, список
 *   #code-files-found «файл:строка — фрагмент»; нажатие открывает файл на этой строке (.md — исходный текст);
 *   найденное — только в памяти страницы.
 * failed(err, box, path) — общие отказы раздела из code.js (closed — к PIN этого компьютера, с path — назад к
 * этому файлу, с { dir } — к папке; offline — слова).
 * Пути — только в теле запросов (поэтому чтения — POST): ни в адрес, ни в хранилище браузера; текст машины —
 * только textContent и markdown.js. */
import { onSectionClear } from './section-clear.js';
import { api } from './api.js';
import { dropFiles } from './chat-drop.js';
import { icon as svgIcon } from './icons.js';
import { dateTime } from './time.js';
import { fileMark } from './code-git.js';
import { changeView } from './code-diff.js';
import { codeEditor } from './code-editor.js';
import { fileExtension, fileFormat } from './file-types.js';
import { restoreEndings } from './line-endings.js';
import { renderProjectMarkdown } from './code-markdown.js';
import { button, el, field, openDialog, plural, words } from './ui.js';

const SAVED = tr("Сохранено");
const CONFLICT = tr("Файл изменился на компьютере — сравните версии и выберите, какую оставить");
const TOO_LARGE = tr("Файл больше 2 МиБ — не открывается");
const PREVIEW_TOO_LARGE = tr("Файл больше 50 МиБ — не открывается");
const PREVIEW_PAGE = 64 * 1024;
const BINARY = tr("Двоичный файл — не открывается");
const OFFICE = /\.(?:docx?|odt|rtf|xlsx?|ods|pptx?|odp)$/i;
const WEB_FILE = /\.(?:html?|svg)$/i;
const MARKDOWN = /\.(?:md|markdown|mdown)$/i;
const RASTER_IMAGE = /\.(?:png|jpe?g|webp|gif)$/i;
const workspaces = new Map();
onSectionClear('chat', () => {
  for (const key of workspaces.keys()) if (key.startsWith('project/')) workspaces.delete(key);
});
document.addEventListener('studio-code-clear', () => {
  for (const key of workspaces.keys()) if (!key.startsWith('project/')) workspaces.delete(key);
});
const NO_CHANGES = tr("Изменений нет");
const NOT_GIT = tr("Не репозиторий git");
const UPLOAD_MAX = 10 * 1024 * 1024;   // предел `raw` моста: файл больше 10 МиБ не загружается и не скачивается

function fileIcon(item) {
  const { kind, icon } = item.dir ? { kind: 'folder', icon: 'folder' } : fileFormat(item.name);
  return el('span', { class: 'code-file-icon', 'data-kind': kind, 'aria-hidden': 'true' }, svgIcon(icon));
}

function parentOf(path) {
  const cut = path.lastIndexOf('/');
  return cut < 0 ? '' : path.slice(0, cut);
}

function nameOf(path) {
  return path.slice(path.lastIndexOf('/') + 1);
}

function join(dir, name) {
  return dir ? `${dir}/${name}` : name;
}

function fileDate(value) {
  return typeof value === 'number' && Number.isFinite(value) ? dateTime(value,
    { day: '2-digit', month: '2-digit', year: 'numeric', hour: '2-digit', minute: '2-digit' }) : '—';
}

const FILE_COLUMNS = [
  ['name', tr("Имя")], ['ext', tr("Расш.")], ['size', tr("Размер")], ['files', tr("Файлы")], ['folders', tr("Папки")],
  ['created', tr("Создан")], ['modified', tr("Изменён")],
];

/** Правки, чьё сохранение застал 409 closed: `<aid>/<pid>/<путь>` → { text, version }; только память страницы. */
const edits = new Map();
onSectionClear('code', () => edits.clear());

export function filesView(host, { aid, pid, name, failed, path: start = null, git, operations = false, readonly = false,
  upload = false, search = false, studio = null, workspaceKey, phone = false }) {
  const url = `/api/code/agents/${aid}/projects/${pid}`;
  let alive = true;
  let dir = '';
  let listGen = 0;        // старый переход по пути не раскрывает папки после нового
  let fileGen = 0;        // так же — прежнего файла
  let blobUrl = null;
  let reading = null;
  let markdown = null;
  let editing = null;     // открытый текст: { editor, base — текст как прочитан или сохранён, reset() }
  let selected = null;
  let gitFiles = [];
  let gitPaths = null;
  let treeGen = 0;
  const nodes = new Map();
  const directories = new Map();
  const statistics = new Map();
  let statsGen = 0;
  let operating = false;
  let selecting = false;
  let openGeneration = 0;
  const selection = new Set();
  const selectionLimit = 100;
  const workspace = workspaces.get(workspaceKey) || { tabs: new Map(), active: null, sort: null, descending: false };
  if (workspaceKey) workspaces.set(workspaceKey, workspace);
  const collator = new Intl.Collator(locale(), { numeric: true, sensitivity: 'base' });

  const crumbs = el('nav', { id: 'code-path', class: 'code-crumbs code-path', 'aria-label': tr("Путь файла") });
  const calculate = button(tr("Просчитать все подпапки"), { id: 'code-files-calculate', class: 'btn btn-sm', hidden: !!studio,
    title: tr("Размеры и количество файлов и папок во всём проекте, включая вложенные папки") });
  const statsStatus = el('p', { id: 'code-files-stats', class: 'muted small', 'aria-live': 'polite' });
  const list = el('ul', { id: 'code-files', class: 'code-files', role: 'tree', 'aria-label': tr("Файлы проекта") });
  const headers = FILE_COLUMNS.map(([key, label]) => button(label, {
    class: `code-file-column code-file-${key}-column`, 'data-sort': key,
  }, () => orderBy(key, workspace.sort === key && !workspace.descending)));
  const sortPicker = el('select', { class: 'code-file-sort-picker', 'aria-label': tr("Сортировка файлов") },
    ...FILE_COLUMNS.map(([key, label]) => el('option', { value: key }, label)));
  const sortDirection = button(svgIcon('upward'), { class: 'code-file-sort-direction' },
    () => orderBy(sortPicker.value, !workspace.descending));
  sortPicker.addEventListener('change', () => orderBy(sortPicker.value, false));
  const table = el('div', { class: 'code-file-table', tabindex: '0', role: 'region', 'aria-label': tr("Сведения о файлах") },
    el('div', { class: 'code-file-columns' }, ...headers,
      el('div', { class: 'code-file-sort-compact' }, sortPicker, sortDirection)), list);
  directories.set('', { group: list, loaded: false, pending: null });
  const listError = el('p', { id: 'code-files-error', class: 'error', 'aria-live': 'polite' });
  const file = el('section', { id: 'code-file', class: 'code-file', tabindex: '0',
    'aria-label': tr("Открытый файл"), hidden: true });
  const uploadInput = el('input', { type: 'file', id: 'code-upload-input', hidden: true, tabindex: '-1', multiple: !!studio });
  const uploadButton = button(tr("Загрузить файл"), { id: 'code-upload', class: 'btn btn-sm', hidden: !upload,
    title: studio ? null : tr("Положить файл с этого устройства в открытую папку, до 10 МиБ") }, () => pickUpload(dir));
  const folderInput = studio && el('input', { type: 'file', id: 'chat-project-files-directory', hidden: true,
    webkitdirectory: true, multiple: true });
  const importButton = studio && button(tr("Импортировать папку"), { id: 'chat-project-files-import', class: 'btn btn-sm',
    hidden: !upload }, () => pickUpload(dir, folderInput));
  const archive = studio && el('a', { id: 'chat-project-files-zip', class: 'btn btn-sm', href: studio.archiveUrl(''),
    download: '' }, tr("Скачать ZIP"));
  const newFile = button(tr("Новый файл"), { id: 'code-new-file', class: 'btn btn-sm', hidden: !operations && !(studio && upload) },
    () => operationDialog('create_file', dir));
  const newFolder = button(tr("Новая папка"), { id: 'code-new-folder', class: 'btn btn-sm', hidden: !operations && !(studio && upload) },
    () => operationDialog('create_dir', dir));
  const select = button(tr("Выбрать файлы и папки"), { id: 'code-files-select', class: 'btn btn-sm', 'aria-pressed': 'false' }, () => {
    selecting = !selecting;
    selection.clear();
    paintSelection();
  });
  const selectAll = button(tr("Выбрать все в папке"), { class: 'btn btn-sm' }, () => {
    for (const node of folderEntries()) {
      if (selection.size >= selectionLimit) break;
      selection.add(node.path);
    }
    paintSelection();
  });
  const downloadSelection = button(tr("Скачать выбранные"), { class: 'btn btn-sm' }, () => batchDownload());
  const deleteSelection = button(tr("Удалить выбранные"), { class: 'btn btn-sm btn-danger' }, () => batchDelete());
  const selectionCount = el('span', { class: 'muted small', 'aria-live': 'polite' });
  const selectionBar = el('div', { class: 'code-files-create code-files-selection', hidden: true },
    selectionCount, selectAll, downloadSelection, deleteSelection);
  const uploadStatus = el('p', { id: 'code-upload-status', class: 'muted small', 'aria-live': 'polite' });
  const importReport = studio ? el('div', { class: 'small', 'aria-live': 'polite' }) : null;
  const create = el('div', { class: 'code-files-create' }, select, newFile, newFolder, uploadButton, uploadInput,
    ...(studio ? [importButton, folderInput, archive, studio.allFiles] : []));
  const searchLabel = studio ? tr("Найти по имени файла") : tr("Найти в файлах папки");
  const searchInput = el('input', { id: 'code-files-search', class: 'input', type: 'search', maxlength: '200',
    placeholder: searchLabel, 'aria-label': searchLabel, autocomplete: 'off',
    autocapitalize: 'off', spellcheck: 'false' });
  const searchButton = button(tr("Найти"), { type: 'submit', id: 'code-files-search-go', class: 'btn btn-sm' });
  const searchForm = el('form', { class: 'code-files-search', role: 'search', hidden: !search }, searchInput, searchButton);
  const found = el('div', { id: 'code-files-found', class: 'code-files-found', 'aria-live': 'polite' });
  const tabs = el('div', { class: 'code-tabbar file-tabbar', role: 'tablist', 'aria-label': tr("Открытые файлы") });
  const closeAllLabel = tr("Закрыть все открытые файлы");
  const closeAll = button(svgIcon('close-tabs'), { id: 'code-close-all-files', class: 'code-tab-close',
    'aria-label': closeAllLabel, title: closeAllLabel }, () => leave(() => {
    openGeneration += 1;
    listGen += 1;
    workspace.tabs.clear();
    workspace.active = null;
    closeFile();
    showPath(dir, false);
    paintTabs();
    table.focus({ preventScroll: true });
  }));
  const tabStrip = el('div', { class: 'file-tabs', hidden: true }, tabs, closeAll);
  file.setAttribute('role', 'tabpanel');
  const view = el('div', { class: 'code-files-view' }, el('div', { class: 'code-files-toolbar' }, crumbs, create, calculate),
    searchForm, studio?.index, found, selectionBar, tabStrip, statsStatus, uploadStatus, importReport, listError,
    el('div', { class: 'code-files-workspace' }, table, file));
  host.replaceChildren(view);
  paintSort();

  const contains = (parent, path) => path != null && (path === parent || path.startsWith(`${parent}/`));
  const childPath = (parent, item) => join(parent, studio ? item.id : item.name);
  const labelPath = (path) => {
    if (!studio) return path;
    return (path ? path.split('/') : []).map((_, index, parts) => nodes.get(parts.slice(0, index + 1).join('/'))?.item.name)
      .filter(Boolean).join('/');
  };
  const canWrite = (path) => upload && !nodes.get(path)?.item.from_chat;
  const paintWrite = () => {
    paintSelection();
    if (!studio) return;
    for (const control of [newFile, newFolder, uploadButton, importButton]) control.disabled = operating || !canWrite(dir);
    archive.href = studio.archiveUrl(nameOf(dir));
    archive.setAttribute('aria-disabled', String(operating));
    studio.allFiles.setAttribute('aria-disabled', String(operating));
  };
  archive?.addEventListener('click', (event) => {
    event.preventDefault();
    projectArchive(archive.href);
  });

  function folderEntries() {
    return Array.from(directories.get(dir)?.group.children || [], (row) => nodes.get(row.dataset.path))
      .filter((node) => node?.check);
  }

  function paintSort() {
    const arrow = workspace.descending ? 'downward' : 'upward';
    const direction = workspace.descending ? tr("По убыванию") : tr("По возрастанию");
    for (const [index, header] of headers.entries()) {
      const [key, label] = FILE_COLUMNS[index];
      const active = key === workspace.sort;
      header.setAttribute('aria-pressed', String(active));
      header.setAttribute('aria-label', active ? `${label} · ${direction}` : label);
      header.replaceChildren(label, svgIcon(active ? arrow : 'sort'));
    }
    sortPicker.value = workspace.sort || 'name';
    sortDirection.setAttribute('aria-label', direction);
    sortDirection.title = direction;
    sortDirection.replaceChildren(svgIcon(arrow));
  }

  function sortNodes(left, right) {
    if (left.item.dir !== right.item.dir) return left.item.dir ? -1 : 1;
    const a = left.sortValues[workspace.sort], b = right.sortValues[workspace.sort];
    if ((a == null) !== (b == null)) return a == null ? 1 : -1;
    const order = a == null ? 0 : typeof a === 'number' ? a - b : collator.compare(a, b);
    const sign = workspace.descending ? -1 : 1;
    return sign * order || collator.compare(left.item.name, right.item.name);
  }

  function sortDirectory({ group }) {
    const children = [...group.children].filter((row) => row.dataset.path !== undefined);
    const ordered = [...children].sort((a, b) => sortNodes(nodes.get(a.dataset.path), nodes.get(b.dataset.path)));
    if (ordered.every((row, index) => row === children[index])) return;
    const active = group.contains(document.activeElement) ? document.activeElement : null;
    const note = group.querySelector(':scope > .code-tree-note');
    for (const row of ordered) group.insertBefore(row, note);
    active?.focus({ preventScroll: true });
  }

  function orderBy(key, descending) {
    workspace.sort = key;
    workspace.descending = descending;
    paintSort();
    for (const directory of directories.values()) sortDirectory(directory);
  }

  function paintTabs() {
    const paths = [...workspace.tabs.keys()];
    tabStrip.hidden = !paths.length;
    tabs.replaceChildren(...paths.map((path, index) => {
      const title = workspace.tabs.get(path);
      const active = path === workspace.active;
      const close = button(svgIcon('x'), { class: 'code-tab-close', tabindex: '-1', 'aria-label': tr("Закрыть вкладку") },
        () => closeTab(path));
      const tab = el('div', { class: 'code-tab', role: 'tab', 'aria-selected': String(active),
        'aria-controls': 'code-file', tabindex: active || (!workspace.active && index === 0) ? '0' : '-1' },
      el('span', { class: 'code-tab-title', title }, title), close);
      const activate = () => {
        if (path !== workspace.active || file.hidden) leave(() => open(path));
      };
      tab.addEventListener('click', (event) => { if (!close.contains(event.target)) activate(); });
      tab.addEventListener('keydown', (event) => {
        if (event.target !== tab) return;
        const keys = { ArrowLeft: (index + paths.length - 1) % paths.length,
          ArrowRight: (index + 1) % paths.length, Home: 0, End: paths.length - 1 };
        if (Object.hasOwn(keys, event.key)) tabs.children[keys[event.key]]?.focus();
        else if (event.key === 'Delete') closeTab(path);
        else if (event.key === 'Enter' || event.key === ' ') activate();
        else return;
        event.preventDefault();
      });
      return tab;
    }));
    tabs.querySelector('[aria-selected="true"]')?.scrollIntoView({ block: 'nearest', inline: 'nearest' });
  }

  function closeTab(path) {
    if (path !== workspace.active) {
      workspace.tabs.delete(path);
      paintTabs();
      return;
    }
    leave(() => {
      const paths = [...workspace.tabs.keys()];
      const index = paths.indexOf(path);
      workspace.tabs.delete(path);
      workspace.active = paths[index + 1] ?? paths[index - 1] ?? null;
      if (workspace.active) open(workspace.active);
      else {
        closeFile();
        showPath(dir, false);
        paintTabs();
      }
    });
  }

  function paintSelection() {
    const selectable = folderEntries();
    const paths = new Set(selectable.map((node) => node.path));
    for (const path of selection) if (!paths.has(path)) selection.delete(path);
    select.setAttribute('aria-pressed', String(selecting));
    selectionBar.hidden = !selecting;
    view.classList.toggle('selecting-files', selecting);
    selectionCount.textContent = tr("Выбрано файлов и папок: {0} из {1}", selection.size, selectable.length);
    if (selectable.length > selectionLimit) selectionCount.textContent += ` ${tr("За один раз можно выбрать до {0} файлов и папок.", selectionLimit)}`;
    select.disabled = operating;
    selectAll.disabled = operating || selection.size >= Math.min(selectable.length, selectionLimit);
    downloadSelection.disabled = operating || !selection.size;
    deleteSelection.hidden = !(studio ? canWrite(dir) : operations);
    deleteSelection.disabled = operating || !selection.size;
    for (const node of nodes.values()) {
      if (!node.check) continue;
      node.check.hidden = !selecting || !paths.has(node.path);
      node.check.checked = selection.has(node.path);
      node.check.disabled = operating || (!node.check.checked && selection.size >= selectionLimit);
    }
  }

  function downloadLink(href, name) {
    const link = el('a', { href, download: name, hidden: true });
    view.append(link);
    link.click();
    link.remove();
  }

  function downloadBlob(blob, name) {
    const href = URL.createObjectURL(blob);
    downloadLink(href, name);
    setTimeout(() => URL.revokeObjectURL(href), 60_000);
  }

  async function projectArchive(href) {
    if (operating) return;
    operating = true;
    paintWrite();
    listError.textContent = '';
    try {
      const { url } = await studio.checkArchive(href);
      if (alive) downloadLink(url, '');
    } catch (err) {
      refuse(err, listError, null);
    } finally {
      operating = false;
      if (alive) paintWrite();
    }
  }

  async function batchDownload() {
    if (operating || !selection.size) return;
    const paths = [...selection];
    if (studio) {
      return projectArchive(studio.archiveUrl(nameOf(dir), paths.map(nameOf)));
    }
    operating = true;
    paintWrite();
    try {
      const directories = paths.filter((path) => nodes.get(path)?.item.dir);
      const response = await api('POST', `${url}/files/archive`, { paths, directories });
      const blob = await response.blob();
      if (!alive) return;
      downloadBlob(blob, 'files.zip');
    } catch (err) {
      refuse(err, listError, null);
    } finally {
      operating = false;
      if (alive) paintWrite();
    }
  }

  function batchDelete() {
    if (operating || !selection.size) return;
    const paths = [...selection];
    const discardsEdit = () => dirty() && paths.some((path) => contains(path, selected));
    if (discardsEdit()) {
      listError.textContent = tr("Сначала сохраните изменения открытого файла");
      return;
    }
    const submit = button(tr("Удалить"), { class: 'btn btn-danger' });
    const folders = paths.filter((path) => nodes.get(path)?.item.dir).length;
    const summary = folders ? tr("Будут удалены выбранные файлы ({0}) и папки ({1}) со всем содержимым без возможности отмены.",
      paths.length - folders, folders) : tr("Будут удалены выбранные файлы ({0}).", paths.length);
    const dialog = openDialog(host, { id: 'code-file-selection-delete', title: tr("Удалить выбранные"),
      body: [el('p', {}, summary)], actions: [submit], guard: () => !operating });
    submit.addEventListener('click', async () => {
      if (operating || !alive) return;
      if (discardsEdit()) {
        dialog.close();
        listError.textContent = tr("Сначала сохраните изменения открытого файла");
        return;
      }
      operating = true;
      submit.disabled = true;
      paintWrite();
      const removed = new Set();
      let refresh = false;
      try {
        if (studio) {
          await studio.removeSelection(paths.map(nameOf));
          paths.forEach((path) => removed.add(path));
        } else {
          for (const path of paths) {
            if (nodes.get(path)?.item.dir) refresh = true;
            await api('POST', `${url}/files/operate`, { operation: 'delete', path });
            removed.add(path);
          }
        }
      } catch (err) {
        refuse(err, listError, null);
      } finally {
        dialog.close();
        operating = false;
        if (alive) {
          const removedPaths = [...removed];
          const wasRemoved = (value) => removedPaths.some((path) => contains(path, value));
          const removedOpen = removedPaths.find((path) => contains(path, selected));
          if (removedOpen) {
            dir = parentOf(removedOpen);
            closeFile();
            workspace.active = null;
            showPath(dir, false);
          }
          for (const path of removed) selection.delete(path);
          for (const path of workspace.tabs.keys()) if (wasRemoved(path)) workspace.tabs.delete(path);
          if (wasRemoved(workspace.active)) workspace.active = null;
          paintTabs();
          const error = listError.textContent;
          if (removed.size || refresh) {
            clearStats();
            if (refresh) for (const path of paths) {
              if (!removed.has(path) && directories.get(path)?.loaded) loadDir(path, true);
            }
            await loadDir(parentOf(paths[0]), true);
            git?.refresh(true);
            if (error) listError.textContent = error;
          }
          paintWrite();
        }
      }
    });
  }

  async function refreshTree(operation, path, destination) {
    const remap = (value) => {
      if (!contains(path, value) || operation.startsWith('create_')) return value;
      return operation === 'move' ? destination + value.slice(path.length) : parentOf(path);
    };
    const expanded = [...nodes.values()].filter((node) => node.li.getAttribute('aria-expanded') === 'true')
      .filter((node) => operation !== 'delete' || !contains(path, node.path)).map((node) => remap(node.path));
    const currentDir = remap(dir);
    const movedFile = selected && contains(path, selected) && operation === 'move' ? remap(selected) : null;
    if (operation === 'delete') {
      for (const tab of workspace.tabs.keys()) if (contains(path, tab)) workspace.tabs.delete(tab);
      if (contains(path, selected)) {
        closeFile();
        workspace.active = null;
      }
    } else if (operation === 'move') {
      workspace.tabs = new Map([...workspace.tabs].map(([tab, title]) => [remap(tab), tab === path ? nameOf(destination) : title]));
      workspace.active = workspace.active && remap(workspace.active);
    }
    paintTabs();
    treeGen += 1;
    listGen += 1;
    nodes.clear();
    directories.clear();
    list.replaceChildren();
    directories.set('', { group: list, loaded: false, pending: null });
    clearStats();
    dir = currentDir;
    if (!movedFile) showPath(selected || dir, !!selected);
    if (!(await loadDir('')) || !alive) return;
    for (const target of [...expanded, currentDir, ...(movedFile ? [parentOf(movedFile)] : [])]) {
      const parts = target.split('/').filter(Boolean);
      for (let i = 1; i <= parts.length; i += 1) {
        const node = nodes.get(parts.slice(0, i).join('/'));
        if (!node?.item.dir) break;
        expand(node, true);
        if (!(await loadDir(node.path)) || !alive) return;
      }
    }
    dir = currentDir;
    if (movedFile) openFile(movedFile);
    else showPath(selected || dir, !!selected);
    git?.refresh(true);
  }

  function operationDialog(action, path, isDir = false) {
    if (!alive || operating) return;
    const creating = action.startsWith('create_');
    const moving = action === 'rename' || action === 'move';
    const deleting = action === 'delete';
    const title = { create_file: tr("Новый файл"), create_dir: tr("Новая папка"), rename: tr("Переименовать"),
      move: tr("Переместить"), delete: tr("Удалить") }[action];
    const input = el('input', { id: 'code-file-operation-path', class: 'input', maxlength: '1024',
      autocomplete: 'off', autocapitalize: 'off', spellcheck: 'false' });
    const text = studio && action === 'create_file' ? el('textarea', { class: 'input', rows: '6', spellcheck: 'false' }) : null;
    input.value = action === 'rename' ? nameOf(path) : moving ? path : '';
    const error = el('p', { id: 'code-file-operation-error', class: 'error', 'aria-live': 'polite' });
    const submit = button(title, { id: 'code-file-operation-submit', class: `btn ${deleting ? 'btn-danger' : 'btn-accent'}` });
    const label = labelPath(path);
    const body = [el('p', { class: 'code-operation-source' }, creating ? tr("Папка: {0}", label || name || tr("Проект")) : label)];
    if (deleting) body.push(el('p', {}, isDir ? tr("Папка и всё её содержимое будут удалены без возможности отмены.")
      : tr("Файл будет удалён без возможности отмены.")));
    else body.push(field(moving && action !== 'rename' ? tr("Новый путь от корня проекта, включая имя") : tr("Имя"), input),
      el('p', { class: 'muted small' }, studio || action === 'rename' ? tr("Введите имя без пути.")
        : tr("Разделитель папок — /. Родительская папка должна существовать.")));
    if (text) body.push(field(tr("Содержимое файла"), text));
    body.push(error);
    const dialog = openDialog(host, { id: 'code-file-operation', title, body, actions: [submit] });
    if (!deleting) { input.focus(); if (action === 'rename') input.select(); }
    input.addEventListener('keydown', (event) => {
      if (event.key === 'Enter') { event.preventDefault(); submit.click(); }
    });
    submit.addEventListener('click', async () => {
      if (operating || !alive) return;
      const value = input.value;
      if (!deleting && (!value || action === 'rename' && value.includes('/'))) {
        error.textContent = tr("Введите корректное имя или путь");
        return;
      }
      if (!creating && contains(path, selected) && dirty()) {
        error.textContent = tr("Сначала сохраните изменения открытого файла");
        return;
      }
      const operation = action === 'rename' ? 'move' : action;
      const source = creating ? join(path, value) : path;
      const destination = action === 'rename' ? join(parentOf(path), value) : moving ? value : null;
      operating = true;
      paintWrite();
      submit.disabled = true;
      dialog.querySelector('.dialog-close').disabled = true;
      const preventCancel = (event) => event.preventDefault();
      dialog.addEventListener('cancel', preventCancel);
      error.textContent = '';
      try {
        if (studio) {
          if (deleting) await studio.remove(nameOf(path));
          else if (text) await studio.create(value, nameOf(path), text.value);
          else await studio.mkdir(value, nameOf(path));
        } else await api('POST', `${url}/files/operate`, { operation, path: source, destination });
        dialog.close();
        if (alive) await refreshTree(operation, studio && creating ? path : source, destination);
      } catch (err) {
        if (!alive) return;
        if (err.code === 'closed') { dialog.close(); refuse(err, listError, null); }
        else {
          error.textContent = words(err);
          // При частичном удалении обновить сведения, оставив открытый текст на месте.
          if (deleting) { clearStats(); for (const target of directories.keys()) loadDir(target, true); }
        }
      } finally {
        operating = false;
        paintWrite();
        submit.disabled = false;
        dialog.querySelector('.dialog-close').disabled = false;
        dialog.removeEventListener('cancel', preventCancel);
      }
    });
  }

  /** В «⋯» есть хоть одно действие: скачать файл, загрузить в папку или изменить. */
  const hasActions = (isDir, path) => operations || !isDir || canWrite(path);

  function actionsMenu(path, isDir) {
    if (operating || !hasActions(isDir, path)) return;
    const actions = operations ? [['rename', tr("Переименовать")], ['move', tr("Переместить")], ['delete', tr("Удалить")]] : [];
    if (isDir && operations) actions.unshift(['create_file', tr("Новый файл")], ['create_dir', tr("Новая папка")]);
    if (studio && canWrite(path)) {
      if (isDir) actions.push(['create_file', tr("Новый файл")], ['create_dir', tr("Новая папка")]);
      actions.push(['delete', tr("Удалить")]);
    }
    if (isDir && canWrite(path)) actions.unshift(['upload', tr("Загрузить файл")]);
    if (!isDir) actions.unshift(['download', tr("Скачать")]);
    const choices = el('div', { class: 'code-file-actions' });
    const dialog = openDialog(host, { id: 'code-file-actions', title: nodes.get(path)?.item.name || nameOf(path),
      body: [choices], cancelText: tr("Закрыть") });
    for (const [action, label] of actions) choices.append(button(label, { class: `btn${action === 'delete' ? ' btn-danger' : ''}`,
      'data-action': action }, () => {
      dialog.close();
      if (action === 'download') download(path);
      else if (action === 'upload') pickUpload(path);
      else operationDialog(action, path, isDir);
    }));
  }

  /** Файл до 10 МиБ — на устройство: байты — blob в памяти страницы, имя — последняя часть пути. */
  async function download(path) {
    if (studio) {
      const { download: href, name } = nodes.get(path).item;
      downloadLink(href, name);
      return;
    }
    uploadStatus.textContent = tr("Скачиваю {0}…", nameOf(path));
    listError.textContent = '';
    try {
      const response = await api('POST', `${url}/files/download`, { path });
      const blob = await response.blob();
      if (!alive) return;
      downloadBlob(blob, nameOf(path));
      uploadStatus.textContent = '';
    } catch (err) {
      if (!alive) return;
      uploadStatus.textContent = '';
      refuse(err, listError, null);
    }
  }

  let uploadTarget = '';
  let importRoute = null;

  function showImportReport() {
    const report = studio?.report();
    if (!report || !importReport) return;
    const groups = [[report.saved, tr("Сохранено: {0}", report.saved.length)],
      [report.pending, tr("Загрузка не подтверждена: {0}", report.pending.length)],
      [report.unsent, tr("Не отправлено: {0}", report.unsent.length)],
      [report.failed, tr("Ошибок: {0}", report.failed.length)],
      [report.skipped, tr("Пропущено: {0}", report.skipped.length)]];
    importReport.replaceChildren(...groups.filter(([paths]) => paths.length).map(([paths, label]) =>
      el('details', {}, el('summary', {}, label), el('ul', {}, ...paths.map((path) => el('li', {}, path))))));
  }
  function pickUpload(target, picker = uploadInput) {
    if (!canWrite(target) || operating || !alive) return;
    uploadTarget = target;
    picker.value = '';
    picker.click();
  }
  uploadInput.addEventListener('change', () => {
    if (studio) return sendStudioFiles(uploadTarget, [...uploadInput.files], false);
    const chosen = uploadInput.files?.[0];
    if (chosen) sendUpload(uploadTarget, chosen);
  });
  folderInput?.addEventListener('change', () => sendStudioFiles(uploadTarget, [...folderInput.files], true));
  if (upload) dropFiles(view, (files) => studio ? sendStudioFiles(dir, files, false) : sendUpload(dir, files[0]),
    () => alive && !operating && canWrite(dir));

  async function sendStudioFiles(target, files, directory) {
    if (!files.length || !alive || operating || !canWrite(target)) return;
    operating = true;
    paintWrite();
    listError.textContent = '';
    try {
      let report = null;
      if (directory) {
        const plan = await studio.previewImport(files, nameOf(target));
        if (!plan || !alive) return;
        ({ files, report } = plan);
        importRoute = { hash: location.hash, state: history.state };
        showImportReport();
      }
      const failures = await studio.upload(files, nameOf(target), directory, (file) => {
        uploadStatus.textContent = tr("Загружаю {0}…", file.name);
      }, report);
      if (!alive) return;
      await refreshTree('create_file', target, null);
      if (!alive) return;
      uploadStatus.textContent = tr("Загружено файлов: {0}", files.length - failures.length);
      if (report) showImportReport();
      if (failures.length) listError.textContent = failures.join('\n');
    } catch (err) {
      if (!alive) return;
      uploadStatus.textContent = '';
      refuse(err, listError, null);
    } finally {
      importRoute = null;
      operating = false;
      if (alive) paintWrite();
    }
  }

  /** Файл в папку `target`: имя занято — окно «Заменить?»; заменить открытый правленый файл нельзя. */
  async function sendUpload(target, chosen, replace = false) {
    if (!alive || operating || !canWrite(target)) return;
    const path = join(target, chosen.name);
    listError.textContent = '';
    if (chosen.size > UPLOAD_MAX) {
      listError.textContent = tr("Файл больше 10 МиБ — не загружается");
      return;
    }
    if (replace && path === selected && dirty()) {
      listError.textContent = tr("Сначала сохраните изменения открытого файла");
      return;
    }
    operating = true;
    uploadButton.disabled = true;
    paintWrite();
    uploadStatus.textContent = tr("Загружаю {0}…", chosen.name);
    try {
      await api('PUT', `${url}/files/upload`, chosen, { headers: { 'content-type': 'application/octet-stream',
        'x-studio-name': encodeURIComponent(path), ...(replace ? { 'x-studio-replace': '1' } : {}) } });
      if (!alive) return;
      uploadStatus.textContent = tr("Файл загружен: {0}", path);
      await refreshTree('create_file', path, null);
      if (alive && replace && selected === path) openFile(path);
    } catch (err) {
      if (!alive) return;
      uploadStatus.textContent = '';
      if (err.code === 'exists' && !replace) confirmReplace(target, chosen);
      else refuse(err, listError, null);
    } finally {
      operating = false;
      uploadButton.disabled = false;
      if (alive) paintWrite();
    }
  }

  function confirmReplace(target, chosen) {
    const yes = button(tr("Заменить"), { id: 'code-upload-replace', class: 'btn btn-danger' });
    const dialog = openDialog(host, { id: 'code-upload-exists', title: tr("Файл уже есть"), actions: [yes],
      body: [el('p', {}, phone ? tr("Заменить «{0}»? Копия прежнего файла останется в папке телефона.", chosen.name)
        : tr("В папке уже есть «{0}». Заменить его? Прежний файл не сохранится.", chosen.name))] });
    yes.addEventListener('click', () => {
      dialog.close();
      sendUpload(target, chosen, true);
    });
  }

  let searchGen = 0;
  searchInput.addEventListener('keydown', (event) => {
    if (event.key !== 'Enter' || event.isComposing) return;
    event.preventDefault();
    if (!searchButton.disabled) searchForm.requestSubmit(searchButton);
  });
  /** Поиск строк в файлах открытой папки; найденное — только здесь, нажатие открывает файл на строке. */
  searchForm.addEventListener('submit', async (event) => {
    event.preventDefault();
    const query = searchInput.value.trim();
    const mine = ++searchGen;
    if (!query) {
      found.replaceChildren();
      return;
    }
    const scope = dir;
    searchButton.disabled = true;
    found.replaceChildren(el('p', { class: 'muted small' }, tr("Ищу…")));
    try {
      const result = studio ? await studio.search(query) : await api('POST', `${url}/files/search`, { path: scope, query });
      if (!alive || mine !== searchGen) return;
      const where = scope || name || tr("Проект");
      const summary = studio ? tr("Найдено файлов: {0}", result.items.length)
        : !result.items.length ? tr("В папке «{0}» ничего не найдено.", where)
          : tr("В папке «{0}» найдено строк: {1}.", where, result.items.length);
      const note = el('p', { class: 'muted small' }, summary
        + (result.more ? tr(" Показаны не все — уточните запрос.") : '')
        + (!result.complete ? tr(" Поиск неполный: достигнут предел обхода или часть файлов недоступна.") : ''));
      const rows = result.items.map((item) => {
        const row = el('button', { type: 'button', class: 'code-found-item', 'data-path': item.path,
          'data-line': item.line == null ? null : String(item.line) },
        el('span', { class: 'code-found-path' }, studio ? item.label : `${item.path}:${item.line}`),
        item.text ? el('span', { class: 'code-found-text' }, item.text) : null);
        row.addEventListener('click', () => leave(() => {
          if (studio) found.replaceChildren();
          open(item.path, { refresh: !!studio, line: item.line });
        }));
        return el('li', {}, row);
      });
      if (result.index) {
        const { failed, pending, unsupported, empty } = result.index;
        note.append(' ', tr("Ожидают {0}, ошибки {1}, неподдерживаемые {2}, без текста {3}", pending, failed, unsupported, empty));
        if (failed || pending) {
          const retry = el('button', { type: 'button', class: 'btn btn-sm' }, tr("Повторить поиск"));
          retry.onclick = () => searchForm.requestSubmit(searchButton);
          note.append(' ', retry);
        }
      }
      found.replaceChildren(note, ...(rows.length ? [el('ul', { class: 'code-found-list' }, ...rows)] : []));
    } catch (err) {
      if (!alive || mine !== searchGen) return;
      found.replaceChildren();
      refuse(err, listError, null);
    } finally {
      if (alive && mine === searchGen) searchButton.disabled = false;
    }
  });

  function clearStats() {
    statsGen += 1;
    statistics.clear();
    statsStatus.textContent = '';
    for (const node of nodes.values()) decorate(node);
    sortStats();
  }

  function sortStats() {
    if (!['size', 'files', 'folders'].includes(workspace.sort)) return;
    for (const directory of directories.values()) sortDirectory(directory);
  }

  calculate.addEventListener('click', async () => {
    if (calculate.disabled) return;
    const mine = ++statsGen;
    calculate.disabled = true;
    calculate.textContent = tr("Считаю…");
    statsStatus.textContent = tr("Подсчёт файлов и папок во всём проекте…");
    try {
      const result = await api('POST', `${url}/files/stats`, { path: '' });
      if (!alive || mine !== statsGen) return;
      statistics.clear();
      for (const item of result.items) statistics.set(item.path, item);
      for (const node of nodes.values()) decorate(node);
      sortStats();
      const total = statistics.get('');
      const prefix = result.complete ? tr("Всего:") : tr("Подсчёт неполный — не менее");
      statsStatus.textContent = tr("{0} {1} Б · {2} ", prefix, total.size.toLocaleString(locale()), total.files.toLocaleString(locale()))
        + `${plural(total.files, [tr("файл"), tr("файла"), tr("файлов")])} · ${total.folders.toLocaleString(locale())} `
        + tr("{0}. С учётом вложенных папок.", plural(total.folders, [tr("папка"), tr("папки"), tr("папок")]))
        + tr(" Подсчитано: {0}.", fileDate(result.checked_at))
        + (result.skipped_links ? tr(" Ссылок пропущено: {0}.", result.skipped_links) : '')
        + (!result.complete ? tr(" Достигнут предел обхода или часть записей недоступна.") : '');
    } catch (err) {
      if (alive && mine === statsGen) {
        statsStatus.textContent = words(err);
        if (err.code === 'closed') refuse(err, statsStatus, null);
      }
    } finally {
      if (alive) {
        calculate.disabled = false;
        calculate.textContent = tr("Просчитать все подпапки");
      }
    }
  });

  function refuse(err, box, path) {
    if (!alive) return;
    if (err.code === 'closed') {
      clearStats();
      if (dirty()) editing.keep();
      if (path == null && selected) path = selected;
      treeGen += 1;
      listGen += 1;
      nodes.clear();
      directories.clear();
      list.replaceChildren();
      directories.set('', { group: list, loaded: false, pending: null });
    }
    failed(err, box, path);
  }

  function dropBlob() {
    if (blobUrl) URL.revokeObjectURL(blobUrl);
    blobUrl = null;
  }

  /** Открытый текст правлен и не сохранён. */
  function dirty() {
    return !!editing && editing.editor.value !== editing.base;
  }

  /** Закрытие вкладки и перезагрузка с несохранённой правкой — вопрос браузера. */
  function unload(event) {
    if (!dirty() && !importRoute) return;
    event.preventDefault();
    event.returnValue = '';
  }

  /** Уйти с открытого текста: правка не сохранена — сначала спросить; «Уйти без сохранения» её отбрасывает. */
  function leave(go) {
    if (!dirty()) {
      go();
      return;
    }
    const yes = button(tr("Уйти без сохранения"), { class: 'btn btn-danger', id: 'code-unsaved-leave' });
    const keep = button(tr("Сохранить и перейти"), { class: 'btn btn-accent', id: 'code-unsaved-save' });
    const dialog = openDialog(host, { id: 'code-unsaved', title: tr("Изменения не сохранены"), actions: [yes, keep],
      cancelText: tr("Остаться") });
    keep.onclick = async () => {
      dialog.close();
      const mark = editing;
      if (mark && await mark.save() && alive && editing === mark && !dirty()) go();
    };
    yes.addEventListener('click', () => {
      dialog.close();
      if (!alive) return;
      if (editing) editing.reset();
      go();
    });
  }

  function showPath(path, isFile) {
    const parts = path ? path.split('/') : [];
    const items = [[name || tr("Проект"), '']];
    parts.forEach((part, i) => {
      const target = parts.slice(0, i + 1).join('/');
      items.push([studio ? nodes.get(target)?.item.name || '' : part, target]);
    });
    crumbs.replaceChildren();
    items.forEach(([text, target], i) => {
      if (i) crumbs.append(el('span', { class: 'muted', 'aria-hidden': 'true' }, '›'));
      const last = i === items.length - 1;
      if (last && (isFile || target === dir)) crumbs.append(el('span', { class: 'code-crumb-here' }, text));
      else {
        const go = el('button', { type: 'button', class: 'code-path-link' }, text);
        go.addEventListener('click', () => leave(() => {
          closeFile();
          listDir(target);
        }));
        crumbs.append(go);
      }
    });
    paintWrite();
  }

  function decorate(node) {
    const { path, item, row, badge, li } = node;
    const changes = gitFiles.filter((f) => f.path === path || (item.dir && f.path.startsWith(`${path}/`)));
    const mark = changes.length ? fileMark(changes.find((f) => fileMark(f.status).kind === 'conflict')?.status || changes[0].status) : null;
    row.dataset.git = mark?.kind || '';
    badge.textContent = mark ? item.dir ? '•' : mark.label : '';
    badge.title = mark ? item.dir ? tr("Изменений в папке: {0}", changes.length) : mark.title : '';
    const ext = item.dir ? '' : fileExtension(item.name);
    const recursive = item.dir && (studio ? { ...item, complete: true } : statistics.get(path));
    const counts = recursive || node.counts;
    const numeric = (value) => Number.isFinite(value) ? value : null;
    node.sortValues = { name: item.name, ext: ext || null, size: numeric(item.dir ? recursive?.size : item.size),
      files: numeric(counts?.files), folders: numeric(counts?.folders),
      created: numeric(item.created), modified: numeric(item.modified) };
    const lowerBound = recursive ? !recursive.complete : counts?.truncated;
    const count = (key) => counts ? `${lowerBound ? '≥' : ''}${counts[key].toLocaleString(locale())}` : '—';
    const values = { ext: ext || '—', size: item.dir ? recursive ? count('size') : tr("Папка")
      : Number.isFinite(item.size) ? item.size.toLocaleString(locale()) : '—',
      files: item.dir ? count('files') : '—', folders: item.dir ? count('folders') : '—',
      created: fileDate(item.created), modified: fileDate(item.modified) };
    for (const [key, cell] of Object.entries(node.cells)) {
      cell.textContent = values[key];
      const label = FILE_COLUMNS.find(([column]) => column === key)[1];
      cell.title = `${label}: ${values[key]}${key === 'size' && (!item.dir || recursive) ? tr(" Б") : ''}`;
      if (key === 'files' || key === 'folders' || key === 'size' && recursive) cell.title += recursive
        ? tr(" — включая все вложенные папки") : tr(" — непосредственно в папке, без вложенных папок; после раскрытия");
    }
    row.title = [labelPath(path), ...Object.values(node.cells).map((cell) => cell.title), badge.title].filter(Boolean).join('\n');
    li.setAttribute('aria-label', `${item.name}\n${row.title}`);
    li.setAttribute('aria-selected', String(path === selected));
  }

  const unsubscribeGit = git?.subscribe(({ data }) => {
    if (!data) {
      gitPaths = null;
    }
    gitFiles = (Array.isArray(data?.files) ? data.files : []).filter((f) => typeof f.path === 'string');
    for (const node of nodes.values()) decorate(node);
    const paths = JSON.stringify(gitFiles.map((f) => f.path).sort());
    if (data && gitPaths !== null && gitPaths !== paths) {
      clearStats();
      for (const [path] of directories) {
        if (!path || nodes.get(path)?.li.getAttribute('aria-expanded') === 'true') loadDir(path, true);
      }
    }
    if (data) gitPaths = paths;
  });

  function expand(node, open) {
    node.li.setAttribute('aria-expanded', String(open));
    const directory = directories.get(node.path);
    directory.group.hidden = !open;
    if (!open) return;
    if (file.hidden) {
      dir = node.path;
      showPath(dir, false);
    }
    loadDir(node.path);
  }

  function treeRow(item, parent) {
    const path = childPath(parent, item);
    const chevron = el('span', { class: 'code-file-chevron', 'aria-hidden': 'true' }, item.dir ? '›' : '');
    const badge = el('span', { class: 'code-file-git', 'aria-hidden': 'true' });
    const cells = Object.fromEntries(FILE_COLUMNS.slice(1).map(([key]) => [key,
      el('span', { class: `code-file-meta code-file-${key}`, 'data-column': key })]));
    const row = el('button', { type: 'button', class: `code-file-item${item.dir ? ' dir' : ''}` }, el('span', { class: 'code-file-label' }, chevron,
      fileIcon(item), el('span', { class: 'code-file-name' }, item.name), badge), ...Object.values(cells));
    row.style.setProperty('--tree-depth', String(path.split('/').length - 1));
    const li = el('li', { 'data-name': item.name, 'data-path': path, role: 'treeitem',
      'aria-label': item.name, class: item.dir ? 'dir' : null }, row);
    const node = { path, item, row, badge, li, cells };
    nodes.set(path, node);
    if (!item.dir || !item.from_chat) {
      const check = el('input', { type: 'checkbox', class: 'code-file-check', hidden: true,
        'aria-label': tr("Выбрать {0}", item.name) });
      check.addEventListener('change', () => {
        if (check.checked && selection.size < selectionLimit) selection.add(path);
        else selection.delete(path);
        paintSelection();
      });
      node.check = check;
      li.append(check);
    }
    if (hasActions(item.dir, path)) {
      const menu = button(svgIcon('more'), { class: 'code-file-menu', 'aria-label': tr("Действия: {0}", item.name),
        title: tr("Действия с файлом или папкой"), 'aria-haspopup': 'dialog' }, () => actionsMenu(path, node.item.dir));
      li.classList.add('has-actions');
      li.append(menu);
      row.addEventListener('contextmenu', (event) => { event.preventDefault(); actionsMenu(path, node.item.dir); });
      row.addEventListener('keydown', (event) => {
        if (event.key === 'F10' && event.shiftKey) { event.preventDefault(); actionsMenu(path, node.item.dir); }
      });
    }
    if (item.dir) {
      const group = el('ul', { role: 'group', hidden: true });
      li.append(group);
      li.setAttribute('aria-expanded', 'false');
      directories.set(path, { group, loaded: false, pending: null });
    }
    row.addEventListener('click', () => {
      if (item.dir) expand(node, li.getAttribute('aria-expanded') !== 'true');
      else leave(() => openFile(path));
    });
    row.addEventListener('keydown', async (event) => {
      const keys = ['ArrowDown', 'ArrowUp', 'ArrowRight', 'ArrowLeft', 'Home', 'End'];
      if (!keys.includes(event.key)) return;
      event.preventDefault();
      const visible = [...list.querySelectorAll('.code-file-item')].filter((b) => b.getClientRects().length);
      const index = visible.indexOf(row);
      if (event.key === 'ArrowDown') visible[index + 1]?.focus();
      else if (event.key === 'ArrowUp') visible[index - 1]?.focus();
      else if (event.key === 'Home') visible[0]?.focus();
      else if (event.key === 'End') visible.at(-1)?.focus();
      else if (event.key === 'ArrowRight' && item.dir) {
        if (li.getAttribute('aria-expanded') !== 'true') expand(node, true);
        else {
          await loadDir(path);
          if (alive) directories.get(path)?.group.querySelector('.code-file-item')?.focus();
        }
      } else if (event.key === 'ArrowLeft') {
        if (item.dir && li.getAttribute('aria-expanded') === 'true') expand(node, false);
        else nodes.get(parent)?.row.focus();
      }
    });
    decorate(node);
    return li;
  }

  async function loadDir(path, fresh = false) {
    const directory = directories.get(path);
    if (!directory || (directory.loaded && !fresh)) return true;
    if (directory.pending) return directory.pending;
    const { group } = directory;
    const tree = treeGen;
    group.setAttribute('aria-busy', 'true');
    listError.textContent = '';
    directory.pending = (async () => {
      try {
        const { items, truncated } = studio ? await studio.list(nameOf(path)) : await api('POST', `${url}/files`, { path });
        if (!alive || tree !== treeGen || directories.get(path) !== directory) return false;
        const active = group.contains(document.activeElement) ? document.activeElement : null;
        const children = items.map((item) => {
          const old = nodes.get(childPath(path, item));
          if (old && old.item.dir !== item.dir) dropNode(old.path);
          if (old && old.item.dir === item.dir) {
            old.item = item;
            decorate(old);
            return old.li;
          }
          return treeRow(item, path);
        });
        const kept = new Set(items.map((item) => childPath(path, item)));
        for (const child of group.children) {
          const removed = child.dataset.path;
          if (!removed || kept.has(removed)) continue;
          dropNode(removed);
        }
        // До первого выбора столбца сохраняется порядок источника списка.
        if (workspace.sort) children.sort((a, b) => sortNodes(nodes.get(a.dataset.path), nodes.get(b.dataset.path)));
        group.replaceChildren(...children);
        const parent = nodes.get(path);
        if (parent) {
          parent.counts = { files: items.filter((item) => !item.dir).length,
            folders: items.filter((item) => item.dir).length, truncated: !!truncated };
          decorate(parent);
          if (['files', 'folders'].includes(workspace.sort)) sortDirectory(directories.get(parentOf(path)));
        }
        if (active?.isConnected) active.focus({ preventScroll: true });
        if (truncated) group.append(el('li', { class: 'muted code-tree-note' }, tr("Показаны первые 5000 записей")));
        if (!items.length) group.append(el('li', { class: 'muted code-tree-note' }, tr("Папка пуста")));
        directory.loaded = true;
        paintSelection();
        return true;
      } catch (err) {
        if (alive && tree === treeGen && directories.get(path) === directory) refuse(err, listError, file.hidden ? { dir: path } : null);
        return false;
      } finally {
        group.removeAttribute('aria-busy');
        directory.pending = null;
      }
    })();
    return directory.pending;
  }

  function dropNode(path) {
    for (const key of nodes.keys()) {
      if (key === path || key.startsWith(`${path}/`)) {
        nodes.delete(key);
        directories.delete(key);
      }
    }
  }

  async function listDir(path, refresh = false) {
    const mine = ++listGen;
    if (!(await loadDir('', refresh)) || !alive || mine !== listGen) return false;
    const parts = path ? path.split('/') : [];
    for (let i = 0; i < parts.length; i += 1) {
      const target = parts.slice(0, i + 1).join('/');
      const node = nodes.get(target);
      if (!node?.item.dir) return false;
      expand(node, true);
      if (!(await loadDir(target, refresh)) || !alive || mine !== listGen) return false;
    }
    dir = path;
    for (const [target, node] of nodes) {
      if (node.item.dir && target !== path && !path.startsWith(`${target}/`)) {
        node.li.setAttribute('aria-expanded', 'false');
        directories.get(target).group.hidden = true;
      }
    }
    if (file.hidden) showPath(path, false);
    paintSelection();
    return true;
  }

  function closeFile() {
    fileGen += 1;
    reading?.abort();
    reading = null;
    markdown?.abort();
    markdown = null;
    editing?.dispose();
    editing = null;
    selected = null;
    for (const node of nodes.values()) node.li.setAttribute('aria-selected', 'false');
    dropBlob();
    file.hidden = true;
    file.replaceChildren();
    view.classList.remove('has-file');      // узко список папки прячется, пока открыт файл (путь ведёт назад)
  }

  function fileFrame(path) {
    closeFile();
    selected = path;
    workspace.tabs.set(path, nodes.get(path)?.item.name || nameOf(path));
    workspace.active = path;
    paintTabs();
    for (const node of nodes.values()) node.li.setAttribute('aria-selected', String(node.path === path));
    showPath(path, true);
    const status = el('p', { id: 'code-file-status', class: 'code-file-status', 'aria-live': 'polite' });
    const bar = el('div', { class: 'code-file-bar' });
    bar.append(button(svgIcon('more'), { class: 'btn btn-sm', id: 'code-open-file-actions',
      'aria-label': tr("Действия с открытым файлом"), title: tr("Действия с открытым файлом") }, () => actionsMenu(path, false)));
    file.replaceChildren(bar, status);
    file.hidden = false;
    view.classList.add('has-file');
    return { mine: fileGen, bar, status };
  }

  function say(status, text, error) {
    status.textContent = text;
    status.classList.toggle('error', !!error);
  }

  /** Строка `line` (с 1) открытого текста — выделена и видна. */
  function goToLine(editor, line) {
    const lines = editor.value.split('\n');
    if (line > lines.length) return;
    const start = lines.slice(0, line - 1).reduce((sum, text) => sum + text.length + 1, 0);
    editor.focus({ preventScroll: true });
    editor.setSelectionRange(start, start + lines[line - 1].length);
    editor.scrollTop = Math.max(0, (line - 3) * (parseFloat(getComputedStyle(editor).lineHeight) || 20));
  }

  function showTextPreview(bar, status, text, fileName, line) {
    function start(page) {
      const offset = (page - 1) * PREVIEW_PAGE;
      const code = text.charCodeAt(offset);
      // Граница страницы сохраняет пару суррогатов и перенос CRLF целиком.
      if ((code >= 0xdc00 && code <= 0xdfff) || (code === 10 && text.charCodeAt(offset - 1) === 13)) return offset + 1;
      return offset;
    }

    const last = Math.ceil(text.length / PREVIEW_PAGE);
    const pages = Math.max(1, start(last) === text.length ? last - 1 : last);
    const previous = button('‹', { type: 'button', class: 'btn btn-sm', 'aria-label': tr("Предыдущая страница") });
    const next = button('›', { type: 'button', class: 'btn btn-sm', 'aria-label': tr("Следующая страница") });
    const number = el('input', { type: 'number', class: 'input code-text-page', min: 1, max: pages,
      'aria-label': tr("Номер страницы") });
    const editor = el('textarea', { id: 'code-editor', class: 'input code-editor', readonly: true,
      wrap: 'off', 'aria-label': fileName });
    bar.append(el('div', { class: 'code-pdf-nav' }, previous, number, tr("из {0}", pages), next));
    file.append(el('div', { class: 'code-editor-block code-text-preview' }, editor));
    say(status, tr("Только чтение"), false);

    let page = 1;
    function show(target) {
      page = Math.min(pages, Math.max(1, target));
      number.value = page;
      editor.value = text.slice(start(page), start(page + 1));
      editor.scrollTop = 0;
      editor.scrollLeft = 0;
      previous.disabled = page === 1;
      next.disabled = page === pages;
    }
    previous.addEventListener('click', () => show(page - 1));
    next.addEventListener('click', () => show(page + 1));
    number.addEventListener('change', () => show(Math.trunc(number.valueAsNumber) || page));
    let offset = 0;
    if (line > 1) {
      const endings = /\r\n?|\n/g;
      for (let n = 1; n < line && endings.exec(text); n += 1) offset = endings.lastIndex;
    }
    const target = Math.floor(offset / PREVIEW_PAGE) + 1;
    show(offset < start(target) ? target - 1 : target);
    if (line) goToLine(editor, text.slice(start(page), offset).split(/\r\n?|\n/).length);
  }

  async function studioDocumentPath(path, signal) {
    let parent = '';
    for (const part of path ? path.split('/') : []) {
      if (!(await loadDir(parent)) || signal.aborted) return null;
      const row = [...directories.get(parent).group.children].find(child => child.dataset.name === part);
      if (!row) return null;
      parent = row.dataset.path;
    }
    return parent;
  }

  async function markdownImage(path, signal) {
    const vector = /\.svg$/i.test(path);
    if (!vector && !RASTER_IMAGE.test(path)) return null;
    const preview = studio && nodes.get(await studioDocumentPath(path, signal))?.item.preview;
    if (signal.aborted || (studio && !preview)) return null;
    if (vector) {
      const { text } = studio ? await studio.readText(preview.url + '?source=1')
        : await api('POST', `${url}/read`, { path }, { signal });
      return `data:image/svg+xml;charset=utf-8,${encodeURIComponent(text)}`;
    }
    const response = studio ? await api('GET', preview.url, undefined, { signal })
      : await api('POST', `${url}/image`, { path }, { signal });
    const blob = await response.blob();
    return ['image/png', 'image/jpeg', 'image/webp', 'image/gif'].includes(blob.type) ? blob : null;
  }

  async function openText(path, line = null, heading = null) {
    const { mine, bar, status } = fileFrame(path);
    const fileName = nodes.get(path)?.item.name || nameOf(path);
    const webFile = WEB_FILE.test(fileName);
    const studioPreview = studio ? nodes.get(path).item.preview : null;
    const controller = reading = new AbortController();
    let got;
    let preview;
    try {
      got = studio ? await studio.readText(studioPreview.url + (webFile ? '?source=1' : ''))
        : await api('POST', `${url}/read`, { path, preview: true }, { signal: controller.signal });
      if (!studio && got instanceof Response) preview = await got.text();
    } catch (err) {
      if (!alive || mine !== fileGen) return;
      if (err.code === 'binary') say(status, BINARY, true);
      else if (err.code === 'too_large' && !studio) {
        say(status, err.detail?.max_bytes === 50 * 1024 * 1024 ? PREVIEW_TOO_LARGE : TOO_LARGE, true);
      } else {
        say(status, '', true);
        refuse(err, status, path);
      }
      return;
    } finally {
      if (reading === controller) reading = null;
    }
    if (!alive || mine !== fileGen) return;
    if (preview !== undefined) {
      showTextPreview(bar, status, preview, fileName, line);
      return;
    }
    let version = got.version;
    let original = got.text;                          // textarea отдаст \n — при сохранении вернуть прежние концы строк
    const editor = el('textarea', { id: 'code-editor', class: 'input code-editor', spellcheck: 'false',
      autocapitalize: 'off', autocomplete: 'off', wrap: 'off', 'aria-label': fileName });
    editor.value = got.text;
    editor.readOnly = readonly;                         // наблюдатель совместного проекта: без правки и «Сохранить»
    const base = editor.value;
    const key = `${aid}/${pid}/${path}`;
    const kept = edits.get(key);                        // правка, чьё сохранение застал closed
    if (kept) {
      edits.delete(key);
      editor.value = kept.text;
      version = kept.version;                           // правка Claude за это время — conflict, а не затирание
    }
    const source = codeEditor(editor, fileName, original);
    let shown = null;
    let rendering = 0;
    const paintMarkdown = async () => {
      if (!shown || shown.hidden) return;
      const target = shown;
      if (webFile) {
        const run = ++rendering;
        const current = () => alive && mine === fileGen && run === rendering && !target.hidden;
        try {
          let src = studioPreview?.url;
          if (!studio) {
            const { token } = await api('POST', `${url}/files/web-preview`, { path });
            src = `${url}/visualization/${encodeURIComponent(token)}`;
          }
          if (current()) target.replaceChildren(el('iframe', { class: 'code-web-preview', title: fileName, src,
            sandbox: 'allow-scripts', referrerpolicy: 'no-referrer' }));
        } catch (err) {
          if (current()) refuse(err, status, path);
        }
        return;
      }
      markdown?.abort();
      const { signal } = markdown = new AbortController();
      const valid = () => alive && mine === fileGen && !signal.aborted && !target.hidden && target.isConnected;
      renderProjectMarkdown(target, editor.value, { source: labelPath(path), signal, valid, image: markdownImage, heading,
        open: async (ref) => {
          const next = studio ? await studioDocumentPath(ref.path, signal) : ref.path;
          if (!valid()) return;
          if (next === null) {
            say(status, tr("Не удалось открыть файл"), true);
            return;
          }
          const folder = !next || ref.directory || nodes.get(next)?.item.dir;
          leave(() => open(folder ? { dir: next } : next, { heading: ref.heading }));
        } });
      heading = null;
    };
    const mark = {
      editor, base,
      dispose() { controller.abort(); source.dispose(); },
      keep() { edits.set(key, { text: editor.value, version }); },
      reset() {
        edits.delete(key);
        editor.value = mark.base;
        source.sync();
        paintMarkdown();
      },
    };
    editing = mark;
    const save = el('button', { type: 'button', id: 'code-save', class: 'btn btn-accent btn-sm' }, tr("Сохранить"));
    editor.addEventListener('input', () => say(status, '', false));
    mark.save = async () => {
      if (save.disabled) return;
      save.disabled = true;
      say(status, '', false);
      const sent = editor.value;
      const text = restoreEndings(original, sent);
      try {
        ({ version } = await api('PUT', `${url}/file`, { path, text, version }));
        mark.base = sent;
        original = text;
        source.setEndings(original);
        conflict?.remove();
        conflict = null;
        clearStats();
        if (alive && mine === fileGen) say(status, SAVED, false);
        if (alive) {
          loadDir(parentOf(path), true);
          git?.refresh(true);
        }
        return true;
      } catch (err) {
        if (!alive || mine !== fileGen) return;
        if (err.code === 'conflict') await showConflict();
        else if (err.code === 'closed') {
          edits.set(key, { text: editor.value, version });
          refuse(err, status, path);
        } else {
          say(status, '', true);
          refuse(err, status);
        }
      } finally {
        save.disabled = false;
      }
    };
    save.addEventListener('click', mark.save);
    /* 409 conflict: версия на компьютере читается заново и сравнивается с правкой (#code-conflict); выбор —
     * взять версию компьютера, сохранить свою поверх неё (с её version) или скопировать свою. */
    let conflict = null;
    async function showConflict() {
      say(status, CONFLICT, true);
      let theirs;
      try {
        theirs = await api('POST', `${url}/read`, { path });
      } catch (err) {
        if (!alive || mine !== fileGen) return;
        say(status, '', true);
        refuse(err, status, path);
        return;
      }
      if (!alive || mine !== fileGen) return;
      const current = theirs.text.replace(/\r\n?/g, '\n');
      const take = el('button', { type: 'button', id: 'code-conflict-take', class: 'btn btn-sm' }, tr("Взять версию компьютера"));
      const overwrite = el('button', { type: 'button', id: 'code-conflict-overwrite', class: 'btn btn-sm' }, tr("Сохранить мою поверх"));
      const copy = el('button', { type: 'button', id: 'code-conflict-copy', class: 'btn btn-sm' }, tr("Скопировать мою"));
      conflict?.remove();
      const box = conflict = el('section', { id: 'code-conflict', class: 'code-conflict', 'aria-label': tr("Конфликт сохранения") },
        el('p', { class: 'muted small' }, tr("Слева — версия на компьютере, справа — ваша")),
        changeView([{ path: nameOf(path), before: current, after: editor.value, whole: true }]),
        el('div', { class: 'code-conflict-actions' }, take, overwrite, copy));
      status.after(box);
      const close = () => { box.remove(); if (conflict === box) conflict = null; };
      take.addEventListener('click', () => {
        editor.value = mark.base = current;
        original = theirs.text;
        version = theirs.version;
        source.setEndings(original);
        source.sync();
        edits.delete(key);
        close();
        paintMarkdown();
        say(status, tr("Открыта версия компьютера"), false);
      });
      overwrite.addEventListener('click', () => {
        original = theirs.text;
        version = theirs.version;
        close();
        save.click();
      });
      copy.addEventListener('click', async () => {
        try {
          await navigator.clipboard.writeText(editor.value);
          say(status, tr("Ваша версия скопирована"), false);
        } catch {
          say(status, tr("Не удалось скопировать — выделите текст в поле"), true);
        }
      });
    }
    file.append(source.block);
    if (MARKDOWN.test(fileName) || webFile) {
      const first = line ? 'text' : 'view';             // к найденной строке — исходный текст
      source.hide(first === 'view');
      shown = el('div', { id: 'code-md', class: webFile ? 'code-md code-web-view' : 'md code-md', hidden: first !== 'view' });
      const modes = el('div', { id: 'code-md-view', class: 'code-md-view', role: 'group', 'aria-label': tr("Показ") });
      for (const [mode, text] of [['view', webFile ? tr("Просмотр") : tr("Разметка")], ['text', tr("Исходный")]]) {
        const b = el('button', { type: 'button', class: 'chip', 'data-mode': mode, 'aria-pressed': String(mode === first) }, text);
        b.addEventListener('click', () => {
          for (const other of modes.children) other.setAttribute('aria-pressed', String(other === b));
          source.hide(mode === 'view');
          shown.hidden = mode !== 'view';
          if (mode === 'view') paintMarkdown();
          else {
            markdown?.abort();
            shown.replaceChildren();
          }
        });
        modes.append(b);
      }
      bar.append(modes);
      file.append(shown);
      paintMarkdown();
    }
    if (!readonly) {
      const pdf = button(tr("Скачать PDF"), { id: 'code-export-pdf', class: 'btn btn-sm' });
      pdf.addEventListener('click', async () => {
        pdf.disabled = true;
        pdf.setAttribute('aria-busy', 'true');
        pdf.textContent = tr("Готовлю…");
        if (!conflict) say(status, '', false);
        const type = MARKDOWN.test(fileName) ? 'text/markdown' : 'text/plain';
        try {
          const response = await api('POST', `${url}/files/export-pdf`, new Blob([editor.value], { type }),
            { signal: controller.signal });
          const blob = await response.blob();
          if (controller.signal.aborted) return;
          const ext = fileExtension(fileName);
          downloadBlob(blob, (ext ? fileName.slice(0, -ext.length - 1) : fileName) + '.pdf');
        } catch (err) {
          if (controller.signal.aborted) return;
          if (err.code === 'pdf_timeout') say(status, tr("Подготовка PDF заняла слишком много времени"), true);
          else {
            say(status, '', true);
            refuse(err, status, path);
          }
        } finally {
          pdf.disabled = false;
          pdf.removeAttribute('aria-busy');
          pdf.textContent = tr("Скачать PDF");
        }
      });
      bar.append(el('div', { class: 'code-editor-actions' }, pdf, save));
    }
    if (line) goToLine(editor, line);
  }

  function openPdf(path, preview = null) {
    const { mine, bar, status } = fileFrame(path);
    const img = el('img', { alt: nodes.get(path)?.item.name || nameOf(path) });
    const prev = el('button', { type: 'button', id: 'code-pdf-prev', class: 'btn btn-sm', 'aria-label': tr("Предыдущая страница"), disabled: true }, '‹');
    const next = el('button', { type: 'button', id: 'code-pdf-next', class: 'btn btn-sm', 'aria-label': tr("Следующая страница"), disabled: true }, '›');
    const label = el('span', { id: 'code-pdf-page', class: 'code-pdf-page' });
    bar.append(el('div', { class: 'code-pdf-nav' }, prev, label, next));
    file.append(el('div', { id: 'code-pdf', class: 'code-pdf' }, img));
    let page = 1;
    let pages = 0;

    async function show(n) {
      prev.disabled = true;
      next.disabled = true;
      say(status, '', false);
      try {
        const response = preview ? await api('GET', `${preview.url}?page=${n}`)
          : await api('POST', `${url}/pdf`, { path, page: n });
        const total = Number(response.headers.get('X-Studio-Pages'));
        const blob = await response.blob();
        if (!alive || mine !== fileGen) return;
        dropBlob();
        blobUrl = URL.createObjectURL(blob);
        img.src = blobUrl;
        page = n;
        pages = Number.isInteger(total) && total > 0 ? total : n;
        label.textContent = tr("Страница {0} из {1}", page, pages);
      } catch (err) {
        if (!alive || mine !== fileGen) return;
        say(status, '', true);
        refuse(err, status, path);
      }
      if (alive && mine === fileGen) {
        prev.disabled = !pages || page <= 1;
        next.disabled = !pages || page >= pages;
      }
    }

    prev.addEventListener('click', () => show(page - 1));
    next.addEventListener('click', () => show(page + 1));
    show(1);
  }

  function openFile(path, line = null, heading = null) {
    dir = parentOf(path);
    if (studio) {
      const item = nodes.get(path)?.item;
      if (['text', 'html', 'svg'].includes(item?.preview?.kind)) openText(path, line, heading);
      else if (['pdf', 'office'].includes(item?.preview?.kind)) openPdf(path, item.preview);
      else if (item) openStudioPreview(path, item);
    } else if (/\.pdf$/i.test(path) || OFFICE.test(path)) openPdf(path);
    else if (RASTER_IMAGE.test(path)) openImage(path);
    else openText(path, line, heading);
  }

  function openStudioPreview(path, { name, preview }) {
    const { mine, status } = fileFrame(path);
    if (!preview) {
      say(status, tr("Предпросмотр недоступен"), false);
      return;
    }
    const type = preview.kind.split('/')[0];
    const options = { src: preview.url, 'aria-label': name };
    const content = type === 'audio' || type === 'video'
      ? el(type, { ...options, controls: true, playsinline: true, preload: 'metadata' })
      : el('img', { ...options, alt: name });
    content.addEventListener('error', () => {
      if (alive && mine === fileGen) say(status, tr("Не удалось открыть файл"), true);
    });
    file.append(el('div', { class: 'code-pdf' }, content));
  }

  async function openImage(path) {
    const { mine, status } = fileFrame(path);
    try {
      const response = await api('POST', `${url}/image`, { path });
      const blob = await response.blob();
      if (!alive || mine !== fileGen) return;
      dropBlob();
      blobUrl = URL.createObjectURL(blob);
      const image = el('img', { id: 'code-file-image', src: blobUrl, alt: nameOf(path) });
      image.addEventListener('error', () => {
        if (alive && mine === fileGen) say(status, tr("Не удалось показать изображение"), true);
      });
      file.append(el('div', { class: 'code-pdf' }, image));
    } catch (err) {
      if (!alive || mine !== fileGen) return;
      refuse(err, status, path);
    }
  }

  async function open(path, { refresh = false, line = null, heading = null } = {}) {
    const mine = ++openGeneration;
    closeFile();
    if (typeof path === 'object') {
      workspace.active = null;
      paintTabs();
      await listDir(path.dir);
      return;
    }
    const listed = listDir(parentOf(path), refresh);
    if (!studio) openFile(path, line, heading);
    else {
      const ready = await listed;
      if (!alive || mine !== openGeneration) return;
      if (ready && nodes.has(path)) { openFile(path, line, heading); return; }
      workspace.tabs.delete(path);
      workspace.active = null;
      paintTabs();
    }
  }

  window.addEventListener('beforeunload', unload);
  showImportReport();
  if (start || workspace.active) open(start || workspace.active);
  else { paintTabs(); listDir(''); }
  return {
    open,
    leave,
    dirty,
    busy: () => operating,
    importRoute: () => importRoute,
    unmount() {
      alive = false;
      unsubscribeGit?.();
      window.removeEventListener('beforeunload', unload);
      closeFile();
    },
  };
}

export function gitView(host, { id = 'code-git', git, compare, openFile, failed }) {
  const box = el('div', { id, class: 'code-git', 'aria-busy': 'true' });
  const status = el('p', { id: `${id}-error`, class: 'code-git-error error', 'aria-live': 'polite' });
  let dialog = null;
  async function showComparison(path) {
    const progress = el('p', { class: 'muted', 'aria-live': 'polite' }, tr("Загружаю…"));
    const preview = el('div', {}, progress);
    const file = button(tr("Открыть файл"), { id: 'code-git-open-file', class: 'btn', hidden: true }, () => {
      current.close();
      openFile(path);
    });
    const heading = el('span', { class: 'code-git-compare-summary' }, path);
    const current = openDialog(host, { id: 'code-git-compare',
      title: el('span', { class: 'code-git-compare-heading' }, el('span', {}, tr("Изменения файла")), heading), body: [preview],
      cancelText: tr("Закрыть"), actions: [file] });
    dialog = current;
    try {
      const data = await compare(path);
      if (!current.open) return;
      const content = data.before === data.after ? el('p', { class: 'muted' }, tr("Текст файла не изменился."))
        : changeView([{ ...data, path, whole: true }], { heading });
      preview.replaceChildren(content);
      file.hidden = !data.exists;
    } catch (error) {
      if (current.open) {
        if (error.code === 'closed') current.close();
        progress.className = 'error';
        failed(error, progress);
      }
    }
  }
  host.replaceChildren(box, status);
  const unsubscribe = git.subscribe(({ data: git, error, loading }) => {
    if (loading) box.setAttribute('aria-busy', 'true');
    else box.removeAttribute('aria-busy');
    status.textContent = '';
    if (!git) {
      if (loading) return;
      if (error?.code === 'not_git') box.replaceChildren(el('p', { class: 'muted code-git-none' }, NOT_GIT));
      else if (error) {
        box.replaceChildren();
        failed(error, status);
      }
      return;
    }
    const head = el('p', { class: 'code-git-head' }, tr("Ветка "),
      el('b', { class: 'code-git-branch' }, typeof git.branch === 'string' && git.branch ? git.branch : '—'));
    if (typeof git.upstream === 'string' && git.upstream) {
      const ahead = Number(git.ahead) || 0;
      const behind = Number(git.behind) || 0;
      head.append(el('span', { class: 'muted code-git-upstream' }, git.upstream));
      if (ahead) head.append(el('span', { class: 'tag code-git-ahead' }, tr("впереди на {0}", ahead)));
      if (behind) head.append(el('span', { class: 'tag code-git-behind' }, tr("позади на {0}", behind)));
    }
    const files = Array.isArray(git.files) ? git.files : [];
    box.replaceChildren(head, files.length
      ? el('ul', { class: 'code-git-files' }, ...files.map((f) => el('li', {},
        el('span', { class: 'tag code-git-status' }, String(f.status)), git.compare === true
          ? button(String(f.path), { class: 'btn-link code-git-path', 'aria-haspopup': 'dialog' }, () => showComparison(f.path))
          : el('span', { class: 'code-git-path' }, String(f.path)))))
      : el('p', { class: 'muted code-git-empty' }, NO_CHANGES));
    if (git.truncated) box.append(el('p', { class: 'muted small' }, tr("Показана часть изменений")));
  });
  return {
    unmount() {
      if (dialog?.open) dialog.close();
      unsubscribe();
    },
  };
}
