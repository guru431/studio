import { tr } from './i18n.js';
/* Вид ленты разделов «Фото», «Видео» и «Аудио»: превью (крупно, с промптом), плитка (сетка) и
 * таблица (строка на запись). Кнопка с меню — в шапке раздела; выбор живёт в учётке (me.views, PATCH
 * /api/me) и одинаков на всех её устройствах. Вид ставится атрибутом data-view ленты, по нему и
 * раскладывает CSS. */
import { api, me } from './api.js';
import { timeOnly } from './time.js';
import { el, openDialog } from './ui.js';
import { icon } from './icons.js';
import { menuItem, popupMenu } from './menu.js';

const VIEWS = [['preview', tr("Превью")], ['tiles', tr("Плитка")], ['table', tr("Таблица")]];   // значки — icons.js по имени вида

/** Кнопка вида раздела `section` с меню из трёх видов → { node, value }; onChange(вид) — после смены.
 * Меню — общий компонент menu.js: выбор, Escape (фокус — на кнопку) и нажатие вне закрывают его. */
export function viewSwitch(section, fallback, onChange) {
  const saved = me.views[section];
  let value = VIEWS.some((v) => v[0] === saved) ? saved : fallback;
  const toggle = el('button', { type: 'button', class: 'icon-btn view-toggle', id: `${section}-view` });
  const items = VIEWS.map(([name, label]) => menuItem(label, { radio: true, before: icon(name),
    attrs: { class: 'view-option', id: `${section}-view-${name}`, 'data-view': name },
    onSelect: () => {
      popup.close(true);
      if (name === value) return;
      value = name;
      me.views[section] = name;
      // вид уже сменён; без сети не запомнится — сохранится при следующем выборе
      api('PATCH', '/api/me', { views: { [section]: name } }).catch(() => {});
      paint();
      onChange(name);
    } }));
  const menu = el('div', { class: 'view-menu', id: `${section}-view-menu`, role: 'menu', 'aria-label': tr("Вид ленты") },
    ...items);
  const node = el('div', { class: 'view-pick' }, toggle, menu);
  const popup = popupMenu(toggle, menu, { align: 'end' });

  function paint() {
    const [, label] = VIEWS.find((v) => v[0] === value);
    toggle.replaceChildren(icon(value), icon('down', 'ico caret'));
    toggle.setAttribute('aria-label', tr("Вид ленты: {0}", label));
    toggle.title = tr("Вид ленты: {0}", label);
    for (const b of items) b.setAttribute('aria-checked', String(b.dataset.view === value));
  }
  paint();
  return { node, get value() { return value; } };
}

/** Модели истории для пункта «Модель» в меню ленты. Выбор действует до выхода из раздела. */
export function modelFilter(section, label, onChange) {
  let value = null;
  const models = new Set();
  const name = (model) => model === null ? tr("Все модели") : label(model);

  function add(model) {
    if (model) models.add(model);
  }

  function open(host) {
    const select = el('select', { class: 'input', id: `${section}-model-filter`, 'aria-label': tr("Модель") },
      ...[null, ...models].map(model => el('option', { value: model ?? '' }, name(model))));
    select.value = value ?? '';
    const apply = el('button', { type: 'button', class: 'btn btn-accent', id: `${section}-filter-apply` }, tr("Применить"));
    const dialog = openDialog(host, { id: `${section}-model-filter-dialog`, title: tr("Модель"), body: [select], actions: [apply] });
    apply.addEventListener('click', () => {
      dialog.close();
      const next = select.value || null;
      if (next === value) return;
      value = next;
      onChange(value);
    });
  }

  api('GET', '/api/search/models').then(({ models: all }) => {
    for (const model of all[section] || []) add(model);
  }, () => {});
  return { open, add, set(model) { add(model); value = model; }, get value() { return value; } };
}

/** Открытие строки с сохранением отдельной кнопки для клавиатуры и действий рядом с ней. */
export function openFeedRow(row, opener) {
  row.classList.add('feed-open-row');
  row.addEventListener('click', (event) => {
    if (event.target.closest('button, a, audio, video, input, select, textarea')) return;
    opener.click();
  });
}

/** Строка заголовков вида «Таблица» (над лентой, видна только в нём). */
export function tableHead(titles) {
  return el('div', { class: 'feed-head', 'aria-hidden': 'true' }, ...titles.map((t) => el('span', {}, t)));
}

/** Время записи «14:05» (день — в заголовке группы ленты). */
export function timeOf(created) {
  return timeOnly(created);
}
