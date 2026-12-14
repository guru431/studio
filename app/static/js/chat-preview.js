/* Окно HTML и SVG ответа «Чата» (спека 2026-11-25-studio-skills-status-local-models, п. 25; сервер — chat_preview.py):
 * у блока кода `html` или `svg` готового ответа — «Открыть» рядом с «Копировать». Нажатие отдаёт текст блока телом
 * POST …/preview (не адресом: адрес пишут журналы) и открывает окно с `iframe sandbox="allow-scripts"` без
 * `allow-same-origin` — ни cookie, ни страниц Студии; документ отдаёт сервер своим CSP без сети. В защищённом диалоге
 * и у блока больше PREVIEW_MAX кнопки нет. */
import { tr } from './i18n.js';
import { api } from './api.js';
import { el, openDialog } from './ui.js';

export const PREVIEW_MAX = 2 * 1024 * 1024;     // как chat_preview.PREVIEW_MAX: байты UTF-8 блока

/** Ссылки фрагмента ответа (`links` — прежние, например resultPathLinks, или null) с кнопками «Открыть».
 * `allowed()` — исходный диалог открыт, ответ перечитан с сервера, защищённого источника нет; `chatId` — его id;
 * `failed(err)` — отказ сервера. */
export function previewLinks(links, { host, chatId, allowed, failed }) {
  return { ...(links || {}), decorate(fragment) {
    links?.decorate?.(fragment);
    if (!allowed()) return;
    for (const code of fragment.querySelectorAll('pre > code.language-html, pre > code.language-svg')) {
      const text = code.textContent;
      if (new Blob([text]).size > PREVIEW_MAX) continue;
      const kind = code.classList.contains('language-svg') ? 'svg' : 'html';
      const open = el('button', { type: 'button', class: 'preview-open', 'data-kind': kind }, tr("Открыть"));
      open.addEventListener('click', () => show(host, chatId, kind, text, open, allowed, failed));
      const pre = code.parentElement;
      const copy = pre.querySelector(':scope > .copy');
      const tools = el('span', { class: 'pre-tools' }, open);
      if (copy) tools.append(copy);
      pre.append(tools);
    }
  } };
}

/** Кнопки «Открыть» ленты — прочь (сработал защищённый источник). */
export function dropPreviews(root) {
  for (const open of root.querySelectorAll('.preview-open, .msg-web-preview')) open.remove();
  for (const frame of root.querySelectorAll('.code-web-preview')) frame.remove();
  for (const dialog of root.querySelectorAll('#chat-preview-dialog[open]')) dialog.close();
}

async function show(host, chatId, kind, text, open, allowed, failed) {
  const current = () => open.isConnected && allowed();
  if (!current()) return;
  open.disabled = true;
  let token;
  try {
    ({ token } = await api('POST', `/api/chats/${encodeURIComponent(chatId)}/preview`, { kind, text }));
  } catch (err) {
    if (current()) failed(err);
    return;
  } finally {
    open.disabled = false;
  }
  if (!current()) return;
  openWebPreview(host, `/api/chats/preview/${encodeURIComponent(token)}`,
    kind === 'svg' ? tr("Окно SVG") : tr("Окно HTML"));
}

function openWebPreview(host, url, title) {
  const frame = el('iframe', { class: 'chat-preview-frame', title, src: url,
    sandbox: 'allow-scripts', referrerpolicy: 'no-referrer' });
  const dialog = openDialog(host, { id: 'chat-preview-dialog', title,
    cancelText: tr("Закрыть"),
    body: [el('p', { class: 'muted small chat-preview-note' }, tr("Окно изолировано: без сети и без доступа к Студии")), frame] });
  dialog.classList.add('chat-preview-dialog');
  dialog.addEventListener('close', () => frame.removeAttribute('src'), { once: true });
}

export function filePreviewLink(host, file, { allowed, failed }) {
  const active = file.kind === 'html' || file.kind === 'svg';
  const link = el('a', { href: file.url, class: `msg-file-link${active ? ' msg-web-preview' : ''}`,
    title: tr("Открыть {0}", file.name) }, file.name);
  const current = () => link.isConnected && allowed(active);
  link.addEventListener('click', async (event) => {
    event.preventDefault();
    try { await showFilePreview(host, file, current); }
    catch (err) { if (current()) failed(err); }
  });
  return link;
}

export async function showFilePreview(host, { url, kind, name, downloadUrl }, current, signal) {
  if (!current()) return;
  if (kind === 'html' || kind === 'svg') {
    openWebPreview(host, url, name);
    return;
  }
  const type = kind.split('/')[0];
  const player = type === 'audio' || type === 'video';
  let content;
  if (type === 'text') {
    const shown = await api('GET', url, undefined, { signal });
    content = el('pre', {}, shown.text);
  } else if (player) {
    content = el(type, { src: url, controls: true, playsinline: true, preload: 'metadata', 'aria-label': name });
  } else {
    content = el('img', { src: url, alt: name });
  }
  if (!current()) return;
  const body = el('div', { class: 'mcp-result myfiles-preview' }, content);
  if (type === 'pdf') body.prepend(el('p', { class: 'muted small' }, tr("Первая страница PDF")));
  content.addEventListener('error', () => body.replaceChildren(el('p', { class: 'error', role: 'status' }, tr("Не удалось открыть файл"))));
  const actions = downloadUrl ? [el('a', { class: 'btn', href: downloadUrl, download: name }, tr("Скачать"))] : [];
  const dialog = openDialog(host, { id: 'myfiles-preview', title: name, body: [body], actions, cancelText: tr("Закрыть") });
  const close = () => dialog.close();
  signal?.addEventListener('abort', close, { once: true });
  dialog.addEventListener('close', () => {
    if (player) {
      content.removeAttribute('src');
      content.load();
    }
    signal?.removeEventListener('abort', close);
  }, { once: true });
}
