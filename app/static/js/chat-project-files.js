import { api } from './api.js';
import { projectName, PROJECTS_API } from './chat-projects.js';
import { filesView } from './code-files.js';
import { tr } from './i18n.js';
import { createProjectFolder, uploadFileTree, uploadProjectFile } from './project-file-uploads.js';
import { el, words } from './ui.js';

export function mountProjectFiles(host, project) {
  const controller = new AbortController();
  let opening = 0;
  const { signal } = controller;
  const url = `${PROJECTS_API}/${encodeURIComponent(project.id)}/files`;
  const allFiles = el('a', { id: 'chat-all-files', class: 'btn btn-sm', href: '#/myfiles' }, tr("Все мои файлы"));
  const view = filesView(host, { name: projectName(project), upload: project.role !== 'viewer', readonly: true, search: true,
    workspaceKey: `project/${project.id}`,
    failed: (err, box) => { if (!signal.aborted) box.textContent = words(err); },
    studio: {
      allFiles,
      archiveUrl(parent, selected = []) {
        const query = new URLSearchParams();
        if (parent) query.set('parent', parent);
        for (const id of selected) query.append('item', id);
        return `${url}/zip${query.size ? `?${query}` : ''}`;
      },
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
  return {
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
