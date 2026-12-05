import { iconButton } from './icons.js';
import { tr } from './i18n.js';
import { el, words } from './ui.js';

export function projectPin(save) {
  const node = iconButton('star', tr("Закрепить проект"), { class: 'icon-btn code-project-pin', hidden: true });
  const error = el('p', { class: 'project-pin-error error', role: 'status' });
  const pending = new Set();
  let current = null;

  function paint(project) {
    if (current?.key !== project?.key) error.textContent = '';
    current = project;
    node.hidden = !project;
    if (!project) return;
    node.setAttribute('aria-label', tr("Закрепить проект {0}", project.name));
    node.setAttribute('aria-pressed', String(project.pinned));
    node.setAttribute('aria-disabled', String(pending.has(project.key)));
    node.title = project.pinned ? tr("Открепить проект") : tr("Закрепить проект");
  }

  node.addEventListener('click', async () => {
    const project = current;
    if (!project || pending.has(project.key)) return;
    pending.add(project.key);
    error.textContent = '';
    paint(current);
    try {
      await save(project, !project.pinned);
    } catch (err) {
      if (node.isConnected && current?.key === project.key) error.textContent = words(err);
    } finally {
      pending.delete(project.key);
      paint(current);
    }
  });

  return { node, error, paint };
}
