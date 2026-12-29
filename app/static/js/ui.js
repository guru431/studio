import { language, message, tr } from './i18n.js';
import { api } from './api.js';
import { icon, iconButton } from './icons.js';
/* Мелочи разметки для разделов: элемент, поле с местом под отказ, своё окно <dialog>.
 *
 * Текст сервера — только через textContent (el() добавляет строки текстовыми узлами), innerHTML
 * с данными нигде. Окно кладётся внутрь раздела: раздел сменился — окна ушли вместе с ним. */

/** Элемент: атрибуты строками (true — пустой атрибут, false/null — нет), дети — узлы и строки. */
export function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === true) node.setAttribute(key, '');
    else if (value !== false && value !== null && value !== undefined) node.setAttribute(key, value);
  }
  node.append(...children.filter((c) => c !== null && c !== undefined));
  return node;
}

/** Фокус ввода на компьютере после снятия шторки раздела, без прокрутки и клавиатуры телефона. */
export function focusDesktop(input) {
  if (!matchMedia('(hover: hover) and (pointer: fine)').matches) return;
  const active = document.activeElement;
  requestAnimationFrame(() => {
    if (!input.isConnected || input.closest('[inert], [hidden]') || !input.getClientRects().length
        || getComputedStyle(input).visibility !== 'visible' || document.activeElement !== active
        || document.querySelector('dialog[open]')) return;
    input.focus({ preventScroll: true });
  });
}

let fields = 0;

/** Подпись, поле и строка отказа `p.error[data-for=key]` под ним. */
export function field(label, input, key) {
  if (!input.id) input.id = `f${++fields}`;
  return el('div', { class: 'field' }, el('label', { for: input.id }, label), input,
    el('p', { class: 'error', 'data-for': key, 'aria-live': 'polite' }));
}

/** Поле PIN компьютера: не password и класть вне <form> — исчезнув после удачного запроса, они дали бы менеджеру
 *  паролей сохранить PIN в синхронизируемое хранилище браузера; точки вместо цифр — `.computer-pin` (app.css). */
export function computerPin(attrs = {}) {
  return el('input', { class: 'input computer-pin', type: 'text', inputmode: 'numeric', autocomplete: 'off',
    autocapitalize: 'off', autocorrect: 'off', spellcheck: 'false', maxlength: '64', ...attrs });
}

/** Строка ожидания с очередью карты (поле `card` сервера, card.py): «… · карта занята: ролик · ещё примерно 6 мин ·
 * перед вами заданий: 2»; `busy` null — карту держит не студия. Нет поля — строка как есть. */
export function withCard(text, card) {
  if (!card) return text;
  const kinds = { image: tr("картинка"), description: tr("описание фото"), translation: tr("перевод промпта"),
    video: tr("ролик"), transcript: tr("расшифровка"), speech: tr("озвучка"), scan: tr("распознавание"),
    translate: tr("перевод"), chat: tr("ответ чата") };
  const parts = [card.busy ? tr("карта занята: {0}", kinds[card.busy] || card.busy) : tr("карта занята другим клиентом")];
  if (card.minutes) parts.push(tr("ещё примерно {0} мин", card.minutes));
  if (card.ahead) parts.push(tr("перед вами заданий: {0}", card.ahead));
  return [text, ...parts].filter(Boolean).join(' · ');
}

/** Слова отказа с заглавной буквы. */
export function words(err) {
  const text = message((err && err.message) || err || tr("Не получилось"));
  return text.charAt(0).toUpperCase() + text.slice(1);
}

/** Отказ — под поле `data-for` (по карте код → поле), прочее — в `fallback`. Прежние отказы стираются. */
export function showError(box, err, codes, fallback) {
  for (const p of box.querySelectorAll('.error[data-for]')) p.textContent = '';
  const target = box.querySelector(`.error[data-for="${(codes && codes[err && err.code]) || fallback}"]`);
  if (target) target.textContent = words(err);
}

/** Форма слова для числа: forms — [1 картинку, 2 картинки, 5 картинок]; 11–14 — третья. */
export function plural(n, [one, few, many]) {
  if (language() === 'en') return n === 1 ? one : many;
  const tens = n % 100;
  const units = n % 10;
  if (tens >= 11 && tens <= 14) return many;
  if (units === 1) return one;
  return units >= 2 && units <= 4 ? few : many;
}

