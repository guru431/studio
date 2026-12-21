/* Мост добавляет к запросу пути временных документов (attachments.Files.prompt).
 * Повторно отправлять их нельзя. Исходные файлы последних заданий живут только в памяти вкладки. */
import { tr } from './i18n.js';
import { IMAGE_TYPES } from './code-attach-limits.js';

const TRAILER = '\n\nAttached files are available on this computer until the task finishes. '
  + 'Read the files you need at the given paths; the names below are file metadata.\n';
const recent = new Map();
document.addEventListener('studio-code-clear', () => recent.clear());

export function rememberPrompt(key, position, text, images, time) {
  if (!Number.isInteger(position)) return;
  const index = `${key}/${position}`;
  recent.delete(index);
  if (!images.length && !Number.isFinite(time)) return;
  recent.set(index, { text, images, time, size: text.length * 2 + images.reduce((sum, i) => sum + i.size, 0) });
  let bytes = [...recent.values()].reduce((sum, row) => sum + row.size, 0);
  while (recent.size > 12 || bytes > 32 * 1024 * 1024) {
    const first = recent.keys().next().value;
    bytes -= recent.get(first).size;
    recent.delete(first);
  }
}

export function historyPrompt(key, position, message) {
  if (message.role !== 'user') return message;
  let text = typeof message.text === 'string' ? message.text : '';
  const at = text.lastIndexOf(TRAILER);
  let missing = [];
  if (at >= 0) {
    try {
      const files = JSON.parse(text.slice(at + TRAILER.length));
      if (Array.isArray(files) && files.length && files.every(f => typeof f?.name === 'string' && typeof f.path === 'string')) {
        text = text.slice(0, at);
        missing = files.map(f => f.name);
      }
    } catch { /* Обычное сообщение с похожим текстом. */ }
  }
  const sent = recent.get(`${key}/${position}`);
  if (sent && sent.text === text && (!sent.id || sent.id === message.id)) {
    sent.id = message.id;
    return { ...message, text, ...(sent.images.length ? { images: sent.images } : { missing }),
      time: message.time ?? sent.time };
  }
  return { ...message, text, missing };
}

export function readAttachment(file, name = file.name) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve({ mime: file.type || 'application/octet-stream', data: String(reader.result).split(',')[1] || '',
      name: name || tr("Вложение"), size: file.size });
    reader.onerror = () => reject(new Error(tr("Не получилось прочитать изображение")));
    reader.readAsDataURL(file);
  });
}

/** Ссылки на снимки истории привязаны к исходному чату, а не к будущей ветке. */
export async function promptFiles(source, api, validate) {
  const files = [];
  for (const item of source.images || []) {
    if (typeof item.data === 'string') files.push({ ...item });
    else {
      if (!source.url || !source.id || !Number.isInteger(item.index)) throw new Error(tr("Изображение недоступно"));
      const response = await api('POST', source.url, { message_id: source.id, index: item.index });
      const blob = await response.blob();
      if (!IMAGE_TYPES.has(blob.type) || !blob.size) throw new Error(tr("Изображение недоступно"));
      files.push(await readAttachment(blob, item.name));
    }
    validate(files);
  }
  return files;
}
