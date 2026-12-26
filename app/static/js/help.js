import { language, tr } from './i18n.js';
import { api } from './api.js';
import { icon } from './icons.js';
import { renderMarkdown } from './markdown.js';
import { sectionName } from './sections-meta.js';
import { el, words } from './ui.js';

const START = 'start';
const href = (id) => id === START ? '#/help' : `#/help/${id}`;
let screen = null;

// Иллюстрации есть только в статьях Studio. Адреса и разметку из руководств MCP сюда не передаём.
function articleBody(markdown, lang) {
  const prose = el('div', { class: 'md help-prose' });
  let start = 0;
  for (const match of markdown.matchAll(/^::image ([a-z-]+) (.+)$/gm)) {
    const [, name, caption] = match;
    const url = new URL(`../help/${lang === 'en' ? 'en' : 'ru'}/${name}.png`, import.meta.url);
    prose.append(renderMarkdown(markdown.slice(start, match.index)),
      el('figure', { class: 'help-figure' },
        el('a', { href: url, target: '_blank', rel: 'noopener', title: tr("Открыть изображение") },
          el('img', { src: url, alt: caption, loading: 'lazy', decoding: 'async' })),
        el('figcaption', { class: 'small muted' }, caption)));
    start = match.index + match[0].length;
  }
  prose.append(renderMarkdown(markdown.slice(start)));
  return prose;
}

