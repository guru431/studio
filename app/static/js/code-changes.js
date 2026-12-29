import { message, tr } from './i18n.js';
/* Сводка CLI относится к ответу, снимок Git — ко всему проекту, включая правки скриптами. */
import { icon } from './icons.js';
import { el, openDialog } from './ui.js';
import { changeView } from './code-diff.js';

export function changesView(host, { relative, windows, openFile, compare, closed }) {
  const count = el('span', { class: 'code-changed-count', 'aria-hidden': 'true' }, '0');
  const button = el('button', { type: 'button', id: 'code-changed-files', class: 'icon-btn code-changed-files',
    'aria-haspopup': 'dialog', 'aria-expanded': 'false' });
  button.append(icon('changes'));
  button.append(count);
  let state = { files: [], changes: [] }, serial = '', dialog = null, selected = null;
  let projectFiles = [], canCompare = false;
  const key = (path) => windows ? path.toLowerCase() : path;
  const body = el('div', { class: 'code-changed-body' });

  async function showGit(path, preview, full) {
    try {
      const data = await compare(path);
      if (!preview.isConnected) return;
      full.hidden = !data.exists;
      preview.replaceChildren(data.before === data.after ? tr("Текст файла не изменился.")
        : changeView([{ ...data, path, whole: true }]));
    } catch (error) {
      if (!preview.isConnected) return;
      if (error.code === 'closed') closed();
      else preview.textContent = message(error.message);
    }
  }

  function render(focus = false) {
    const row = state.files.find((file) => file.path === selected) || projectFiles.find((file) => file.path === selected);
    if (!row) {
      selected = null;
      body.replaceChildren();
      function group(title, files) {
        const list = el('div', { class: 'code-changed-list' });
        for (const file of files) {
          const entry = el('button', { type: 'button', class: 'btn code-changed-file' }, file.path,
            Number.isInteger(file.added) && Number.isInteger(file.removed) ? ` · +${file.added} −${file.removed}` : '');
          entry.addEventListener('click', () => { selected = file.path; render(true); });
          list.append(entry);
        }
        body.append(el('p', { class: 'muted small' }, title), list);
      }
      if (state.files.length) group(tr("Правки последнего ответа помощника"), state.files);
      if (state.truncated) body.append(el('p', { class: 'muted small' }, tr("Показана часть изменений")));
      if (projectFiles.length) group(state.files.length ? tr("Другие изменения в Git") : tr("Изменённые файлы в Git"), projectFiles);
      if (snapshot?.truncated) body.append(el('p', { class: 'muted small' }, tr("Показана часть изменений")));
      if (!state.files.length && !projectFiles.length) body.append(el('p', { class: 'muted' }, tr("Изменённых файлов нет")));
      if (focus) body.querySelector('button')?.focus();
      return;
    }
    const back = el('button', { type: 'button', class: 'btn btn-sm code-changed-back' }, tr("К списку файлов"));
    back.addEventListener('click', () => { selected = null; render(true); });
    const full = el('button', { type: 'button', class: 'btn btn-sm code-changed-open' }, tr("Открыть файл"));
    const git = projectFiles.includes(row);
    const path = git ? row.path : relative(row.path);
    full.hidden = !path || (git && row.status === 'D');
    full.addEventListener('click', () => { dialog.close(); openFile(path); });
    const diff = changeView(state.changes.filter((change) => change.path === row.path));
    const preview = el('div', {}, git && canCompare ? tr("Загружаю…") : tr("Помощник не передал изменения этого файла"));
    body.replaceChildren(el('div', { class: 'code-changed-actions' }, back, full),
      el('h3', { class: 'code-changed-path' }, row.path),
      diff || preview);
    if (git && canCompare) showGit(path, preview, full);
    if (focus) back.focus();
  }

  let snapshot = null;
  function update(next = { files: [], changes: [] }) {
    const value = JSON.stringify([next, snapshot]);
    if (serial === value) return;
    serial = value;
    state = next;
    canCompare = snapshot?.compare === true;
    const known = new Set(state.files.map(({ path }) => key(relative(path) || path)));
    projectFiles = (Array.isArray(snapshot?.files) ? snapshot.files : []).filter((row) => {
      if (typeof row?.path !== 'string' || !row.path || known.has(key(row.path))) return false;
      known.add(key(row.path));
      return true;
    });
    count.textContent = `${state.truncated || snapshot?.truncated ? '≥' : ''}${state.files.length + projectFiles.length}`;
    const label = projectFiles.length ? tr("Изменённые файлы: {0}", count.textContent)
      : tr("Изменённые файлы последнего ответа: {0}", count.textContent);
    button.setAttribute('aria-label', label);
    button.title = label;
    if (dialog?.open) render();
  }

  button.addEventListener('click', () => {
    selected = null;
    render();
    dialog = openDialog(host, { id: 'code-changed-dialog', title: tr("Изменённые файлы"), body: [body],
      cancelText: tr("Закрыть"), closeInHeading: true });
    dialog.classList.add('code-changed-dialog');
    button.setAttribute('aria-expanded', 'true');
    dialog.addEventListener('close', () => { dialog = null; button.setAttribute('aria-expanded', 'false'); });
  });
  update();
  return { button, update, git(data) { snapshot = data; update(state); },
    unmount() { dialog?.close(); dialog?.remove(); body.replaceChildren(); } };
}
