import { locale, tr } from './i18n.js';
import { el } from './ui.js';

export function contextMeter(id, { estimated = false } = {}) {
  const text = el('span', { id: `${id}-text`, class: 'code-context-value' }, '—');
  const meter = el('meter', { id: `${id}-meter`, class: 'sr', min: '0', max: '100', value: '0', hidden: true });
  const node = el('button', { type: 'button', id, class: 'code-context', 'aria-haspopup': 'dialog' }, meter, text);

  function set(used, limit) {
    const known = Number.isFinite(used) && used >= 0 && Number.isFinite(limit) && limit > 0;
    const percent = known ? Math.min(100, Math.round(1000 * used / limit) / 10) : 0;
    meter.value = percent;
    meter.hidden = !known;
    text.textContent = known ? `${Math.round(percent)}%` : '—';
    node.style.setProperty('--context-percent', `${percent}%`);
    if (known) {
      node.dataset.level = percent < 50 ? 'green' : percent < 70 ? 'yellow' : percent < 90 ? 'orange' : 'red';
      node.dataset.used = String(used);
      node.dataset.limit = String(limit);
      const count = (value) => value.toLocaleString(locale());
      node.title = estimated ? tr("Контекст ~{0} % ({1} из {2})", Math.round(percent), count(used), count(limit))
        : tr("{0} / {1} токенов · Подробности сессии", count(used), count(limit));
      node.setAttribute('aria-label', estimated ? node.title : tr("Контекст заполнен на {0}%. Подробности сессии", percent));
    } else {
      delete node.dataset.level;
      delete node.dataset.used;
      delete node.dataset.limit;
      node.title = tr("Контекст: нет данных");
      node.setAttribute('aria-label', node.title);
    }
  }

  set();
  return { node, set };
}
