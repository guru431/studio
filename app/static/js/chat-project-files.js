import { api } from './api.js';
import { projectName, PROJECTS_API } from './chat-projects.js';
import { filesView } from './code-files.js';
import { tr } from './i18n.js';
import { createProjectFolder, uploadFileTree, uploadProjectFile } from './project-file-uploads.js';
import { button, el, openDialog, words } from './ui.js';

import { onSectionClear } from './section-clear.js';

const reports = new Map();
onSectionClear('chat', () => reports.clear());
const reasons = { exists: "Файл или папка с таким именем уже есть",
  invalid: "Недопустимый путь или превышен предел вложенности", too_large: "Файл больше 1 ГиБ" };

export function mountProjectFiles(host, project) {
  const controller = new AbortController();
  let opening = 0;
  const { signal } = controller;
  const url = `${PROJECTS_API}/${encodeURIComponent(project.id)}/files`;
  const allFiles = el('a', { id: 'chat-all-files', class: 'btn btn-sm', href: '#/myfiles' }, tr("Все мои файлы"));
  const checkIndex = el('input', { type: 'checkbox', disabled: true });
  const indexError = el('span', { class: 'error small', role: 'status' });
  const index = el('label', { class: 'small' }, checkIndex, tr("Индексировать содержимое файлов"), indexError);
  if (!project.role) {
    api('GET', `${url}/index`, undefined, { signal }).then(({ enabled }) => {
      checkIndex.checked = enabled;
      checkIndex.disabled = false;
    }).catch((error) => { if (!signal.aborted) indexError.textContent = words(error); });
    checkIndex.addEventListener('change', async () => {
      const enabled = checkIndex.checked;
      indexError.textContent = '';
      checkIndex.disabled = true;
      try {
        await api('PUT', `${url}/index`, { enabled }, { signal });
      } catch (error) {
        if (!signal.aborted) {
          checkIndex.checked = !enabled;
          indexError.textContent = words(error);
        }
      } finally {
        checkIndex.disabled = false;
      }
    });
  }
  const view = filesView(host, { name: projectName(project), upload: project.role !== 'viewer', readonly: true, search: true,
    workspaceKey: `project/${project.id}`,
    failed: (err, box) => { if (!signal.aborted) box.textContent = words(err); },
    studio: {
      allFiles,
      index: project.role ? null : index,
      report: () => reports.get(project.id),
      async previewImport(files, parent) {
        const pathOf = (file) => file.webkitRelativePath || file.name;
        const { issues } = await api('POST', `${url}/import-preview`, { parent: parent || null,
          files: files.map((file) => ({ path: pathOf(file), size: file.size })) }, { signal });
        if (signal.aborted) return null;
        const selected = files.map((file, i) => el('input', { type: 'checkbox', checked: !issues[i], disabled: !!issues[i],
          'aria-label': pathOf(file) }));
        const start = button(tr("Импортировать"), { class: 'btn btn-accent' });
        const dialog = openDialog(host, { id: 'chat-project-import-preview', title: tr("Проверка импорта"), actions: [start],
          body: [el('p', {}, tr("Файлов: {0} · объём: {1} байт", files.length,
            files.reduce((total, file) => total + file.size, 0).toLocaleString())),
          el('ul', { class: 'project-members-list' }, ...files.map((file, i) => el('li', {},
            el('label', {}, selected[i], ' ', pathOf(file), issues[i] ? ` — ${tr(reasons[issues[i]])}` : ''))))] });
        const paint = () => { start.disabled = !selected.some((box) => box.checked); };
        dialog.addEventListener('change', paint);
        paint();
        return new Promise((resolve) => {
          const abort = () => { dialog.close(); resolve(null); };
          dialog.addEventListener('close', () => {
            signal.removeEventListener('abort', abort);
            resolve(null);
          }, { once: true });
          signal.addEventListener('abort', abort, { once: true });
          start.addEventListener('click', () => {
            const report = { saved: [], pending: [], unsent: [], failed: [], skipped: files.flatMap((file, i) => selected[i].checked ? []
              : [pathOf(file) + (issues[i] ? ` — ${tr(reasons[issues[i]])}` : '')]) };
            if (reports.size >= 20) reports.delete(reports.keys().next().value);
            reports.set(project.id, report);
            resolve({ files: files.filter((_, i) => selected[i].checked), report });
            dialog.close();
          });
        });
      },
      archiveUrl(parent, selected = []) {
        const query = new URLSearchParams();
        if (parent) query.set('parent', parent);
        for (const id of selected) query.append('item', id);
        return `${url}/zip${query.size ? `?${query}` : ''}`;
      },
      checkArchive: (href) => api('GET', `${href}${href.includes('?') ? '&' : '?'}check=true`, undefined, { signal }),
      async list(parent) {
        const query = new URLSearchParams({ sort: 'name', direction: 'asc' });
        if (parent) query.set('parent', parent);
        const items = [];
        let next;
        do {
          if (next) query.set('after', next);
          const page = await api('GET', `${url}?${query}`, undefined, { signal });
          for (const entry of page.entries) items.push({ ...entry, modified: entry.mtime,
            name: entry.dir && entry.from_chat ? tr("Файлы диалогов") : entry.name });
          next = page.next;
        } while (next && !signal.aborted);
        return { items };
      },
      readText: (path) => api('GET', path, undefined, { signal }),
      search: (query) => api('POST', `${url}/search`, { query }, { signal }),
      mkdir: (name, parent) => createProjectFolder(url, name, parent || null, signal),
      create: (name, parent, content) => uploadProjectFile(url,
        new Blob([content], { type: 'text/plain;charset=utf-8' }), name, parent || null, signal),
      remove: (id) => api('POST', `${url}/delete-selection`, { ids: [id] }, { signal }),
      removeSelection: (ids) => api('POST', `${url}/delete-selection`, { ids }, { signal }),
      upload: (files, parent, directory, progress, report) => uploadFileTree(files, { root: parent || null, directory, signal, report,
        ensureFolder: async (target, name) => (await createProjectFolder(url, name, target, signal, true)).id,
        upload: (target, name, file) => {
          progress(file);
          return uploadProjectFile(url, file, name, target, signal);
        },
      }),
    },
  });
  allFiles.addEventListener('click', (event) => { if (view.busy() && !view.importRoute()) event.preventDefault(); });
  document.addEventListener('studio-before-auto-refresh', (event) => { if (view.busy()) event.preventDefault(); }, { signal });
  return {
    importRoute: view.importRoute,
    async openMedia(mediaId) {
      const mine = ++opening;
      const { path } = await api('GET', `${url}/locate/${encodeURIComponent(mediaId)}`, undefined, { signal });
      if (!signal.aborted && mine === opening) await view.open(path, { refresh: true });
    },
    unmount() {
      controller.abort();
      view.unmount();
      host.replaceChildren();
    },
  };
}
