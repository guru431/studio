/* Один набор значков студии: SVG 24×24 с обводкой currentColor (класс .ico в app.css). Значки разделов — по id
 * раздела (их берёт реестр sections-meta.js), остальные — по смыслу. Разметка значков — только константы этого
 * модуля: в innerHTML не попадает ничего снаружи. Текстовые символы («•••», «⋯», «↻», «ⓘ», «×») кнопками не
 * служат — у кнопки значок отсюда и слова в aria-label. */
import { el } from './ui.js';

export const ICONS = {
  android: '<path d="M3 16a9 9 0 0 1 18 0H3Zm3-12 2.5 4M18 4l-2.5 4M8 12h.2m7.6 0h.2M6 20h12"/>',
  linux: '<path d="M8 10V7a4 4 0 0 1 8 0v3l3 6-2 2c-2 2-8 2-10 0l-2-2z"/><path d="m10 9 2 1 2-1-2 3zM7 17l-3 3 5 1 2-2m6-2 3 3-5 1-2-2"/><path d="M10.5 7h.1m2.8 0h.1"/>',
  windows: '<path fill="currentColor" stroke="none" d="M3 5.5l8-1.1V11H3zm9-1.3L21 3v8h-9zM3 12h8v6.6l-8-1.1zm9 0h9v9l-9-1.2z"/>',
  apple: '<path fill="currentColor" stroke="none" d="M16.6 2c.1 1.3-.4 2.5-1.2 3.4-.8.9-2 1.5-3.2 1.4-.2-1.2.4-2.5 1.2-3.3.9-.9 2.1-1.5 3.2-1.5ZM20.8 16.7c-.5 1.2-.8 1.8-1.5 2.9-1 1.5-2.4 3.3-4.1 3.3-1.5 0-1.9-1-3.9-1s-2.4 1-3.9 1c-1.6.1-3-1.6-4-3.1C.5 15.5.3 10 2.1 7.6 3.4 5.9 5.4 5 7.3 5c1.6 0 2.6 1 3.9 1 1.2 0 2-1 3.9-1 1.5 0 3.1.8 4.3 2.1-3.8 2.1-3.2 7.6 1.4 9.6Z" transform="translate(2 0) scale(.9)"/>',
  // разделы
  chat: '<path d="M4 5h16v11H9l-5 4z"/>',
  generation: '<path d="m10 3 2 6 6 2-6 2-2 6-2-6-6-2 6-2zM19 2v6m-3-3h6m-3 10v6m-3-3h6"/>',
  recognition: '<path d="M3 8V5a2 2 0 0 1 2-2h3m8 0h3a2 2 0 0 1 2 2v3m0 8v3a2 2 0 0 1-2 2h-3m-8 0H5a2 2 0 0 1-2-2v-3M6 12h12"/>',
  code: '<path d="M4 6l5 5-5 5M11 18h9"/>',
  photo: '<rect x="3" y="4" width="18" height="16" rx="3"/><circle cx="9" cy="10" r="2"/><path d="M21 16l-5-5-9 9"/>',
  video: '<rect x="3" y="5" width="18" height="14" rx="3"/><path d="M10 9.5v5l4.5-2.5z"/>',
  media: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M7 4v16m10-16v16M3 9h4m10 0h4M3 15h4m10 0h4"/>',
  transcribe: '<path d="M4 10v4M8 7v10M12 4v16M16 8v8M20 11v2"/>',
  speech: '<path d="M4 9v6h4l5 4V5L8 9z"/><path d="M16 9a4 4 0 0 1 0 6M18.5 6.5a8 8 0 0 1 0 11"/>',
  ocr: '<path d="M4 8V5a1 1 0 0 1 1-1h3M16 4h3a1 1 0 0 1 1 1v3M20 16v3a1 1 0 0 1-1 1h-3M8 20H5a1 1 0 0 1-1-1v-3"/>'
    + '<path d="M8 9h8M8 12h8M8 15h5"/>',
  translate: '<path d="M4 7h7M7.5 5v2M5 15c2-2 4-5 4.5-8M6 11c1 2 3 3 5 4"/><path d="M13 20l3.5-8 3.5 8M14.2 17.5h4.6"/>',
  owui: '<rect x="3" y="4" width="18" height="16" rx="3"/><path d="M3 9h18M7 6.5h.1M10 6.5h.1"/><path d="M8 14h8M8 17h5"/>',
  cleaner: '<path d="M12 22s7-3.5 7-10V6l-7-3-7 3v6c0 6.5 7 10 7 10Z"/><path d="m9 12 2 2 4-4"/>',
  search: '<circle cx="11" cy="11" r="6.5"/><path d="M16 16l4.5 4.5"/>',
  jobs: '<path d="M4 7h16M4 12h10M4 17h7"/><path d="M15.5 16.5l2 2 3.5-4"/>',
  // оболочка и общие кнопки
  more: '<circle cx="5" cy="12" r="1.3"/><circle cx="12" cy="12" r="1.3"/><circle cx="19" cy="12" r="1.3"/>',
  refresh: '<path d="M20 11a8 8 0 1 0-2.3 5.7"/><path d="M20 4v7h-7"/>',
  x: '<path d="M6 6l12 12M18 6L6 18"/>',
  info: '<circle cx="12" cy="12" r="9"/><path d="M12 11v6M12 7.5v.5"/>',
  power: '<path d="M12 3v9"/><path d="M6.3 7a8 8 0 1 0 11.4 0"/>',
  prev: '<path d="M15 6l-6 6 6 6"/>',
  next: '<path d="M9 6l6 6-6 6"/>',
  down: '<path d="M6 9l6 6 6-6"/>',
  star: '<path d="M12 3.5l2.6 5.3 5.9.9-4.3 4.1 1 5.8-5.2-2.7-5.2 2.7 1-5.8-4.3-4.1 5.9-.9z"/>',
  backspace: '<path d="M9 5h11v14H9l-6-7z"/><path d="M12 9l5 6M17 9l-5 6"/>',
  wait: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
  list: '<path d="M4 6h16M4 12h16M4 18h16"/>',
  sort: '<path d="M8 19V5L4 9m4-4 4 4m4-4v14l4-4m-4 4-4-4"/>',
  project: '<rect x="5" y="9" width="14" height="11" rx="2"/><path d="M7 5h10m-7 8h4"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  check: '<path d="M6 12.5l4 4 8-9"/>',
  copy: '<rect x="8" y="8" width="12" height="12" rx="2"/><path d="M16 4H6a2 2 0 0 0-2 2v10"/>',
  portrait: '<rect x="6" y="3" width="12" height="18" rx="2"/>',
  square: '<rect x="4" y="4" width="16" height="16" rx="2"/>',
  landscape: '<rect x="3" y="6" width="18" height="12" rx="2"/>',
  pick: '<rect x="4" y="4" width="16" height="16" rx="4"/><path d="M8.5 12.5l2.5 2.5 4.5-5"/>',
  sun: '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M2 12h2M20 12h2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4'
    + 'M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/>',
  moon: '<path d="M20 14.5A8 8 0 0 1 9.5 4a8 8 0 1 0 10.5 10.5z"/>',
  // поле ввода и записи
  sliders: '<path d="M4 6h6m4 0h6M4 12h10m4 0h2M4 18h2m4 0h10"/><circle cx="12" cy="6" r="2"/><circle cx="16" cy="12" r="2"/><circle cx="8" cy="18" r="2"/>',
  person: '<circle cx="12" cy="8" r="4"/><path d="M4 21v-2a6 6 0 0 1 6-6h4a6 6 0 0 1 6 6v2"/>',
  plug: '<path d="M9 3v5m6-5v5M6 8h12v3a6 6 0 0 1-12 0zM12 17v4"/>',
  clip: '<path d="M20 11.5l-8.2 8.2a5 5 0 01-7.1-7.1l8.6-8.6a3.4 3.4 0 014.8 4.8l-8.4 8.4a1.8 1.8 0 01-2.6-2.6l7.6-7.6"/>',
  send: '<path d="M12 19V5M5.5 11.5L12 5l6.5 6.5"/>',
  stop: '<rect x="7" y="7" width="10" height="10" rx="2"/>',
  play: '<path d="M8 5.5v13l10.5-6.5z"/>',
  pause: '<path d="M9 6v12M15 6v12"/>',
  save: '<path d="M12 4v11m-5-5 5 5 5-5M5 20h14"/>',
  share: '<path d="M8 9H6a2 2 0 0 0-2 2v8a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-8a2 2 0 0 0-2-2h-2M12 15V3m-4 4 4-4 4 4"/>',
  globe: '<circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3a14 14 0 010 18M12 3a14 14 0 000 18"/>',
  bulb: '<path d="M9 18h6M10 21h4"/>'
    + '<path d="M12 3a6 6 0 00-3.5 10.9c.6.4 1 1.1 1 1.8V16h5v-.3c0-.7.4-1.4 1-1.8A6 6 0 0012 3z"/>',
  mic: '<rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5 11a7 7 0 0 0 14 0M12 18v3"/>',
  talk: '<path d="M3 5h11v8H7l-4 3z"/><path d="M17.5 8.5a3 3 0 0 1 0 4M20 6a6.5 6.5 0 0 1 0 9"/>',
  doc: '<path d="M14 3H7a2 2 0 00-2 2v14a2 2 0 002 2h10a2 2 0 002-2V8z"/><path d="M14 3v5h5"/>',
  text: '<path d="M5 6h14M5 12h14M5 18h9"/>',
  camera: '<path d="M4 8h3l2-3h6l2 3h3v11H4z"/><circle cx="12" cy="13" r="3.5"/>',
  swap: '<path d="M5 8h14l-3-3M19 16H5l3 3"/>',
  folder: '<path d="M3 6.5h6l2 2h10V19H3z"/>',
  stats: '<path d="M3 20h18M6 20v-7M11 20V5M16 20v-10M21 20v-4"/>',
  file: '<path d="M6 3h8l4 4v14H6zM14 3v4h4"/>',
  'file-python': '<path d="M12 4H8v5h7v4h4V7a3 3 0 0 0-3-3h-4Zm0 16h4v-5H9v-4H5v6a3 3 0 0 0 3 3h4Z"/><path d="M11 6h.1m2 12h.1"/>',
  'file-script': '<rect x="3" y="3" width="18" height="18" rx="3"/><path d="M11 9v6a2 2 0 0 1-4 0m11-5h-3l-1 2 4 2-1 2h-3"/>',
  'file-typescript': '<rect x="3" y="3" width="18" height="18" rx="3"/><path d="M6 9h6m-3 0v7m9-7h-3l-1 2 4 2-1 3h-3"/>',
  'file-terminal': '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="m6 9 4 3-4 3m6 0h5"/>',
  'file-markdown': '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="M6 15V9l3 3 3-3v6m4-6v6m-2-2 2 2 2-2"/>',
  'file-braces': '<path d="M8 4H7a2 2 0 0 0-2 2v3l-2 3 2 3v3a2 2 0 0 0 2 2h1m8-16h1a2 2 0 0 1 2 2v3l2 3-2 3v3a2 2 0 0 1-2 2h-1"/>',
  'file-code': '<path d="m8 7-5 5 5 5m8-10 5 5-5 5m-2-13-4 16"/>',
  'file-style': '<path d="M4 4h16l-2 15-6 2-6-2zM8 9h8l-1 7-3 1-3-1"/>',
  'file-database': '<ellipse cx="12" cy="5.5" rx="8" ry="3"/><path d="M4 5.5v13c0 4 16 4 16 0v-13M4 12c0 4 16 4 16 0"/>',
  'file-pdf': '<path d="M5 21V3h9l5 5v13H5Zm9-18v5h5m-11 9 4-6 4 6H8Z"/>',
  'file-table': '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M3 9h18M3 14h18M10 9v11"/>',
  'file-archive': '<rect x="4" y="4" width="16" height="16" rx="2"/><path d="M11 4v2h2v3h-2v3h2v3h-2v2"/>',
  'file-binary': '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M7 9h4v6H7zM15 9h2v6"/>',
  'close-tabs': '<path d="M16 19H5a2 2 0 0 1-2-2V8m4 8V5a2 2 0 0 1 2-2h10a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H7Zm4-9 6 5m0-5-6 5"/>',
  branch: '<circle cx="6" cy="5" r="2"/><circle cx="6" cy="19" r="2"/><circle cx="18" cy="5" r="2"/>'
    + '<path d="M6 7v10M18 7v3a4 4 0 0 1-4 4h-4a4 4 0 0 0-4 4"/>',
  // «Агенты»: чат, панель компьютеров
  upward: '<path d="M12 19V5m-6 6 6-6 6 6"/>',
  downward: '<path d="M12 5v14m-6-6 6 6 6-6"/>',
  expand: '<path d="m8 9 4-4 4 4m-8 6 4 4 4-4"/>',
  'eye-off': '<path d="M3 3l18 18M10.6 10.6a2 2 0 0 0 2.8 2.8M9 5.5a11 11 0 0 1 3-.5c6 0 10 7 10 7a18 18 0 0 1-3 3.6M6.2 6.2A19 19 0 0 0 2 12s4 7 10 7a10 10 0 0 0 5.8-1.8"/>',
  // поле ввода: «Свернуть поле» (field.js fold)
  collapse: '<path d="m8 5 4 4 4-4m-8 14 4-4 4 4"/>',
  // «Цитировать» (quote.js): чип цитаты и кнопка у выделения
  quote: '<path d="M5 17c2 0 4-1.5 4-5V7H4v5h4m8 5c2 0 4-1.5 4-5V7h-5v5h4"/>',
  fork: '<circle cx="6" cy="5" r="2"/><circle cx="6" cy="19" r="2"/><circle cx="18" cy="5" r="2"/>'
    + '<path d="M6 7v10m12-10c0 6-12 3-12 10"/>',
  subagents: '<rect x="9" y="3" width="6" height="5" rx="1"/><rect x="2" y="16" width="6" height="5" rx="1"/>'
    + '<rect x="16" y="16" width="6" height="5" rx="1"/><path d="M12 8v4M5 16v-4h14v4"/>',
  changes: '<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8Z"/><path d="M14 2v6h6M8 13h8m-8 4h5"/>',
  sync: '<path d="M20 7v5h-5M4 17v-5h5M6.1 6.1A8 8 0 0 1 20 12M4 12a8 8 0 0 0 13.9 5.9"/>',
  remote: '<path d="M9 4h10a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-2m9 4v3m-4 0h8M2 9h11m-4-4 4 4-4 4"/>',
  phoneRemote: '<path d="M8 6V4a2 2 0 0 1 2-2h8a2 2 0 0 1 2 2v16a2 2 0 0 1-2 2h-8a2 2 0 0 1-2-2v-2m5 1h2M2 12h12m-4-4 4 4-4 4"/>',
  pencil: '<path d="M4 20h4L19 9l-4-4L4 16zM13.5 6.5l4 4"/>',
  trash: '<path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13M10 11v6m4-6v6"/>',
  // вид ленты (views.js)
  preview: '<rect x="3" y="3" width="18" height="18" rx="3"/><path d="M3 16l5-5 4 4 3-3 6 6"/>',
  maximize: '<path d="M9 4H4v5m11-5h5v5M4 15v5h5m11-5v5h-5"/>',
  tiles: '<rect x="4" y="4" width="7" height="7" rx="1.5"/><rect x="13" y="4" width="7" height="7" rx="1.5"/>'
    + '<rect x="4" y="13" width="7" height="7" rx="1.5"/><rect x="13" y="13" width="7" height="7" rx="1.5"/>',
  table: '<path d="M10 6h10M10 12h10M10 18h10"/><rect x="3.5" y="4.5" width="3" height="3" rx=".8"/>'
    + '<rect x="3.5" y="10.5" width="3" height="3" rx=".8"/><rect x="3.5" y="16.5" width="3" height="3" rx=".8"/>',
};

/** Разметка значка строкой (для innerHTML кнопки рядом с текстом); неизвестное имя — пустой значок. */
export function svg(name, cls = 'ico') {
  return `<svg class="${cls}" viewBox="0 0 24 24" aria-hidden="true">${ICONS[name] || ''}</svg>`;   // константы выше
}

/** Узел значка <svg>. */
export function icon(name, cls = 'ico') {
  const box = document.createElement('template');
  box.innerHTML = svg(name, cls);
  return box.content.firstChild;
}

/** Кнопка-значок: слова — в aria-label и подсказке. */
export function iconButton(name, label, attrs = {}) {
  return el('button', { type: 'button', class: 'icon-btn', 'aria-label': label, title: label, ...attrs }, icon(name));
}
