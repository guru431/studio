import { tr } from './i18n.js';
import { el } from './ui.js';

export function minutesKind(optional = false) {
  const values = [['meeting', tr("Протокол встречи")], ['conference', tr("Сводка конференции")],
    ['lecture', tr("Конспект лекции")], ['review', tr("Обзор материала")], ['interview', tr("Сводка интервью")],
    ['briefing', tr("Конспект инструктажа")], ['incident', tr("Разбор инцидента")]];
  if (optional) values.unshift(['', tr("Без протокола")]);
  return el('select', { class: 'input', 'aria-label': tr("Форма протокола") },
    ...values.map(([value, name]) => el('option', { value }, name)));
}
