import { tr } from './i18n.js';
/* Текст модели → безопасный DOM: marked (разметка) → DOMPurify (очистка) → highlight.js (код).
 *
 * Библиотеки — обычные скрипты из /static/vendor (глобальные marked, DOMPurify, hljs), их
 * загружаются при первом импорте этого модуля. У каждого блока кода — кнопка «Копировать»; ссылки
 * открываются в новой вкладке без доступа к этой (rel=noopener noreferrer).
 *
 * HTML в ответе модели — текст, а не разметка: иначе ответ (или подсказка в приложенном PDF)
 * вставил бы в страницу <style>, форму входа на чужую учётку или кнопку на весь экран. marked
 * экранирует такие куски сам (кроме голого <br> — перенос строки в ячейке таблицы); DOMPurify пропускает только теги разметки, без style, id и форм;
 * class остаётся только language-* у кода. Флажки списков задач — знаками ☑/☐, без <input>.
 * Внешние <img> (markdown-картинка с чужим адресом) блокирует CSP страниц (`img-src`, main.CSP), поэтому
 * DOMPurify их не вычищает.
 *
 * renderMarkdown(text, { html: true }) — текст распознавания («Сканы», ocr.js): HunyuanOCR пишет
 * таблицы HTML-тегами, и они должны стать таблицей. HTML отдаётся DOMPurify как есть — остаются те же
 * теги и атрибуты (плюс colspan и rowspan ячеек), скрипты, стили и формы — нет.
 *
 * Формулы LaTeX того же текста (указание распознавания велит писать их `$…$`) — расширение marked `MATH` только
 * при html: `$$…$$`, `\[…\]` — блоком, `\(…\)`, `$…$` — в строке (у `$` — без пробела внутри у знаков и без цифры
 * сразу после закрывающего: «$5 и $10» — деньги, не формула). До разбора разметки: `_` и `\` формулы marked не
 * трогает. Формула идёт через DOMPurify текстом в `<code class="language-math[-display]">`, затем `typesetMath`
 * рисует её KaTeX (vendor/katex, грузится при первой формуле) построением DOM, без innerHTML; ошибка разбора или
 * библиотека не загрузилась — формула остаётся текстом с разделителями. */

import { codexFileCitationExtension, localFileHref, visualizationFilePath } from './code-file-links.js';
import { visualizationExtension, visualizationReference } from './visualization-markup.js';

await Promise.all([['marked', 'marked.min.js'], ['DOMPurify', 'purify.min.js'], ['hljs', 'highlight.min.js']]
  .map(([name, file]) => {
    if (window[name]) return;
    return new Promise((resolve, reject) => {
      const script = document.createElement('script');
      script.src = new URL('../vendor/' + file, import.meta.url).href;
      script.crossOrigin = 'anonymous';
      const timer = setTimeout(() => { script.remove(); reject(new Error('Markdown library timeout')); }, 30000);
      script.onload = () => {
        clearTimeout(timer);
        if (window[name]) resolve();
        else reject(new Error('Markdown library unavailable'));
      };
      script.onerror = () => { clearTimeout(timer); reject(new Error('Markdown library unavailable')); };
      document.head.append(script);
    });
  }));

const COPIED_MS = 1500;
// sup, sub, caption, b, i, u — из HTML распознавания (m², H₂O, подпись таблицы); marked их сам не пишет
const TAGS = ['a', 'p', 'br', 'hr', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'strong', 'em', 'del', 'code', 'pre',
  'blockquote', 'ul', 'ol', 'li', 'table', 'caption', 'thead', 'tbody', 'tr', 'th', 'td', 'img', 'sup', 'sub', 'b', 'i', 'u'];
const ATTRS = ['href', 'title', 'alt', 'src', 'class', 'start', 'align'];
const LANG = /^language-[\w+#-]+$/;
const BR = /^<br\s*\/?>$/i;     // единственный тег из ответа модели, что остаётся тегом

function escapeHtml(text) {
  return text.replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);
}

const MATH_RULES = [[/^\$\$([\s\S]+?)\$\$/, true], [/^\\\[([\s\S]+?)\\\]/, true], [/^\\\(([\s\S]+?)\\\)/, false],
  [/^\$((?:\\[\s\S]|[^\\$\n])+?)\$(?!\d)/, false]];
