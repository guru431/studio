import { api } from './api.js';
import { tr } from './i18n.js';
import { words } from './ui.js';

export function createProjectFolder(url, name, parent, signal, reuse = false) {
  return api('POST', `${url}/folders`, { name, parent, reuse }, { signal });
}

export async function uploadChecksum(file, signal) {
  const size = 1 << 20;
  const hashes = new Uint8Array(Math.ceil(file.size / size) * 32);
  for (let offset = 0; offset < file.size; offset += size) {
    signal?.throwIfAborted();
    const bytes = await file.slice(offset, offset + size).arrayBuffer();
    const block = await crypto.subtle.digest('SHA-256', bytes);
    hashes.set(new Uint8Array(block), offset / size * 32);
  }
  const root = new Uint8Array(await crypto.subtle.digest('SHA-256', hashes));
  return Array.from(root, byte => byte.toString(16).padStart(2, '0')).join('');
}

export async function uploadProjectFile(url, file, name, parent, signal) {
  const headers = { 'x-studio-name': encodeURIComponent(name),
    ...(Number.isFinite(file.lastModified) ? { 'x-studio-mtime': String(file.lastModified) } : {}),
    ...(parent ? { 'x-studio-folder': parent } : {}) };
  const path = url + '/upload';
  if (file.size <= 8 << 20 || file.size > 1 << 30 || !crypto.subtle)
    return api('POST', path, file, { signal, headers });
  headers['x-studio-upload-checksum'] = await uploadChecksum(file, signal);
  for (let offset = 0; offset < file.size;) {
    const end = Math.min(file.size, offset + (1 << 20));
    const reply = await api('POST', path, file.slice(offset, end), { signal, headers: {
      ...headers, 'content-range': 'bytes ' + offset + '-' + (end-1) + '/' + file.size } });
    if (reply.done && reply.size === file.size && reply.id) return reply;
    if (!Number.isSafeInteger(reply.size) || reply.size < end || reply.size >= file.size)
      throw new Error(tr("Повторите загрузку файла"));
    offset = reply.size;
  }
}

/** Последовательно сохраняем дерево выбора, создавая каждую родительскую папку один раз. */
export async function uploadFileTree(files, { root, directory, ensureFolder, upload, signal, report }) {
  const folders = new Map();
  const failures = [];
  for (const file of files) {
    const path = directory ? file.webkitRelativePath || file.name : file.name;
    if (signal.aborted) {
      report?.unsent.push(path);
      continue;
    }
    let sending = false;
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
      if (signal.aborted) {
        report?.unsent.push(path);
        continue;
      }
      sending = true;
      await upload(parent, name, file);
      report?.saved.push(path);
    } catch (err) {
      if (signal.aborted && report) (sending ? report.pending : report.unsent).push(path);
      else {
        const reason = `${path} — ${words(err)}`;
        failures.push(reason);
        report?.failed.push(reason);
      }
    }
  }
  return failures;
}
