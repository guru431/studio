import { el } from './ui.js';
import { tr } from './i18n.js';

/** Размер панели считается по видимым целым строкам, а сохраняется их количество. */
export function computerSplit(root, pane, list, status, footer, key, order) {
  const grip = el('div', { class: 'code-panel-split', role: 'separator', tabindex: '0',
    'aria-label': tr("Высота списка компьютеров"), 'aria-controls': list.id, 'aria-orientation': 'horizontal' });
  const controls = el('div', { class: 'code-panel-divider', hidden: true }, grip, order);
  pane.after(controls);
  let preferred = null;
  let rows = [];
  let count = 0;
  let drag = null;
  try {
    const saved = Number(localStorage.getItem(key));
    if (Number.isSafeInteger(saved) && saved > 0) preferred = saved;
  } catch { /* Хранилище недоступно. */ }

  function resize() {
    controls.hidden = list.childElementCount < 2;
    if (!root.clientHeight || !list.getClientRects().length || !list.childElementCount) {
      pane.style.removeProperty('--code-agents-size');
      rows = [];
      return;
    }
    const style = getComputedStyle(pane);
    const chrome = parseFloat(style.paddingTop) + parseFloat(style.paddingBottom)
      + parseFloat(style.borderTopWidth) + parseFloat(style.borderBottomWidth);
    const top = list.getBoundingClientRect().top;
    const heights = [...list.children].map(row => row.getBoundingClientRect().bottom - top + chrome);
    const max = root.clientHeight - controls.offsetHeight - status.offsetHeight - footer.offsetHeight - 64;
    rows = heights.filter((height, index) => !index || height <= max);
    const initial = Math.max(1, rows.filter(height => height <= root.clientHeight * 0.42).length);
    count = Math.min(rows.length, preferred ?? initial);
    pane.style.setProperty('--code-agents-size', `${rows[count - 1]}px`);
    grip.setAttribute('aria-valuemin', '1');
    grip.setAttribute('aria-valuemax', String(rows.length));
    grip.setAttribute('aria-valuenow', String(count));
  }

  function select(index) {
    if (!rows.length) return;
    preferred = Math.max(1, Math.min(rows.length, index));
    try { localStorage.setItem(key, String(preferred)); } catch { /* Хранилище недоступно. */ }
    resize();
  }

  grip.addEventListener('pointerdown', event => {
    if (event.button !== 0 || drag || rows.length < 2) return;
    pane.scrollTop = 0;
    grip.focus({ preventScroll: true });
    drag = { id: event.pointerId, offset: event.clientY - grip.getBoundingClientRect().top };
    grip.setPointerCapture(event.pointerId);
  });
  grip.addEventListener('pointermove', event => {
    if (drag?.id !== event.pointerId || !rows.length) return;
    const height = event.clientY - pane.getBoundingClientRect().top - drag.offset;
    const next = rows.findIndex((value, index) => index === rows.length - 1 || height <= (value + rows[index + 1]) / 2);
    if (next + 1 !== count) select(next + 1);
  });
  grip.addEventListener('lostpointercapture', () => { drag = null; });
  grip.addEventListener('keydown', event => {
    const next = { ArrowUp: count - 1, ArrowDown: count + 1, Home: 1, End: rows.length }[event.key];
    if (next === undefined) return;
    event.preventDefault();
    pane.scrollTop = 0;
    select(next);
  });
  const observer = new ResizeObserver(resize);
  for (const node of [root, list, footer, status]) observer.observe(node);
  return { resize, disconnect: () => observer.disconnect() };
}
