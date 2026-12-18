/* У системного буфера нет общего для браузеров формата набора файлов с текстом.
 * В HTML — случайная метка последнего копирования. Сами вложения остаются в этой вкладке.
 * Совпадения текста для вставки файлов недостаточно. */
import { tr } from './i18n.js';
import { copyMessageButton, el } from './ui.js';

let copied = null;
function forgetCopied(event) {
  const sections = event.detail?.sections || ['*'];
  if (copied && (sections.includes('*') || sections.includes(copied.section))) copied = null;
}
document.addEventListener('studio-locked', forgetCopied);
document.addEventListener('studio-sections-locked', forgetCopied);
document.addEventListener('studio-signed-out', forgetCopied);
document.addEventListener('studio-code-clear', () => { if (copied?.section === 'code') copied = null; });

export function requestCopyButton(section, text, files, payload, png = null) {
  if (!files?.length) return text ? copyMessageButton(text, null, { iconOnly: true }) : null;
  const plain = [text, ...files.map(f => f.name)].filter(Boolean).join('\n');
  const copy = copyMessageButton(plain, async () => {
    if (!window.ClipboardItem || !navigator.clipboard?.write) {
      await navigator.clipboard.writeText(plain);
      return tr("Скопирован только текст");
    }
    const id = 'studio-request-' + crypto.randomUUID();
    const html = el('pre', { id }, plain).outerHTML;
    const entry = { id, section, text, payload };
    copied = entry;
    try {
      // Safari требует вызова write до первого await.
      await navigator.clipboard.write([new ClipboardItem({
        'text/plain': new Blob([plain], { type: 'text/plain' }),
        'text/html': new Blob([html], { type: 'text/html' }),
        ...(png ? { 'image/png': png() } : {}),
      })]);
    } catch (error) {
      if (copied === entry) copied = null;
      throw error;
    }
  }, { iconOnly: true });
  copy.dataset.attachments = '1';
  copy.title = tr("Копировать с вложениями для вставки в этом разделе вкладки");
  return copy;
}

export function requestPaste(field, section, add) {
  field.addEventListener('paste', event => {
    const item = copied;
    if (item?.section !== section || !event.clipboardData?.getData('text/html').includes(item.id)) return;
    event.preventDefault();
    event.stopPropagation();   // fileDrop не должен ещё раз добавить картинку из буфера
    if (field.readOnly || field.disabled) return;
    const { value, selectionStart, selectionEnd } = field;
    add(item.payload, () => {
      if (copied !== item || !field.isConnected || field.value !== value || field.readOnly || field.disabled) return false;
      field.setRangeText(item.text, selectionStart, selectionEnd, 'end');
      field.dispatchEvent(new Event('input', { bubbles: true }));
      return true;
    });
  });
}
