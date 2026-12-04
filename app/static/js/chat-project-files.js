import { api } from './api.js';
import { projectName, PROJECTS_API } from './chat-projects.js';
import { filesView } from './code-files.js';
import { tr } from './i18n.js';
import { createProjectFolder, uploadFileTree, uploadProjectFile } from './project-file-uploads.js';
import { el, openDialog, words } from './ui.js';

export function projectFilesDialog(host, project, closed) {
  const controller = new AbortController();
  const { signal } = controller;
  const url = `${PROJECTS_API}/${encodeURIComponent(project.id)}/files`;
  const workspace = el('div', { class: 'chat-project-files-workspace' });
  const allFiles = el('a', { id: 'chat-all-files', class: 'btn btn-sm', href: '#/myfiles' }, tr("Все мои файлы"));
  let view;
  const dialog = openDialog(host, { id: 'chat-project-files', title: tr("Файлы проекта"), body: [workspace],
    cancelText: tr("Закрыть"), guard: () => !view?.busy() });
  view = filesView(workspace, { name: projectName(project), upload: project.role !== 'viewer', readonly: true,
    failed: (err, box) => { if (!signal.aborted) box.textContent = words(err); },
    studio: {
      allFiles,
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
      mkdir: (name, parent) => createProjectFolder(url, name, parent || null, signal),
      remove: (id) => api('POST', `${url}/delete-selection`, { ids: [id] }, { signal }),
      upload: (files, parent, directory, progress) => uploadFileTree(files, { root: parent || null, directory, signal,
        ensureFolder: async (target, name) => (await createProjectFolder(url, name, target, signal, true)).id,
        upload: (target, name, file) => {
          progress(file);
          return uploadProjectFile(url, file, name, target, signal);
        },
      }),
    },
  });
  allFiles.addEventListener('click', (event) => { if (view.busy()) event.preventDefault(); });
  document.addEventListener('studio-before-auto-refresh', (event) => { if (view.busy()) event.preventDefault(); }, { signal });
  function close() {
    if (signal.aborted) return;
    controller.abort();
    view.unmount();
    dialog.close();
    dialog.remove();
    closed();
  }
  document.addEventListener('studio-locked', close, { signal });
  dialog.addEventListener('close', close, { once: true });
  return close;
}