/** Кнопка; `onClick` получает событие. */
export function button(text, attrs = {}, onClick) {
  const node = el('button', { type: 'button', class: 'btn', ...attrs }, text);
  if (onClick) node.addEventListener('click', onClick);
  return node;
}

export function copyMessageButton(text, write = null, { iconOnly = false } = {}) {
  let timer;
  const label = tr("Копировать");
  const status = el('span', iconOnly ? { class: 'sr', 'aria-live': 'polite' } : {}, label);
  const copy = button(status, { class: iconOnly ? 'icon-btn msg-copy' : 'btn btn-sm msg-copy',
    title: iconOnly ? label : null }, async () => {
    try {
      const result = write ? await write() : await navigator.clipboard.writeText(text);
      paint(result || tr("Скопировано"), result ? 'info' : 'check');
    } catch {
      paint(tr("Не вышло"), 'info');
    }
    clearTimeout(timer);
    timer = setTimeout(() => paint(label, 'copy'), 1500);
  });
  if (iconOnly) copy.prepend(icon('copy'));
  function paint(value, glyph) {
    status.textContent = value;
    if (iconOnly) copy.firstChild.replaceWith(icon(glyph));
  }
  return copy;
}

export const agentInstallers = {
  android: { name: 'Android', icon: 'android', href: '/api/agent/download?platform=android', file: 'studio-agent-android.apk' },
  win32: { name: 'Windows', icon: 'windows', href: '/api/agent/download', file: 'studio-agent-setup.exe' },
  darwin: { name: 'macOS', icon: 'apple', href: '/api/agent/download?platform=macos', file: 'studio-agent-setup.pkg' },
  linux: { name: 'Linux', icon: 'linux', href: '/api/agent/download?platform=linux', file: 'studio-agent-setup.sh' },
};

export function androidInstaller() {
  return el('a', { id: 'agent-download-android', class: 'btn', href: agentInstallers.android.href,
    download: agentInstallers.android.file }, tr("Скачать для Android (.apk)"));
}

export function agentDownload(apk = null) {
  const command = el('code', { 'aria-live': 'polite' });
  const origin = el('code', { id: 'agent-install-origin' }, location.origin);
  async function copyText(node, control) {
    try {
      await navigator.clipboard.writeText(node.textContent);
      control.textContent = tr("Скопировано");
    } catch {
      const range = document.createRange();
      range.selectNodeContents(node);
      const selection = window.getSelection();
      selection.removeAllRanges();
      selection.addRange(range);
    }
  }
  const copy = button(tr("Копировать"), { class: 'btn', hidden: true }, () => copyText(command, copy));
  const copyOrigin = button(tr("Копировать адрес"), { class: 'btn', id: 'agent-install-copy-origin' }, () => copyText(origin, copyOrigin));
  const commandBox = el('div', { class: 'agent-install-result', hidden: true },
    el('p', { class: 'agent-install-command' }, command), copy);
  const getCommand = button(tr("Получить команду для Linux"), { class: 'btn', id: 'agent-install-linux-command' }, async () => {
    getCommand.disabled = true;
    commandBox.hidden = true;
    copy.hidden = true;
    copy.textContent = tr("Копировать");
    command.textContent = '';
    try {
      const result = await api('POST', '/api/agents/linux-install');
      command.textContent = result.command;
      copy.hidden = false;
    } catch (err) {
      command.textContent = words(err);
    } finally {
      commandBox.hidden = false;
      getCommand.disabled = false;
    }
  });
  return el('div', { class: 'agent-download' },
    el('p', { class: 'agent-install-note', role: 'note' },
      tr("Установите мост на устройство, которое хотите подключить к Студии.")),
    el('div', { class: 'agent-install-platforms' },
      el('a', { id: 'agent-download', class: 'btn btn-accent', href: agentInstallers.win32.href, download: agentInstallers.win32.file },
        tr("Скачать для Windows (.exe)")),
      el('a', { id: 'agent-download-macos', class: 'btn', href: agentInstallers.darwin.href, download: agentInstallers.darwin.file },
        tr("Скачать для macOS (.pkg)")),
      el('a', { id: 'agent-download-linux', class: 'btn', href: agentInstallers.linux.href, download: agentInstallers.linux.file },
        tr("Скачать для Linux (.sh)")), apk ? androidInstaller() : null, getCommand, commandBox),
    el('p', { class: 'muted small agent-download-needs' }, tr("Установите нужных помощников отдельно. В Windows x64 и macOS 13+ Python входит в комплект. В Linux для запуска установщика нужен Python 3.11+.")),
    el('p', { class: 'agent-download-steps' }, tr("В Windows и macOS откройте установщик и вставьте этот адрес в поле «Адрес студии». В Linux получите команду и выполните её в терминале в течение 10 минут.")),
    el('div', { class: 'agent-install-origin-row' }, origin, copyOrigin));
}

