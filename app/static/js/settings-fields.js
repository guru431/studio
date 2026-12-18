/* Общие поля и подписи настроек. */
import { locale, tr } from './i18n.js';
import { dateOnly, dateTime } from './time.js';
import { el, plural } from './ui.js';

/* ---- «Учётка»: оформление, защита, уведомления, данные ------------------------------ */

export function say(node, text, kind) {
  node.textContent = text;
  node.classList.toggle('error', kind === 'error');
  node.classList.toggle('ok', kind === 'ok');
}

export function status(id) {
  return el('p', { class: 'status', id, 'aria-live': 'polite' });
}

export function day(ts) {
  return dateOnly(ts, { day: 'numeric', month: 'long' });
}

const UNITS = [tr("Б"), tr("КиБ"), tr("МиБ"), tr("ГиБ"), tr("ТиБ")];

export function sizeText(bytes) {
  let n = bytes;
  let i = 0;
  while (n >= 1024 && i < UNITS.length - 1) {
    n /= 1024;
    i += 1;
  }
  return `${i ? n.toLocaleString(locale(), { maximumFractionDigits: 1 }) : n} ${UNITS[i]}`;
}

export function filesText(n) {
  return `${n} ${plural(n, [tr("файл"), tr("файла"), tr("файлов")])}`;
}

export function recordsText(n) {
  return `${n} ${plural(n, [tr("запись"), tr("записи"), tr("записей")])}`;
}

export function momentText(ts) {
  return dateTime(ts, { day: 'numeric', month: 'long', hour: '2-digit', minute: '2-digit' });
}

/** Очередь удаления словами: пуста — kind 'ok'. */
export function queueText(pending) {
  return pending.files ? [tr("Ждут удаления на хранилище: {0} (с {1}) — ", filesText(pending.files), momentText(pending.since))
    + tr("удалятся, когда оно станет доступно"), ''] : [tr("Очередь удаления пуста: удалённое стёрто и с хранилища"), 'ok'];
}
