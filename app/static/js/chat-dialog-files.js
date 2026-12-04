import { tr } from './i18n.js';
/* Session changes and original chat files, two views in the same dialog. */
import { api } from './api.js';
import { button, el, openDialog, words } from './ui.js';
import { byteSize } from './chat-files.js';
import { changeView } from './code-diff.js';

const KINDS = { attachment: () => tr("вложение"), media: () => tr("медиа диалога"), result: () => tr("результат MCP") };

function viewer(host, item, name) {
  openDialog(host, { id: 'chat-file-view', title: name, cancelText: tr("Закрыть"),
    body: [el('img', { class: 'chat-file-picture', src: item.url, alt: name })] });
}

/** Окно со списком файлов диалога `chatId`. */
export async function filesDialog(host, chatId, counted, openMedia) {
  const title = el('span', {}, tr("Файлы диалога"));
  const list = el('ul', { class: 'chat-file-list' });
  const changes = el('section', { class: 'code-changed-body' });
  const note = el('p', { class: 'muted small', role: 'status' }, tr("Загружаю…"));
  const modes = el('div', { class: 'code-md-view', role: 'group', 'aria-label': tr("Файлы диалога") });
  const dialog = openDialog(host, { id: 'chat-files-dialog', title, body: [modes, note, changes, list], cancelText: tr("Закрыть") });
  dialog.classList.add('code-changed-dialog');
  const url = `/api/chats/${encodeURIComponent(chatId)}`;
  let generation = 0;
  const show = (mode) => {
    changes.hidden = mode !== 'changes';
    list.hidden = mode !== 'files';
    for (const control of modes.children) control.setAttribute('aria-pressed', String(control.dataset.mode === mode));
  };
  for (const [mode, label] of [['changes', tr("Изменения")], ['files', tr("Все файлы")]]) {
    modes.append(button(label, { class: 'chip', 'data-mode': mode }, () => show(mode)));
  }
  show('changes');
  const changesRequest = api('GET', `${url}/changes`).then(({ items, truncated }) => {
    function render() {
      generation += 1;
      const entries = el('div', { class: 'code-changed-list' });
      for (const item of items) {
        const label = item.versions > 1 ? tr("{0} · версий: {1}", item.name, item.versions) : item.name;
        entries.append(button(label, { class: 'btn code-changed-file' }, () => inspect(item)));
      }
      changes.replaceChildren(el('p', { class: 'muted small' }, tr("Изменения файлов за диалог")), entries);
      if (!items.length) entries.append(el('p', { class: 'muted' }, tr("Изменённых файлов нет")));
      if (truncated) entries.append(el('p', { class: 'muted small' }, tr("Показана часть изменений")));
    }
    async function inspect(item) {
      const mine = ++generation;
      const back = button(tr("К списку файлов"), { class: 'btn btn-sm code-changed-back' }, render);
      const open = button(tr("Открыть файл"), { class: 'btn btn-sm code-changed-open' }, () => {
        dialog.close();
        openMedia(item.media_id);
      });
      const detail = el('div', {}, el('p', { class: 'muted small' }, tr("Загружаю…")));
      changes.replaceChildren(el('div', { class: 'code-changed-actions' }, back, open),
        el('h3', { class: 'code-changed-path' }, item.name), detail);
      try {
        const { change } = await api('GET', `${url}/changes/${encodeURIComponent(item.media_id)}`);
        if (dialog.open && mine === generation) detail.replaceChildren(changeView(change ? [change] : [])
          || el('p', { class: 'muted' }, tr("Для этого файла нет текстового сравнения")));
      } catch (err) {
        if (dialog.open && mine === generation) detail.replaceChildren(el('p', { class: 'error' }, words(err)));
      }
    }
    render();
  }).catch((err) => changes.replaceChildren(el('p', { class: 'muted' }, words(err))));
  let items;
  try {
    items = (await api('GET', `${url}/files`)).items;
  } catch (err) {
    note.textContent = words(err);
    note.classList.add('error');
    return dialog;
  }
  counted(items.length);
  title.textContent = tr("Файлы диалога ({0})", items.length);
  note.textContent = items.length ? '' : tr("В диалоге нет файлов");
  note.hidden = !!items.length;
  list.replaceChildren(...items.map((item) => {
    const name = item.name || tr("файл");
    const open = String(item.mime || '').startsWith('image/')
      ? el('button', { type: 'button', class: 'btn btn-sm chat-file-open' }, tr("Открыть"))
      : el('a', { class: 'btn btn-sm chat-file-open', href: item.url, download: name, rel: 'noopener' }, tr("Скачать"));
    if (open.tagName === 'BUTTON') open.addEventListener('click', () => viewer(host, item, name));
    return el('li', { class: 'chat-file', 'data-kind': item.kind },
      el('span', { class: 'chat-file-name' }, name),
      el('span', { class: 'muted small chat-file-about' },
        `${(KINDS[item.kind] || KINDS.attachment)()} · ${Number.isFinite(item.size) ? byteSize(item.size) : '—'}`),
      open);
  }));
  await changesRequest;
  return dialog;
}
