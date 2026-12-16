import { tr } from './i18n.js';
import { api } from './api.js';
import { button, el, openDialog, words } from './ui.js';
import { mark, place } from './project-mirrors.js';
import { mirrorFolder } from './mirror-folder.js';

/* «Зеркала проектов» в «Настройки» → «Агенты»: все копии компьютеров учётки (GET /api/code/mirrors) по компьютерам —
 * проект (папка копии), статус папки, смена адреса, флажок «После хода»
 * (PUT /api/code/mirrors/<id>/auto) и «Отвязать» (DELETE /api/code/mirrors/<id>, папка остаётся); под проектом —
 * остальные копии группы с пометкой синхронизации с этой копией. */
export function mirrorsBlock(host) {
  const list = el('div', { id: 'mirror-list' });
  const note = el('p', { class: 'status', role: 'status' });
  const refresh = button(tr("Проверить папки"), { class: 'btn btn-sm', id: 'mirror-check-folders' }, () => load());
  let loading = 0;

  function unlink(item) {
    const yes = button(tr("Отвязать"), { class: 'btn btn-danger', id: 'mirror-unlink-confirm' });
    const fail = el('p', { class: 'error' });
    const dialog = openDialog(host, { id: 'mirror-unlink-dialog', title: tr("Отвязать копию?"), actions: [yes], body: [
      el('p', {}, tr("Снимается только настройка зеркала: папка и файлы останутся на компьютере. Если в группе останется одна копия, зеркало исчезнет целиком.")),
      el('p', { class: 'muted' }, `«${place(item)}»`), fail] });
    yes.addEventListener('click', async () => {
      yes.disabled = true;
      try {
        await api('DELETE', `/api/code/mirrors/${item.id}`);
        dialog.close();
        load();
      } catch (err) {
        fail.textContent = words(err);
        yes.disabled = false;
      }
    });
  }

  function copyRow(item) {
    const auto = el('input', { type: 'checkbox', class: 'mirror-auto', checked: item.auto });
    const review = el('input', { type: 'checkbox', class: 'mirror-review', checked: item.review });
    async function setMode(field) {
      auto.disabled = review.disabled = true;
      note.textContent = '';
      const after = { auto: field === auto && auto.checked, review: field === review && review.checked };
      try {
        await api('PUT', `/api/code/mirrors/${item.id}/auto`, after);
        Object.assign(item, after);
      } catch (err) {
        note.textContent = words(err);
      } finally {
        auto.checked = !!item.auto;
        review.checked = !!item.review;
        auto.disabled = review.disabled = false;
      }
    }
    auto.addEventListener('change', () => setMode(auto));
    review.addEventListener('change', () => setMode(review));
    const title = item.reenter ? tr("настройка недоступна") : item.name || tr("адрес копии уточнится при сравнении");
    const location = item.suggested ? tr("Найдена папка с тем же именем") : item.missing ? tr("Папка не найдена")
      : item.folder_state === 'locked' ? tr("Для проверки нужен PIN")
        : item.folder_state === 'partial' ? tr("Часть папок проектов недоступна.") : '';
    return el('li', { class: 'mirror-copy', 'data-copy': String(item.id) },
      el('div', { class: 'mirror-copy-head' },
        el('b', { class: 'mirror-name' }, title),
        location ? el('span', { class: item.missing ? 'tag mirror-missing' : 'tag' }, location) : null),
      item.folder ? el('div', { class: 'muted small mirror-folder' }, item.folder) : null,
      el('ul', { class: 'mirror-peers' }, ...item.peers.map((peer) =>
        el('li', { class: 'small' }, `${place(peer)} · ${mark(peer)}`))),
      el('div', { class: 'row' },
        el('label', { class: 'check', title: tr("После успешного хода в этом проекте отправлять изменения в остальные копии") },
          auto, tr("Отправлять после хода")),
        el('label', { class: 'check' }, review, tr("После хода сверять копии и запрашивать подтверждение")),
        button(tr("Изменить папку"), { class: 'btn btn-sm mirror-folder-edit', disabled: !item.online },
          () => mirrorFolder(host, item, place(item), () => load(tr("Папка зеркала изменена.")))),
        button(tr("Отвязать"), { class: 'btn btn-sm btn-danger mirror-unlink' }, () => unlink(item))));
  }

  async function load(message = '') {
    const current = ++loading;
    refresh.disabled = true;
    note.textContent = tr("Проверяю папки проектов…");
    try {
      const { items } = await api('GET', '/api/code/mirrors');
      if (current !== loading) return;
      const computers = new Map();
      for (const item of items) {
        if (!computers.has(item.agent)) computers.set(item.agent, { name: item.computer, online: item.online, copies: [] });
        computers.get(item.agent).copies.push(item);
      }
      list.replaceChildren(...(items.length ? [...computers.values()].map((computer) =>
        el('section', { class: 'mirror-computer' },
          el('h3', {}, computer.name, ' ', el('span', { class: `tag${computer.online ? ' server' : ''}` },
            computer.online ? tr("на связи") : tr("не на связи"))),
          el('ul', { class: 'mirror-copies' }, ...computer.copies.map(copyRow))))
        : [el('p', { class: 'muted small' }, tr("Зеркал пока нет: их добавляют кнопкой «Зеркало» в шапке проекта."))]));
      note.textContent = message;
    } catch (err) {
      if (current === loading) note.textContent = words(err);
    } finally {
      if (current === loading) refresh.disabled = false;
    }
  }

  load();
  return el('section', { class: 'block mirrors-block' }, el('h2', {}, tr("Зеркала проектов")),
    el('p', { class: 'muted small' }, tr("Все копии проектов на компьютерах этой учётной записи. Отправка после хода переносит изменения сама, только если в копии нет своих изменений и ничего не удаляется.")),
    refresh, note, list);
}