export function mount(view, ctx) {
  const controller = new AbortController();
  const { signal } = controller;
  const groups = { start: '', work: tr("Диалоги и проекты"), tools: tr("Инструменты"), agents: tr("Агенты"),
    media: tr("Медиа и документы"),
    history: tr("Файлы и история"), account: tr("Учётка и безопасность") };
  const icons = { start: 'info', chat: 'chat', projects: 'project', skills: 'bulb', knowledge: 'doc',
    internet: 'globe', cleaner: 'cleaner', owui: 'owui', tools: 'tiles', office: 'file', tables: 'table',
    reference: 'search', agents: 'code', sessions: 'subagents', editor: 'pencil', git: 'branch', phone: 'android',
    visual: 'photo', video: 'video', audio: 'transcribe', speech: 'speech', media: 'media', dub: 'talk',
    documents: 'ocr', translate: 'translate', files: 'folder', sharing: 'share', jobs: 'jobs', search: 'search',
    account: 'person', connections: 'plug', security: 'pick', admin: 'list' };
  const quick = ['chat', 'agents', 'files', 'security'];
  const source = el('select', { id: 'help-source', class: 'input' },
    el('option', { value: '' }, tr("Выберите руководство")));
  const sources = el('label', { class: 'help-sources', hidden: true },
    el('span', { class: 'help-group-label' }, tr("Руководства MCP")), source);
  const toc = el('nav', { id: 'help-toc', 'aria-label': tr("Разделы справки") });
  const search = el('input', { type: 'search', class: 'input', id: 'help-query',
    placeholder: tr("Поиск по справке"), 'aria-label': tr("Поиск по справке") });
  const empty = el('p', { class: 'small muted', hidden: true, role: 'status' }, tr("Ничего не найдено"));
  const choices = el('div', { class: 'help-choices' }, empty, toc, sources);
  const menu = el('div', { id: 'help-menu', class: 'help-menu' }, search, choices);
  const toggle = el('button', { type: 'button', class: 'btn help-toggle',
    'aria-controls': menu.id, 'aria-expanded': 'false' }, icon('list'), tr("Разделы справки"), icon('down'));
  const sidebar = el('aside', { class: 'help-sidebar' }, toggle, menu);
  const status = el('p', { id: 'help-status', class: 'muted small', role: 'status' }, tr("Загрузка…"));
  const article = el('article', { id: 'help-text', class: 'help-text' }, status);
  view.append(el('header', { class: 'head' }, el('h1', {}, sectionName('help'))),
    el('div', { class: 'help-page' }, sidebar, article));

  let topics = [];
  let requested = ctx.id || START;
  let generation = 0;

  function revealTopic() {
    const link = toc.querySelector('[aria-current]');
    if (!link || !choices.clientHeight) return;
    const y = link.offsetTop - choices.scrollTop;
    if (y < 0 || y + link.offsetHeight > choices.clientHeight) {
      choices.scrollTop = link.offsetTop - (choices.clientHeight - link.offsetHeight) / 2;
    }
  }

  function setMenu(open) {
    toggle.setAttribute('aria-expanded', String(open));
    if (open) revealTopic();
  }
  toggle.addEventListener('click', () => setMenu(toggle.getAttribute('aria-expanded') !== 'true'));

  function focusArticle(heading) {
    requestAnimationFrame(() => {
      if (!heading.isConnected || view.inert) return;
      view.scrollTop = 0;
      heading.focus({ preventScroll: true });
    });
  }

  function topicLink(topic, card = false) {
    const link = el('a', { class: card ? 'help-card' : 'help-topic', href: href(topic.id), 'data-help-section': topic.id },
      icon(icons[topic.id] || 'doc'), el('span', {}, topic.title), card ? icon('next') : null);
    link.addEventListener('click', (event) => {
      if (event.button || event.altKey || event.ctrlKey || event.shiftKey || event.metaKey) return;
      setMenu(false);
      if (link.hash === location.hash) showTopic(topic.id, true);
    });
    return link;
  }

  function renderMenu() {
    const normalize = value => value.toLowerCase().replaceAll('ё', 'е');
    const terms = normalize(search.value).trim().split(/\s+/);
    toc.replaceChildren();
    choices.scrollTop = 0;
    for (const [group, label] of Object.entries(groups)) {
      const links = topics.filter(topic => {
        if (topic.group !== group) return false;
        const text = normalize(topic.title + ' ' + topic.markdown);
        return terms.every(term => text.includes(term));
      }).map(topic => topicLink(topic));
      if (links.length) toc.append(el('div', { class: 'help-group' },
        label ? el('p', { class: 'help-group-label' }, label) : null, ...links));
    }
    empty.hidden = !!toc.childElementCount;
  }
  search.addEventListener('input', () => {
    renderMenu();
    if (!source.value) markTopic();
  });

  function markTopic() {
    for (const link of toc.querySelectorAll('a')) {
      if (link.dataset.helpSection === requested) link.setAttribute('aria-current', 'page');
      else link.removeAttribute('aria-current');
    }
  }

  function showTopic(id, focus = false) {
    requested = id || START;
    if (!topics.length) return;
    generation += 1;
    const topic = topics.find((item) => item.id === requested) || topics[0];
    const title = el('h2', { id: `help-${topic.id}`, tabindex: '-1' }, topic.title);
    requested = topic.id;
    markTopic();
    revealTopic();
    source.value = '';
    const cards = topic.id === START ? el('div', { class: 'help-cards' },
      ...quick.map((key) => topics.find((item) => item.id === key)).filter(Boolean).map((item) => topicLink(item, true))) : null;
    article.replaceChildren(title, articleBody(topic.markdown, article.lang), ...(cards ? [cards] : []));
    if (focus) focusArticle(title);
  }

  source.addEventListener('change', async () => {
    if (!source.value) { showTopic(requested, true); return; }
    const mine = ++generation;
    const title = el('h2', { tabindex: '-1' }, source.selectedOptions[0].textContent);
    for (const link of toc.querySelectorAll('[aria-current]')) link.removeAttribute('aria-current');
    setMenu(false);
    status.textContent = tr("Загрузка…");
    article.replaceChildren(title, status);
    focusArticle(title);
    try {
      const reply = await api('POST', '/api/help/server', JSON.parse(source.value), { signal });
      if (mine !== generation || signal.aborted) return;
      status.replaceWith(el('div', { class: 'md help-prose' }, renderMarkdown(reply.markdown)));
    } catch (err) {
      if (mine === generation && !signal.aborted) status.textContent = words(err);
    }
  });

  api('GET', language() === 'en' ? '/api/help/topics?lang=en' : '/api/help/topics', undefined, { signal }).then((found) => {
    if (signal.aborted) return;
    article.lang = toc.lang = found.lang || 'ru';
    topics = found.topics.filter((topic) => topic.id !== 'admin' || ctx.me.is_admin);
    if (!topics.length) { status.textContent = tr("Руководство не найдено"); return; }
    renderMenu();
    showTopic(requested);
  }, (err) => { if (!signal.aborted) status.textContent = words(err); });

  api('GET', '/api/help', undefined, { signal }).then((found) => {
    if (signal.aborted) return;
    for (const server of found.servers) {
      source.append(el('optgroup', { label: server.name }, ...server.resources.map((resource) =>
        el('option', { value: JSON.stringify({ sid: server.sid, uri: resource.uri }) }, resource.name))));
    }
    sources.hidden = source.options.length < 2;
  }, () => {});   // статьи Студии доступны во время сбоя MCP

  screen = { controller, showTopic };
}

export function update(ctx) {
  screen?.showTopic(ctx.id, true);
}

export function unmount() {
  screen?.controller.abort();
  screen = null;
}
