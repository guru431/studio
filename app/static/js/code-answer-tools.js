/* Под ответом «Агентов» (спека 2026-11-25, п. 10): «Копировать» — весь текст ответа разметкой в буфер, и модель,
 * когда помощник её сообщает. Запросов модуль не делает; «Прочитать» здесь нет — текст агентского чата в базу
 * (запись «Озвучки») не пишется. */
import { copyMessageButton, el } from './ui.js';

/** Модель и действия в одном ряду под ответом. */
export function answerTools(node, { text, model }) {
  node.querySelector(':scope > .msg-answer-footer')?.remove();
  const name = typeof model === 'string' && model ? el('p', { class: 'msg-model muted small' }, model) : null;
  const copy = typeof text === 'string' && text.trim() ? copyMessageButton(text, null, { iconOnly: true }) : null;
  if (name || copy) node.append(el('div', { class: 'msg-answer-footer' }, name,
    copy && el('div', { class: 'msg-actions code-msg-actions' }, copy)));
}