const MATH = {
  name: 'math',
  level: 'inline',
  start(src) {
    const at = src.search(/\$|\\[([]/);
    return at < 0 ? undefined : at;
  },
  tokenizer(src) {
    for (const [rule, display] of MATH_RULES) {
      const m = rule.exec(src);
      if (!m) continue;
      const tex = m[1];
      if (!display && src[0] === '$' && (/^\s/.test(tex) || /\s$/.test(tex))) return undefined;
      if (!tex.trim()) return undefined;
      return { type: 'math', raw: m[0], tex, display };
    }
    return undefined;
  },
  renderer({ tex, display }) {
    return `<code class="language-math${display ? '-display' : ''}">${escapeHtml(tex)}</code>`;
  },
};

let katexLoad = null;

function loadKatex() {
  if (window.katex) return Promise.resolve();
  katexLoad ||= new Promise((resolve, reject) => {
    if (!document.getElementById('katex-style')) {
      const css = document.createElement('link');
      css.id = 'katex-style';
      css.rel = 'stylesheet';
      css.href = new URL('../vendor/katex/katex.min.css', import.meta.url).href;
      document.head.append(css);
    }
    const script = document.createElement('script');
    script.src = new URL('../vendor/katex/katex.min.js', import.meta.url).href;
    script.crossOrigin = 'anonymous';
    const failed = () => { clearTimeout(timer); script.remove(); katexLoad = null; reject(new Error('KaTeX unavailable')); };
    const timer = setTimeout(failed, 10000);
    script.onload = () => { clearTimeout(timer); if (window.katex) resolve(); else failed(); };
    script.onerror = failed;
    document.head.append(script);
  });
  return katexLoad;
}

/** Формулы `code.language-math[-display]` внутри root — KaTeX (`output`: 'htmlAndMathml' на странице, 'mathml'
 *  для буфера обмена). Ошибка разбора или нет библиотеки — текст формулы с разделителями. */
export async function typesetMath(root, { output = 'htmlAndMathml' } = {}) {
  const selector = 'code.language-math, code.language-math-display';
  const nodes = root.matches?.(selector) ? [root] : [...root.querySelectorAll(selector)];
  if (!nodes.length) return;
  let ready = true;
  try {
    await loadKatex();
  } catch {
    ready = false;
  }
  for (const node of nodes) {
    const display = node.classList.contains('language-math-display');
    const tex = node.textContent;
    const plain = display ? `$$${tex}$$` : `$${tex}$`;
    if (!ready) { node.replaceWith(plain); continue; }
    const out = document.createElement('span');
    try {
      window.katex.render(tex, out, { displayMode: display, output, throwOnError: true, trust: false,
        strict: 'ignore', maxExpand: 1000, maxSize: 50 });
      node.replaceWith(out);
    } catch {
      node.replaceWith(plain);
    }
  }
}

const parsers = {};

function markdownParser(mode) {
  if (parsers[mode]) return parsers[mode];
  const document = mode === 'document';
  parsers[mode] = new window.marked.Marked({
    gfm: true,
    async: false,
    renderer: {
      html({ text, block }) {
        if (mode) return text;                         // дальше — DOMPurify
        if (!block && BR.test(text)) return '<br>';   // модели так переносят строку в ячейке таблицы
        return block ? `<p>${escapeHtml(text)}</p>` : escapeHtml(text);
      },
      checkbox({ checked }) {
        return checked ? '☑ ' : '☐ ';
      },
      tablecell(token) {
        const tag = token.header ? 'th' : 'td';
        const align = ['left', 'center', 'right'].includes(token.align) ? ` align="${token.align}"` : '';
        return `<${tag}${align}>${this.parser.parseInline(token.tokens)}</${tag}>\n`;
      },
      link(token) {
        if (document) return false;
        const href = localFileHref(token.href);
        // Prefix a drive letter before sanitizing: DOMPurify correctly rejects a raw C: URI.
        if (!href) return false;
        return `<a href="${escapeHtml(href)}">${this.parser.parseInline(token.tokens)}</a>`;
      },
      image(token) {
        if (document) return false;
        const href = localFileHref(token.href);
        if (!href) return false;
        return `<a href="${escapeHtml(href)}">${escapeHtml(token.text || tr("Открыть изображение"))}</a>`;
      },
    },
  });
  if (!document) {
    const extensions = [visualizationExtension, codexFileCitationExtension];
    if (mode) extensions.push(MATH);
    parsers[mode].use({ extensions });
  }
  return parsers[mode];
}

async function copy(pre, button) {
  const code = pre.querySelector('code') || pre;
  try {
    await navigator.clipboard.writeText(code.textContent);
    button.textContent = tr("Скопировано");
  } catch {
    button.textContent = tr("Не вышло");
  }
  setTimeout(() => { button.textContent = tr("Копировать"); }, COPIED_MS);
}

function fragmentOf(out, { html = false, highlight = true, fileLinks = null, documentLinks = null, math = html } = {}) {
  if (documentLinks) {
    const template = document.createElement('template');
    template.innerHTML = out;
    for (const img of template.content.querySelectorAll('img')) {
      img.setAttribute('data-document-src', img.getAttribute('src') || '');
      img.removeAttribute('src');
      img.removeAttribute('srcset');
    }
    out = template.content;
  }
  const fragment = window.DOMPurify.sanitize(out, { RETURN_DOM_FRAGMENT: true,
    ALLOWED_TAGS: documentLinks ? [...TAGS, 'div', 'details', 'summary', 'kbd', 'samp'] : TAGS,
    ALLOWED_ATTR: documentLinks ? [...ATTRS, 'colspan', 'rowspan', 'width', 'height', 'open', 'data-document-src']
      : html ? [...ATTRS, 'colspan', 'rowspan'] : ATTRS,
    ALLOW_DATA_ATTR: false, ALLOW_ARIA_ATTR: false });
  for (const node of fragment.querySelectorAll('[class]')) {
    if (node.tagName !== 'CODE' || !LANG.test(node.className)) node.removeAttribute('class');
  }
  for (const code of fragment.querySelectorAll('pre code')) {
    const lang = /^language-([\w+#-]+)$/.exec(code.className);
    if (highlight && code.textContent.length <= (lang ? 10000 : 2000)
        && (!lang || window.hljs.getLanguage(lang[1]))) window.hljs.highlightElement(code);
    else code.classList.add('hljs');                  // язык не из сборки — без подсветки
  }
  for (const pre of fragment.querySelectorAll('pre')) {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'copy';
    button.textContent = tr("Копировать");
    button.addEventListener('click', () => copy(pre, button));
    pre.append(button);
  }
  if (documentLinks) {
    documentLinks(fragment);
    return fragment;
  }
  for (const link of fragment.querySelectorAll('a[href]')) {
    const href = link.getAttribute('href');
    if (href === '#studio-visualization') {
      let reference;
      try { reference = visualizationReference(JSON.parse(link.getAttribute('title'))); } catch { /* literal link */ }
      if (reference) {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'btn code-visualization-open';
        button.textContent = tr("Открыть визуализацию");
        button.title = reference.title || tr("Визуализация");
        button.disabled = !fileLinks?.visualization;
        button.addEventListener('click', () => fileLinks.visualization(reference));
        link.replaceWith(button);
        continue;
      }
    }
    const path = fileLinks?.resolve?.(href);
    const visual = path?.toLowerCase().endsWith('.html') ? path : visualizationFilePath(href);
    if (visual && fileLinks?.visualization) {
      link.setAttribute('href', '#');
      link.classList.add('code-visualization-link');
      link.addEventListener('click', event => {
        event.preventDefault();
        fileLinks.visualization({ path: visual, title: link.textContent || tr("Визуализация") });
      });
      continue;
    }
    if (path) {
      link.setAttribute('href', '#');
      link.classList.add('code-message-file');
      link.addEventListener('click', (event) => { event.preventDefault(); fileLinks.open(path); });
      continue;
    }
    if (localFileHref(href)) {
      link.removeAttribute('href');
      link.title = tr("Файл вне текущего проекта или недоступен в этом разделе");
      continue;
    }
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
  }
  fileLinks?.decorate?.(fragment);
  // узлы фрагмента переезжают в страницу, KaTeX дорисует их там, когда загрузится
  if (math) for (const node of fragment.children) typesetMath(node);
  return fragment;
}

export function renderMarkdown(text, options = {}) {
  return fragmentOf(markdownParser(!!options.html).parse(String(text ?? '')), options);
}

/** HTML текста распознавания для буфера обмена: разметка как на странице, формулы — MathML, без кнопок. */
export async function markdownHtml(text) {
  const box = document.createElement('div');
  box.append(renderMarkdown(text, { html: true, math: false, highlight: false }));
  for (const button of box.querySelectorAll('button')) button.remove();
  await typesetMath(box, { output: 'mathml' });
  return box.innerHTML;
}

const renderQueue = [];
const renderVersions = new WeakMap();
let renderFrame = null;
let parserWorker = null;
let parseId = 0;
const parses = [];
let parsing = null;
let parseTimer = null;

function finishParse(tokens, restart = false) {
  clearTimeout(parseTimer);
  if (restart) { parserWorker?.terminate(); parserWorker = null; }
  const task = parsing;
  parsing = null;
  task?.done(tokens);
  if (parses.length) queueMicrotask(nextParse);
}

function nextParse() {
  if (parsing || !parses.length) return;
  parsing = parses.shift();
  try {
    if (!parserWorker) {
      parserWorker = new Worker(new URL('./markdown-worker.js', import.meta.url), { type: 'module' });
      parserWorker.onmessage = ({ data }) => {
        if (parsing?.id === data.id) finishParse(data.tokens);
      };
      parserWorker.onerror = (event) => {
        event.preventDefault();
        if (event.currentTarget === parserWorker) finishParse(null, true);
      };
    }
    const { id, text, document } = parsing;
    parseTimer = setTimeout(() => finishParse(null, true), 10000);
    parserWorker.postMessage({ id, text, document });
  } catch { finishParse(null, true); }
}

document.addEventListener('studio-code-clear', () => {
  for (const task of parses.splice(0)) task.done(null);
  finishParse(null, true);
});

function tokenize(text, document) {
  return new Promise(done => {
    parses.push({ id: ++parseId, text, document, done });
    nextParse();
  });
}

function drain() {
  renderFrame = null;
  const deadline = performance.now() + 6;
  while (renderQueue.length && performance.now() < deadline) {
    const job = renderQueue.shift();
    if (!job.valid() || renderVersions.get(job.host) !== job) { job.done(false); continue; }
    try {
      if (job.nodes) {
        const fragment = document.createDocumentFragment();
        const end = Math.min(job.index + 2, job.nodes.length);
        while (job.index < end) fragment.append(job.build(job.nodes[job.index++]));
        job.update(() => job.host.append(fragment));
        if (job.index < job.nodes.length) renderQueue.push(job);
        else job.done(true);
        continue;
      }
      const parser = markdownParser(job.documentLinks ? 'document' : false);
      job.tokens ||= parser.lexer(job.text);
      const part = [];
      let size = 0;
      while (job.index < job.tokens.length && part.length < 8 && size < 1500) {
        const token = job.tokens[job.index++];
        part.push(token);
        size += (token.raw || token.text || '').length;
      }
      part.links = job.tokens.links;
      const fragment = fragmentOf(parser.parser(part), job);
      if (job.text.length > 8000) {
        if (!job.group || job.groupSize >= 4000) {
          job.group = document.createElement('div');
          job.group.className = 'md-part';
          job.groupSize = 0;
        }
        job.groupSize += size;
        job.update(() => {
          if (job.group.parentNode !== job.host) job.host.append(job.group);
          job.group.append(fragment);
        });
      } else job.update(() => job.host.append(fragment));
      if (job.index < job.tokens.length) renderQueue.push(job);
      else job.done(true);
    } catch {
      // Даже при отказе парсера текст остаётся текстом, никогда не HTML.
      job.host.textContent = job.text;
      job.done(false);
    }
  }
  if (renderQueue.length) renderFrame = requestAnimationFrame(drain);
}

/** Общий бюджет для всех сообщений: несколько историй не создают отдельные тяжёлые RAF. */
export async function renderMarkdownInto(host, text, {
  valid = () => true, update = (change) => change(), fileLinks = null, documentLinks = null,
} = {}) {
  host.replaceChildren();
  let done;
  const finished = new Promise((resolve) => { done = resolve; });
  const job = { host, text: String(text ?? ''), valid, update, done, fileLinks, documentLinks, tokens: null, index: 0 };
  renderVersions.set(host, job);
  if (job.text.length > 8000) {
    job.tokens = await tokenize(job.text, !!documentLinks);
    if (!valid() || renderVersions.get(host) !== job) return false;
    if (!job.tokens) { update(() => { host.textContent = job.text; }); return false; }
  }
  renderQueue.push(job);
  if (renderFrame === null) renderFrame = requestAnimationFrame(drain);
  return finished;
}

/** Построение больших списков шагов использует тот же бюджет кадра, что Markdown. */
export function renderNodesInto(host, nodes, build, { valid = () => true, update = (change) => change() } = {}) {
  host.replaceChildren();
  return new Promise((done) => {
    const job = { host, nodes, build, valid, update, done, index: 0, text: '' };
    renderVersions.set(host, job);
    renderQueue.push(job);
    if (renderFrame === null) renderFrame = requestAnimationFrame(drain);
  });
}
