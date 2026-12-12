import { tr } from './i18n.js';
/* Session changes and original chat files, two views in the same dialog. */
import { api } from './api.js';
import { button, el, openDialog, words } from './ui.js';
import { dateTime } from './time.js';
import { byteSize } from './chat-files.js';
import { changeView } from './code-diff.js';

const KINDS = { attachment: () => tr("вложение"), media: () => tr("медиа диалога"), result: () => tr("результат MCP") };

function viewer(host, item, name) {
  openDialog(host, { id: 'chat-file-view', title: name, cancelText: tr("Закрыть"),
    body: [el('img', { class: 'chat-file-picture', src: item.url, alt: name })] });
}

/** Окно со списком файлов диалога `chatId`. */
export async function filesDialog(host, chatId, counted, openMedia, focusMedia = null) {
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
      let reading = 0;
      const endpoint = `${url}/changes/${encodeURIComponent(item.media_id)}`;
      const picks = el('div', { class: 'row' });
      detail.before(picks);
      async function compare(query = '') {
        const turn = ++reading;
        try {
          const { change, revisions } = await api('GET', endpoint + query);
          if (!dialog.open || mine !== generation || turn !== reading) return;
          detail.replaceChildren(changeView(change ? [change] : [])
            || el('p', { class: 'muted' }, tr("Для этого файла нет текстового сравнения")));
          if (query || !revisions?.length) return;
          const selectors = [];
          for (const [label, idx] of [[tr("До"), Math.max(0, revisions.length - 2)], [tr("После"), revisions.length - 1]]) {
            const select = el('select', { class: 'input', 'aria-label': label },
              ...revisions.map((rev, i) => el('option', { value: rev.media_id, selected: i === idx },
                `${i + 1} · ${dateTime(rev.created)}`)));
            selectors.push(select);
            const download = el('a', { class: 'btn btn-sm', download: item.name }, tr("Скачать"));
            const jump = button(tr("К сообщению"), { class: 'btn btn-sm' }, () => {
              const rev = revisions[select.selectedIndex];
              dialog.close();
              host.querySelector(`.msg[data-id="${CSS.escape(rev.message_id)}"]`)?.scrollIntoView({ block: 'center' });
            });
            const update = () => { download.href = '/api/media/' + encodeURIComponent(select.value) + '?download=1'; };
            update();
            select.onchange = () => {
              update();
              compare('?' + new URLSearchParams({ before: selectors[0].value, after: selectors[1].value }));
            };
            picks.append(el('div', {}, el('label', {}, label, select), jump, download));
          }
        } catch (err) {
          if (dialog.open && mine === generation && turn === reading) detail.replaceChildren(el('p', { class: 'error' }, words(err)));
        }
      }
      await compare();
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
    const selected = focusMedia && item.url.split('?')[0] === '/api/media/' + focusMedia;
    return el('li', { class: selected ? 'chat-file selected-file' : 'chat-file', 'data-kind': item.kind },
      el('span', { class: 'chat-file-name' }, name),
      el('span', { class: 'muted small chat-file-about' },
        `${(KINDS[item.kind] || KINDS.attachment)()} · ${Number.isFinite(item.size) ? byteSize(item.size) : '—'}`),
      open);
  }));
  if (focusMedia && dialog.open) {
    show('files');
    list.querySelector('.selected-file .chat-file-open')?.focus();
  }
  await changesRequest;
  return dialog;
}
