import { api } from './api.js';
import { tr } from './i18n.js';
import { words } from './ui.js';

export function createProjectFolder(url, name, parent, signal, reuse = false) {
  return api('POST', `${url}/folders`, { name, parent, reuse }, { signal });
}

export function uploadProjectFile(url, file, name, parent, signal) {
  return api('POST', `${url}/upload`, file, { signal, headers: { 'x-studio-name': encodeURIComponent(name),
    ...(Number.isFinite(file.lastModified) ? { 'x-studio-mtime': String(file.lastModified) } : {}),
    ...(parent ? { 'x-studio-folder': parent } : {}) } });
}

/** Последовательно сохраняем дерево выбора, создавая каждую родительскую папку один раз. */
export async function uploadFileTree(files, { root, directory, ensureFolder, upload, signal }) {
  const folders = new Map();
  const failures = [];
  for (const file of files) {
    if (signal.aborted) break;
    const path = directory ? file.webkitRelativePath || file.name : file.name;
    try {
      const parts = path.split('/');
      if (directory && parts.length < 2) throw new Error(tr("Браузер не передал путь к файлу в папке"));
      const name = parts.pop();
      let parent = root;
      let prefix = '';
      for (const part of parts) {
        prefix += `/${part}`;
        if (!folders.has(prefix)) folders.set(prefix, ensureFolder(parent, part));
        parent = await folders.get(prefix);
      }
      await upload(parent, name, file);
    } catch (err) {
      failures.push(`${path} — ${words(err)}`);
    }
  }
  return failures;
}
