import { api, me, unknownOutcome } from './api.js';
import { tr } from './i18n.js';
import { icon } from './icons.js';
import { orderSourceGroups, sourceGroup } from './models.js';
import { button, el, words } from './ui.js';

let pending = Promise.resolve();

function saveOrder(keys) {
  // Два блока меняют один порядок учётки. Следующая запись берёт результат предыдущей.
  const saved = pending.then(async () => {
    const [apiSources, mcpSources] = await Promise.all([api('GET', '/api/connections'), api('GET', '/api/mcp')]);
    const all = orderSourceGroups([...apiSources.items.map(item => sourceGroup('API', item)),
      ...mcpSources.items.map(item => sourceGroup('MCP', item))]).map(group => group.key);
    // Заменяем только позиции переставленных карточек. Сохраняем места второго блока
    // и API-подключений, отмеченных только в других разделах.
    const positions = new Set(all);
    const moved = keys.filter(key => positions.has(key));
    const movedKeys = new Set(moved);
    const order = all.map(key => movedKeys.has(key) ? moved.shift() : key);
    let profile;
    try {
      profile = await api('PATCH', '/api/me', { model_source_order: order });
    } catch (error) {
      if (!unknownOutcome(error)) throw error;
      profile = await api('GET', '/api/me').catch(() => null);
      if (profile?.model_source_order?.join() !== order.join()) throw error;
    }
    me.model_source_order = profile.model_source_order;
  });
  pending = saved.catch(() => {});
  return saved;
}

/** Сортировка готовых карточек на месте с сохранением в профиле. */
export function reorderConnections(list, cards, note) {
  if (cards.length < 2) return;
  let dragged = null, saving = false;

  function syncControls() {
    cards.forEach(({ up, down, handle }, index) => {
      up.disabled = saving || index === 0;
      down.disabled = saving || index === cards.length - 1;
      handle.draggable = !saving;
    });
  }

  async function move(card, target) {
    const index = cards.indexOf(card);
    if (saving || card.node.parentElement !== list || target === index || target < 0 || target >= cards.length) return;
    const before = card.node.nextSibling;
    const anchor = cards[target].node;
    list.insertBefore(card.node, index < target ? anchor.nextSibling : anchor);
    cards.splice(index, 1);
    cards.splice(target, 0, card);
    saving = true;
    syncControls();
    note.textContent = '';
    note.classList.remove('error', 'ok');
    try {
      await saveOrder(cards.map(({ key }) => key));
      if (list.isConnected && card.node.parentElement === list) note.textContent = tr("Сохранено");
    } catch (error) {
      cards.splice(target, 1);
      cards.splice(index, 0, card);
      if (card.node.parentElement === list) {
        list.insertBefore(card.node, before);
        if (list.isConnected) {
          note.textContent = words(error);
          note.classList.add('error');
        }
      }
    } finally {
      saving = false;
      syncControls();
    }
  }

  function clearDrag() {
    dragged?.node.classList.remove('source-dragging');
    dragged = null;
    list.querySelector('.source-drop')?.classList.remove('source-drop');
  }

  for (const card of cards) {
    const { node, title } = card;
    const moveButton = (glyph, label, cls, step) => button(glyph, { class: `btn btn-sm ${cls}`,
      title: label, 'aria-label': `${label} · ${title}` }, async event => {
      const keyboard = event.detail === 0;
      await move(card, cards.indexOf(card) + step);
      if (!keyboard || !node.isConnected || (document.activeElement !== document.body && !node.contains(document.activeElement))) return;
      const [primary, alternate] = step < 0 ? [card.up, card.down] : [card.down, card.up];
      (primary.disabled ? alternate : primary).focus();
    });
    card.up = moveButton('↑', tr("Выше"), 'source-up', -1);
    card.down = moveButton('↓', tr("Ниже"), 'source-down', 1);
    card.handle = el('span', { class: 'source-grip', title: tr("Перетащить подключение"), 'aria-hidden': 'true' }, icon('sort'));
    node.querySelector('.link-head').append(el('div', { class: 'link-buttons source-order-controls' }, card.handle, card.up, card.down));
    card.handle.addEventListener('dragstart', event => {
      if (saving) { event.preventDefault(); return; }
      dragged = card;
      event.dataTransfer.effectAllowed = 'move';
      event.dataTransfer.setData('application/x-studio-connection', card.key);
      event.dataTransfer.setDragImage(node, 18, 18);
      node.classList.add('source-dragging');
    });
    card.handle.addEventListener('dragend', clearDrag);
    node.addEventListener('dragover', event => {
      if (!dragged || dragged === card || saving) return;
      event.preventDefault();
      event.dataTransfer.dropEffect = 'move';
      node.classList.add('source-drop');
    });
    node.addEventListener('dragleave', event => {
      if (!node.contains(event.relatedTarget)) node.classList.remove('source-drop');
    });
    node.addEventListener('drop', event => {
      if (!dragged) return;
      event.preventDefault();
      const source = dragged;
      clearDrag();
      move(source, cards.indexOf(card));
    });
  }
  syncControls();
  // Если список перерисовался во время сохранения, применяем полученный порядок к новым узлам.
  pending.then(() => {
    if (!list.isConnected || saving) return;
    const ordered = orderSourceGroups(cards);
    if (cards.every((card, index) => card === ordered[index])) return;
    cards = ordered;
    list.append(...cards.map(({ node }) => node));
    syncControls();
  });
}
