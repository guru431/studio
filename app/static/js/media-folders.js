import { tr, locale } from './i18n.js';
import { icon } from './icons.js';
import { button, el } from './ui.js';

/** The library knows the complete hierarchy. Disk adds children as folders are opened. */
export function folderTree(label, navigate) {
  const box = el('nav', { class: 'media-tree', 'aria-label': tr("Дерево папок") });
  const toggle = button(tr("Папки"), { class: 'btn btn-sm media-tree-toggle', 'aria-expanded': 'false' }, () => {
    toggle.setAttribute('aria-expanded', String(toggle.getAttribute('aria-expanded') !== 'true'));
  });
  toggle.prepend(icon('folder'));
  const expanded = new Set(['']);
  function paint(folders, current) {
    const children = new Map();
    for (const item of folders) {
      const prefix = item.path.split('/').slice(0, -1).join('/');
      if (!children.has(prefix)) children.set(prefix, []);
      children.get(prefix).push(item);
    }
    const parts = current.split('/');
    for (let i = 0; i < parts.length; i++) expanded.add(parts.slice(0, i).join('/'));
    expanded.add(current);
    function branch(item) {
      const { path } = item;
      const name = path ? path.split('/').at(-1) : label;
      const go = button('', { class: 'media-tree-name', 'aria-current': path === current ? 'page' : null,
        title: path || label }, () => {
        toggle.setAttribute('aria-expanded', 'false');
        navigate(item);
      });
      go.append(icon('folder'), el('span', {}, name));
      const nested = children.get(path);
      const group = el('div', { class: 'media-branches' });
      const expand = button('', { class: 'media-tree-arrow', 'aria-label': name, disabled: !nested });
      function display() {
        const open = expanded.has(path);
        expand.setAttribute('aria-expanded', String(open));
        expand.replaceChildren(icon(open ? 'down' : 'next'));
        group.hidden = !open;
        if (open && !group.childElementCount)
          group.append(...nested.sort((a, b) => a.path.localeCompare(b.path, locale(), { numeric: true })).map(branch));
      }
      if (nested) {
        expand.onclick = () => {
          if (expanded.has(path)) expanded.delete(path);
          else expanded.add(path);
          display();
        };
        display();
      }
      return el('div', {}, el('div', { class: 'media-tree-row' }, expand, go), group);
    }
    box.replaceChildren(branch({ path: '', id: '' }));
  }
  return { box, toggle, paint };
}
