import { renderMarkdownInto } from './markdown.js';
import { tr } from './i18n.js';

function decode(value) {
  try { return decodeURIComponent(value); } catch { return null; }
}

function projectReference(source, href) {
  if (!href || /^(?:[a-z][a-z\d+.-]*:|\/\/)/i.test(href)) return null;
  const hash = href.indexOf('#');
  const heading = hash < 0 ? null : decode(href.slice(hash + 1));
  const path = decode(hash < 0 ? href : href.slice(0, hash));
  if (path === '') return { heading };
  if (!path || /[\x00-\x1f\x7f:\\*?"<>|]/.test(path) || path.startsWith('//')) return null;
  const parts = path.startsWith('/') ? [] : source.split('/').slice(0, -1);
  for (const part of path.split('/')) {
    if (!part || part === '.') continue;
    if (part === '..') {
      if (!parts.length) return null;
      parts.pop();
    } else parts.push(part);
  }
  return { path: parts.join('/'), directory: path.endsWith('/') || /(?:^|\/)\.{1,2}$/.test(path), heading };
}

function externalLink(href, image = false) {
  if (!href) return null;
  if (/^(?:https?:\/\/|\/\/)/i.test(href)) {
    try { return new URL(href, location.href).href; } catch { return null; }
  }
  return !image && /^mailto:/i.test(href) ? href : null;
}

function setExternal(link, href) {
  link.href = href;
  link.target = '_blank';
  link.rel = 'noopener noreferrer';
}

function jumpToHeading(host, heading) {
  if (!heading) return;
  const target = [...host.querySelectorAll('[data-heading]')].find(node => node.dataset.heading === heading);
  target?.scrollIntoView({ block: 'start' });
}

export async function renderProjectMarkdown(host, text, { source, signal, valid, open, image, heading }) {
  const slugs = new Map();
  const images = new Map();
  const objectUrls = new Set();
  signal.addEventListener('abort', () => {
    for (const url of objectUrls) URL.revokeObjectURL(url);
    objectUrls.clear();
  }, { once: true });
  let queue = Promise.resolve();

  function loadImage(path) {
    if (!images.has(path)) {
      const loaded = queue.then(async () => {
        if (signal.aborted) return null;
        const content = await image(path, signal);
        if (!content || signal.aborted) return null;
        if (typeof content === 'string') return content;
        const url = URL.createObjectURL(content);
        objectUrls.add(url);
        return url;
      }).catch(() => null);
      images.set(path, loaded);
      queue = loaded;
    }
    return images.get(path);
  }

  function documentLinks(fragment) {
    for (const node of fragment.querySelectorAll('h1,h2,h3,h4,h5,h6')) {
      const base = node.textContent.trim().toLowerCase().replace(/[^\p{L}\p{M}\p{N}\s_-]/gu, '').replace(/\s/g, '-');
      let slug = base;
      if (slugs.has(base)) {
        let index = slugs.get(base);
        do { slug = `${base}-${++index}`; } while (slugs.has(slug));
        slugs.set(base, index);
      }
      slugs.set(slug, 0);
      node.dataset.heading = slug;
    }
    for (const link of fragment.querySelectorAll('a[href]')) {
      const href = link.getAttribute('href');
      const remote = externalLink(href);
      if (remote) {
        setExternal(link, remote);
        continue;
      }
      const ref = projectReference(source, href);
      if (!ref) {
        link.removeAttribute('href');
        continue;
      }
      link.href = '#';
      link.addEventListener('click', event => {
        event.preventDefault();
        if (ref.path === undefined || ref.path === source) jumpToHeading(host, ref.heading);
        else open(ref);
      });
    }
    for (const img of fragment.querySelectorAll('img')) {
      const src = img.getAttribute('data-document-src');
      img.removeAttribute('data-document-src');
      const label = img.alt || tr("Открыть изображение");
      const remote = externalLink(src, true);
      const ref = projectReference(source, src);
      if (ref?.path) {
        loadImage(ref.path).then(url => {
          if (!valid()) return;
          if (url) img.src = url;
          else img.replaceWith(label);
        });
      } else if (remote && !img.closest('a')) {
        const link = document.createElement('a');
        link.className = 'code-md-external-image';
        link.textContent = label;
        setExternal(link, remote);
        img.replaceWith(link);
      } else img.replaceWith(label);
    }
  }

  if (await renderMarkdownInto(host, text, { valid, documentLinks }) && valid()) jumpToHeading(host, heading);
}
