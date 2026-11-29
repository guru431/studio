import { dayKey, dayTitle, keep } from './feed.js';
import { tr } from './i18n.js';
import { icon } from './icons.js';
import { el } from './ui.js';
import { openFeedRow, tableHead, timeOf, viewSwitch } from './views.js';

export function speechFeed({ pick, more, empty, status, selection }) {
  const days = new Map();
  const rows = new Map();
  const groups = el('div', { class: 'feed-days' });
  const footer = el('div', { class: 'feed-more', 'aria-live': 'polite' });
  const none = el('p', { class: 'muted feed-empty' }, empty);
  const next = el('button', { class: 'btn btn-sm', type: 'button', id: 'sp-more' });
  next.addEventListener('click', more);
  const headings = tableHead(['', tr("Текст"), tr("Голос"), tr("Время"), '']);
  const node = el('div', { class: 'speech-feed', id: 'speech-feed' }, headings, groups, footer);
  const layout = viewSwitch('speech', 'table', (view) => {
    node.dataset.view = view;
    if (view !== 'preview') pause();
  });
  node.dataset.view = layout.value;

  function group(key, created) {
    if (!days.has(key)) {
      const grid = el('div', { class: 'feed-grid' });
      const box = el('section', { class: 'feed-day' },
        el('h2', { class: 'feed-day-title' }, selection.dayTools(key), dayTitle(created)), grid);
      days.set(key, { box, grid });
    }
  }

  function row(item, selected) {
    const { id, text, state } = item;
    if (!rows.has(id)) {
      const open = el('button', { type: 'button', class: 'row-thumb sp-item', 'data-id': id }, icon('speech'));
      const prompt = el('p', { class: 'cell-prompt' });
      const voice = el('span');
      const stateLine = el('span', { class: 'tr-state' });
      const player = el('audio', { class: 'sp-preview-audio', controls: true, preload: 'none', hidden: true,
        'aria-label': tr("Аудио") });
      const download = el('a', { class: 'icon-btn sp-feed-download', download: '', hidden: true,
        title: tr("Скачать"), 'aria-label': tr("Скачать") }, icon('save'));
      const box = el('article', { class: 'card sp-feed-card', 'data-id': id }, open, prompt,
        el('div', { class: 'cell-meta' }, voice, stateLine), el('div', { class: 'cell-act' }, download), player);
      openFeedRow(box, open);
      open.addEventListener('click', () => pick(id, open));
      rows.set(id, { box, open, prompt, voice, stateLine, player, download });
    }
    const { box, open, prompt, voice, stateLine, player, download } = rows.get(id);
    selection.decorate(box, item);
    const excerpt = text.slice(0, 240);
    prompt.textContent = excerpt;
    open.setAttribute('aria-label', tr("Открыть запись: {0}", excerpt));
    open.dataset.state = state;
    if (selected) open.setAttribute('aria-current', 'true');
    else open.removeAttribute('aria-current');
    voice.textContent = item.voice_name || '';
    stateLine.textContent = [timeOf(item.created), status(item)].filter(Boolean).join(' · ');
    const src = item.media_id ? `/api/media/${encodeURIComponent(item.media_id)}` : null;
    if (player.getAttribute('src') !== src) {
      if (src) player.setAttribute('src', src);
      else {
        player.removeAttribute('src');
        player.load();
      }
    }
    player.hidden = !src;
    download.hidden = !src;
    if (src) download.href = src + '?download=1';
    else download.removeAttribute('href');
    return box;
  }

  function paint({ items, current, done, paging }) {
    const byDay = new Map();
    const seen = new Set();
    for (const item of items) {
      const key = dayKey(item.created);
      if (!byDay.has(key)) byDay.set(key, []);
      byDay.get(key).push(row(item, current?.id === item.id));
      group(key, item.created);
      seen.add(item.id);
    }
    for (const [id, { player }] of rows) {
      if (seen.has(id)) continue;
      player.pause();
      rows.delete(id);
    }
    for (const key of days.keys()) if (!byDay.has(key)) days.delete(key);
    const boxes = [];
    for (const [key, cards] of byDay) {
      const { box, grid } = days.get(key);
      keep(grid, cards);
      boxes.push(box);
    }
    keep(groups, boxes);
    next.disabled = paging;
    const label = paging ? tr("Загружаю…") : tr("Показать ещё");
    if (next.textContent !== label) next.textContent = label;
    keep(footer, items.length ? (done ? [] : [next]) : [none]);
    selection.sync();
  }

  function pause() {
    for (const { player } of rows.values()) player.pause();
  }

  return { node, control: layout.node, paint, pause };
}