/** Окно поверх раздела: заголовок, содержимое, «Отмена» (`.dialog-close`) и кнопки действий.
 * Закрылось (Escape, «Отмена», close()) — убирается со страницы. `guard()` — false: «Отмена», Escape и «Назад»
 * Android окно не закрывают (guard сам спрашивает); close() кода закрывает всегда. */
let dialogNumber = 0;

function closeProtectedDialogs(event) {
  for (const dialog of document.querySelectorAll('dialog[open][data-lock-section]')) {
    const sections = event.detail?.sections || (event.type === 'studio-code-clear' ? ['code'] : ['*']);
    if (dialog.dataset.lockSection === '*' || sections.includes('*') || sections.includes(dialog.dataset.lockSection)) dialog.close();
  }
}
for (const name of ['studio-locked', 'studio-sections-locked', 'studio-code-clear']) {
  document.addEventListener(name, closeProtectedDialogs);
}
window.addEventListener('hashchange', closeProtectedDialogs);

export function dialogContents(id, title, contents, onClose) {
  const heading = el('h2', { id }, title);
  if (!onClose) return [heading, ...contents];
  const close = iconButton('x', tr("Закрыть"));
  close.addEventListener('click', onClose);
  return [el('div', { class: 'dialog-heading' }, heading, close),
    el('div', { class: 'dialog-content' }, ...contents)];
}

export function openDialog(host, { id, title, body = [], actions = [], cancelText = tr("Отмена"), guard = null, signal,
                                  lockSection = null, closeInHeading = false }) {
  const close = button(cancelText, { class: 'btn dialog-close' });
  const label = id ? `${id}-title` : `studio-dialog-title-${++dialogNumber}`;
  const requestClose = () => { if (!guard || guard()) dialog.close(); };
  const dialog = el('dialog', { class: 'dialog', id, 'aria-labelledby': label, 'data-lock-section': lockSection },
    ...dialogContents(label, title, [...body, el('div', { class: 'actions' }, close, ...actions)],
      closeInHeading ? requestClose : null));
  close.addEventListener('click', requestClose);
  if (guard) dialog.addEventListener('cancel', (event) => { if (!guard()) event.preventDefault(); });
  const abort = () => dialog.close();
  dialog.addEventListener('close', () => {
    signal?.removeEventListener('abort', abort);
    dialog.remove();
  });
  signal?.addEventListener('abort', abort, { once: true });
  host.append(dialog);
  dialog.showModal();
  if (signal?.aborted || lockSection && document.documentElement.classList.contains('shrouded')) abort();
  return dialog;
}

/** Окно «Переименовать» записи раздела (расшифровка, скан): в поле — имя без расширения, его сохраняет сервер
 * (documents.rename); save(имя) — Promise ответа, отказ — словами в окне. */
export function renameDialog(host, { id, name, save }) {
  const ext = /\.(?=[0-9a-z]*[a-z])[0-9a-z]{1,8}$/i.exec(name);
  const input = el('input', { class: 'input', name: 'name', maxlength: '200', autocomplete: 'off',
    value: ext && ext.index > 0 ? name.slice(0, ext.index) : name });
  const fail = el('p', { class: 'error' });
  const ok = button(tr("Сохранить"), { class: 'btn btn-accent', id: `${id}-save` });
  const dialog = openDialog(host, { id, title: tr("Переименовать"), body: [field(tr("Название"), input, 'name'), fail],
    actions: [ok] });
  const submit = async () => {
    if (ok.disabled) return;
    ok.disabled = true;
    try {
      await save(input.value);
      dialog.close();
    } catch (err) {
      fail.textContent = words(err);
      ok.disabled = false;
    }
  };
  ok.addEventListener('click', submit);
  input.addEventListener('keydown', (event) => {
    if (event.key === 'Enter') {
      event.preventDefault();
      submit();
    }
  });
  input.focus();
  input.select();
  return dialog;
}
