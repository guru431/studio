import { tr } from './i18n.js';
import { placePopup } from './menu.js';
import { button, dialogContents, el } from './ui.js';

/** Первый клик создаёт панель. Повторный клик закрывает её через popovertarget. */
export function projectPopupTrigger(trigger, id, open) {
  trigger.setAttribute('aria-haspopup', 'dialog');
  trigger.setAttribute('aria-expanded', 'false');
  trigger.setAttribute('aria-controls', id);
  trigger.setAttribute('popovertarget', id);
  const click = (event) => {
    if (trigger.getAttribute('aria-expanded') === 'true') return;
    event.preventDefault();
    open();
  };
  trigger.addEventListener('click', click);
  return () => trigger.removeEventListener('click', click);
}

export function openProjectPopup(host, trigger, { title, label, className = '', body = [], actions = [],
  cancelText = tr("Закрыть"), closeInHeading = false, onClose }) {
  const id = trigger.getAttribute('aria-controls');
  const requestClose = () => close(true);
  const closeButton = button(cancelText, { class: 'btn dialog-close' }, requestClose);
  const node = el('div', { id, class: `popup-menu project-popup ${className}`.trim(), popover: 'auto', role: 'dialog',
    tabindex: '-1', 'aria-label': label, 'aria-labelledby': label ? null : `${id}-title` },
    ...dialogContents(`${id}-title`, title, [el('div', { class: 'project-popup-body' }, ...body),
      el('div', { class: 'actions' }, closeButton, ...actions)], closeInHeading ? requestClose : null));
  const isOpen = () => node.matches(':popover-open');
  const controller = new AbortController();
  const { signal } = controller;
  const verticalAnchor = trigger.closest('.code-views') || trigger;
  let frame = 0;

  function close(focus = false) {
    if (!isOpen()) return;
    node.hidePopover();
    if (focus && trigger.isConnected) trigger.focus({ preventScroll: true });
  }

  function place() {
    if (signal.aborted) return;
    if (!trigger.getClientRects().length) close();
    else placePopup(node, trigger, { align: 'end', verticalAnchor });
  }

  function schedule() {
    if (frame || signal.aborted) return;
    frame = requestAnimationFrame(() => { frame = 0; place(); });
  }

  const observer = new ResizeObserver(schedule);
  node.addEventListener('beforetoggle', ({ newState }) => {
    trigger.setAttribute('aria-expanded', String(newState === 'open'));
    if (newState === 'open') return;
    controller.abort();
    observer.disconnect();
    cancelAnimationFrame(frame);
    queueMicrotask(() => node.remove());
    onClose?.();
  });
  node.addEventListener('keydown', (event) => {
    if (event.key !== 'Escape' || event.defaultPrevented || event.target.closest('dialog[open]')) return;
    event.preventDefault();
    event.stopPropagation();
    close(true);
  });
  document.addEventListener('studio-locked', () => close(), { signal });
  for (const viewport of [window, window.visualViewport]) {
    viewport?.addEventListener('resize', schedule, { signal });
    viewport?.addEventListener('scroll', (event) => {
      if (!(event.target instanceof Node && node.contains(event.target))) schedule();
    }, { signal, capture: true });
  }
  host.append(node);
  place();
  observer.observe(node);
  observer.observe(trigger);
  if (verticalAnchor !== trigger) observer.observe(verticalAnchor);
  node.focus({ preventScroll: true });
  return { node, close, isOpen };
}

export function closeProjectPopup(host) {
  host.querySelector('.project-popup:popover-open')?.hidePopover();
}
