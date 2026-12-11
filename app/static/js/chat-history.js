import { tr } from './i18n.js';
import { iconButton } from './icons.js';
import { menuItem, popupMenu } from './menu.js';
import { el } from './ui.js';

export function historySearch({ inputId, scopeId, contentSearch = true, contentPlaceholder = tr("Слова из переписки") }) {
  const titlePlaceholder = tr("Поиск по названиям чатов");
  const input = el('input', { id: inputId, class: 'input code-chat-search', type: 'search',
    placeholder: titlePlaceholder, 'aria-label': tr("Поиск чатов"), autocomplete: 'off', maxlength: '200' });
  const label = el('span', {}, tr("По заголовкам"));
  const scope = el('button', { type: 'button', id: scopeId, class: 'btn btn-sm code-search-scope',
    role: 'switch', 'aria-checked': 'false', 'aria-label': tr("Поиск по содержимому"), hidden: !contentSearch },
    el('span', { class: 'code-search-switch', 'aria-hidden': 'true' }), label);
  const byContent = () => scope.getAttribute('aria-checked') === 'true';
  scope.addEventListener('click', () => {
    const active = !byContent();
    scope.setAttribute('aria-checked', String(active));
    label.textContent = active ? tr("По содержимому") : tr("По заголовкам");
    input.placeholder = active ? contentPlaceholder : titlePlaceholder;
    input.dispatchEvent(new Event('input'));
  });
  const heading = el('h2', { class: 'chat-history-title' }, tr("Прошлые чаты"));
  const row = el('div', { class: 'code-session-search' }, input, scope);
  return { heading, row, input, byContent };
}

export function historyMenu(title, items) {
  const label = tr("Действия с чатом · {0}", title);
  const more = iconButton('more', label, { class: 'icon-btn code-chat-more',
    title: label, 'aria-haspopup': 'menu', 'aria-expanded': 'false' });
  const menu = el('div', { class: 'code-chat-menu', 'aria-label': label });
  const popup = popupMenu(more, menu, { align: 'end' });
  menu.append(...items.map(([text, cls, open]) => menuItem(text, { attrs: { class: cls }, onSelect: () => {
    popup.close(true);
    open();
  } })));
  return [more, menu];
}
