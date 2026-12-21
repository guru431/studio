/* Под ответом «Агентов» (спека 2026-11-25, п. 10): «Копировать» — весь текст ответа разметкой в буфер, и модель,
 * когда помощник её сообщает. Запросов модуль не делает; «Прочитать» здесь нет — текст агентского чата в базу
 * (запись «Озвучки») не пишется. */
import { copyMessageButton, el } from './ui.js';
import { messageTime } from './message-menu.js';

/** Модель и действия в одном ряду под ответом. */
export function answerTools(node, { text, model, time }) {
  const old = node.querySelector(':scope > .msg-answer-footer');
  const name = typeof model === 'string' && model ? el('p', { class: 'msg-model muted small', title: model }, model) : null;
  const copy = typeof text === 'string' && text.trim() ? copyMessageButton(text, null, { iconOnly: true }) : null;
  const row = el('div', { class: 'msg-answer-footer' }, messageTime(time), name,
    copy && el('div', { class: 'msg-actions code-msg-actions' }, copy));
  if (old) old.replaceWith(row);
  else node.append(row);
}
