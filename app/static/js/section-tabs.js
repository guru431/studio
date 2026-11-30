import { GROUPS, NAVIGATION, navigationId } from './sections-meta.js';
import { icon } from './icons.js';
import { el } from './ui.js';

export function groupHeader(title, className = '', ...actions) {
  return el('header', { class: `head group-head ${className}`.trim() },
    el('h1', { class: 'sr' }, title), el('div', { class: 'group-head-actions' }, ...actions));
}

/** Навигация внутри группы. Ссылки сохраняют адреса разделов и историю браузера. */
export function sectionTabs(prefix, select = null) {
  const node = el('nav', { class: 'section-tabs', hidden: true });
  let currentGroup = null;

  function setActive(section) {
    const id = navigationId(section);
    const group = Object.hasOwn(GROUPS, id) ? id : null;
    if (group !== currentGroup) {
      currentGroup = group;
      node.hidden = !group;
      if (group) {
        node.setAttribute('aria-label', GROUPS[group]);
        const { sections } = NAVIGATION.find((item) => item.id === group);
        node.replaceChildren(...sections.map(({ id, name }) => {
          const link = el('a', { href: prefix + id, 'data-section': id }, icon(id), el('span', {}, name));
          if (select) link.addEventListener('click', (event) => {
            event.preventDefault();
            select(id);
          });
          return link;
        }));
      } else {
        node.replaceChildren();
      }
    }
    for (const link of node.children) {
      if (link.dataset.section === section) link.setAttribute('aria-current', 'page');
      else link.removeAttribute('aria-current');
    }
  }

  return { node, setActive };
}
