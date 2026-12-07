import { fileFormat } from './file-types.js';
import { tr } from './i18n.js';
import { el } from './ui.js';

const HIGHLIGHT_LIMIT = 100_000;
const grammars = new Map([
  ['powershell', () => import('../vendor/hl-powershell.min.js')],
  ['dos', () => import('../vendor/hl-dos.min.js')],
  ['dockerfile', () => import('../vendor/hl-dockerfile.min.js')],
]);

export function codeEditor(editor, name, original) {
  const { language } = fileFormat(name);
  const numbers = el('div', { class: 'code-editor-numbers', 'aria-hidden': 'true' });
  const highlight = el('pre', { class: 'code-editor-highlight', 'aria-hidden': 'true' });
  const surface = el('div', { class: 'code-editor-surface' }, highlight, editor);
  const stage = el('div', { class: 'code-editor-stage' }, numbers, surface);
  const position = el('span', { class: 'code-editor-position' });
  const length = el('span');
  const endings = el('span');
  const encoding = el('span');
  const status = el('div', { class: 'code-editor-info', 'aria-label': tr("Сведения о тексте") }, position, length, endings, encoding);
  const block = el('div', { class: 'code-editor-block' }, stage, status);
  const offsets = [];
  let visibleNumbers = '';
  let frame = 0;
  let highlightedText = null;
  let cell = null;

  function paintPosition() {
    const caret = editor.selectionDirection === 'backward' ? editor.selectionStart : editor.selectionEnd;
    let first = 0, last = offsets.length;
    while (last - first > 1) {
      const middle = Math.floor((first + last) / 2);
      if (offsets[middle] <= caret) first = middle;
      else last = middle;
    }
    position.textContent = tr("Строка {0}, столбец {1}", first + 1, caret - offsets[first] + 1);
  }

  function paintScroll() {
    if (block.hidden || !editor.clientHeight) return;
    const height = parseFloat(getComputedStyle(editor).lineHeight);
    const first = Math.max(0, Math.floor(editor.scrollTop / height));
    const last = Math.min(offsets.length, first + Math.ceil(editor.clientHeight / height) + 1);
    const range = `${first}/${last}`;
    if (visibleNumbers !== range) {
      const rows = Array.from({ length: Math.max(0, last - first) }, (_, index) => first + index + 1);
      numbers.textContent = rows.join('\n');
      visibleNumbers = range;
    }
    numbers.style.transform = `translateY(${first * height - editor.scrollTop}px)`;
    if (cell) cell.style.transform = `translate(${-editor.scrollLeft}px, ${-editor.scrollTop}px)`;
  }

  function paintSyntax() {
    frame = 0;
    const text = editor.value;
    if (text === highlightedText) return;
    if (!language || text.length > HIGHLIGHT_LIMIT || !window.hljs?.getLanguage(language)) {
      if (cell) {
        highlightedText = null;
        cell = null;
        highlight.replaceChildren();
        surface.classList.remove('has-syntax');
      }
      return;
    }
    cell = el('code', { class: `language-${language}` }, text);
    window.hljs.highlightElement(cell);
    highlight.replaceChildren(cell);
    surface.classList.add('has-syntax');
    highlightedText = text;
    paintScroll();
  }

  function scheduleSyntax() {
    if (!frame) frame = requestAnimationFrame(paintSyntax);
  }

  function sync() {
    const text = editor.value;
    offsets.length = 0;
    offsets.push(0);
    for (let index = text.indexOf('\n'); index !== -1; index = text.indexOf('\n', index + 1)) offsets.push(index + 1);
    stage.style.setProperty('--line-digits', String(Math.max(2, String(offsets.length).length)));
    length.textContent = tr("Строк: {0} · Символов: {1}", offsets.length, text.length);
    paintPosition();
    paintScroll();
    scheduleSyntax();
  }

  function setEndings(text) {
    encoding.textContent = text.startsWith('\uFEFF') ? 'UTF-8 BOM' : 'UTF-8';
    const variants = new Set(text.match(/\r\n|\r|\n/g));
    const labels = new Map([['\r\n', 'CRLF'], ['\n', 'LF'], ['\r', 'CR']]);
    endings.textContent = variants.size > 1 ? tr("Смешанные окончания строк") : labels.get(variants.values().next().value) || '';
    endings.hidden = !endings.textContent;
  }

  editor.addEventListener('input', sync);
  editor.addEventListener('scroll', paintScroll);
  for (const event of ['select', 'selectionchange', 'click', 'keyup']) editor.addEventListener(event, paintPosition);
  const resize = new ResizeObserver(paintScroll);
  resize.observe(editor);
  // Дополнительные грамматики необязательны: при сбое загрузки остаётся обычный текст.
  grammars.get(language)?.().then(() => { if (block.isConnected) scheduleSyntax(); }, () => {});
  sync();
  setEndings(original);
  return {
    block, sync, setEndings,
    hide(hidden) {
      block.hidden = editor.hidden = hidden;
      if (!hidden) paintScroll();
    },
    dispose() {
      resize.disconnect();
      cancelAnimationFrame(frame);
    },
  };
}
