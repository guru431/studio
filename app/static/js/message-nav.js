import { tr } from './i18n.js';
/* Стрелки ленты: к предыдущему и следующему своему сообщению. Кнопка шагов разворачивает, сворачивает
 * и, если задана подпись `hideLabel`, скрывает шаги.
 * `node` — `nav.code-message-nav[hidden]` с кнопками `#${prefix}-message-up`, `#${prefix}-toggle-steps`,
 * `#${prefix}-message-down`; ставит его хозяин ленты. `earlier` — `{ has(), busy(), load() }` догрузки начала ленты
 * или `null` (история целиком); `act()` — любое нажатие; `follow(false)` — прыжок к сообщению, `follow(true)` — в
 * конец; `change(apply)` — правка высоты ленты (лента внизу остаётся внизу). Слушатели `scroll` ленты и `resize`
 * окна — свои, снимает `unmount()`. */
import { el } from './ui.js';
import { icon } from './icons.js';

export function messageNav({ scroller, feed, heading, prefix = 'code', own = '.code-msg.user', steps = 'details.code-step', expandLabels, hideLabel,
  search = null, stuck, ready = () => true, earlier = null, act = () => {}, follow = () => {}, change = (apply) => apply() }) {
  const [expandLabel, collapseLabel] = expandLabels || [tr("Развернуть все команды"), tr("Свернуть все команды")];
  const previous = el('button', { type: 'button', id: `${prefix}-message-up`, class: 'icon-btn',
    'aria-label': tr("Предыдущее моё сообщение"), title: tr("Предыдущее моё сообщение"), disabled: true });
  const next = el('button', { type: 'button', id: `${prefix}-message-down`, class: 'icon-btn',
    'aria-label': tr("Следующее моё сообщение"), title: tr("Следующее моё сообщение"), disabled: true });
  const allSteps = el('button', { type: 'button', id: `${prefix}-toggle-steps`, class: 'icon-btn',
    'aria-label': expandLabel, title: expandLabel, 'aria-pressed': 'false', disabled: true });
  previous.append(icon('upward'));
  next.append(icon('downward'));
  const stepControls = {
    expanded: { label: expandLabel, icon: icon('expand') },
    collapsed: { label: collapseLabel, icon: icon('collapse') },
  };
  if (hideLabel) stepControls.hidden = { label: hideLabel, icon: icon('eye-off') };
  allSteps.append(...Object.values(stepControls).map(control => control.icon));
  const node = el('nav', { class: 'code-message-nav', 'aria-label': tr("Навигация по чату"), hidden: true }, previous, allSteps, next);
  let alive = true;
  let messageTarget = null;
  let messageScrollTop = 0;
  let stepMode = null;
  const hasEarlier = () => !!earlier?.has();

  /** Якорь — верх ленты. Сохраняем выбранное сообщение даже у конца прокрутки. */
  function messageNeighbours() {
    const users = [...feed.querySelectorAll(own)];
    if (messageTarget && (!feed.contains(messageTarget) || Math.abs(scroller.scrollTop - messageScrollTop) > 2)) {
      messageTarget = null;
    }
    const index = users.indexOf(messageTarget);
    if (index >= 0) return { before: users[index - 1], after: users[index + 1] };
    if (stuck()) return { before: users.at(-1), after: null };
    const top = messageTop();
    return { before: users.findLast((item) => item.getBoundingClientRect().top < top - 2),
      after: users.find((item) => item.getBoundingClientRect().top > top + 2) };
  }

  function messageTop() {
    return scroller.getBoundingClientRect().top;
  }

  function scrollByViewportPixels(delta) {
    const scale = Number(document.documentElement.style.getPropertyValue('--ui-scale')) || 1;
    scroller.scrollTop += delta / scale;
  }

  const read = el('button', { id: prefix + '-read', type: 'button', class: 'icon-btn', title: tr("Читать"), 'aria-label': tr("Читать") }, 'Aa');
  const back = el('button', { type: 'button', class: 'btn btn-sm' }, tr("Вернуться к вводу"));
  const label = el('strong');
  const bar = el('div', { class: 'reading-bar', hidden: true }, label, back);
  if (heading) node.prepend(read);
  if (search) node.prepend(search);
  function reading(on) {
    const pane = scroller.closest('.project-conversation, .code-chat');
    if (!pane) return;
    const top = messageTop();
    const paragraph = [...feed.querySelectorAll('p, pre, li, .bubble, .code-user-text')]
      .find(element => element.getBoundingClientRect().bottom > top);
    const offset = paragraph && paragraph.getBoundingClientRect().top - top;
    if (on) {
      label.textContent = heading() || tr("Чат");
      pane.prepend(bar);
      follow(false);
    }
    pane.classList.toggle('reading', on);
    bar.hidden = !on;
    if (paragraph) scrollByViewportPixels(paragraph.getBoundingClientRect().top - messageTop() - offset);
    if (on) back.focus({ preventScroll: true });
    else pane.querySelector('textarea')?.focus({ preventScroll: true });
  }
  read.onclick = () => reading(true);
  back.onclick = () => reading(false);

  function nextStepMode(list) {
    if (stepMode === 'hidden') return 'expanded';
    if (list.length && list.every(step => step.open)) return 'collapsed';
    if (hideLabel && stepMode === 'collapsed' && list.every(step => !step.open)) return 'hidden';
    return 'expanded';
  }

  function paint() {
    if (!scroller) return;
    if (!ready()) {
      node.hidden = false;
      read.disabled = previous.disabled = allSteps.disabled = next.disabled = true;
      return;
    }
    const { before, after } = messageNeighbours();
    const list = [...feed.querySelectorAll(steps)];
    const nextMode = nextStepMode(list);
    const stepsLabel = stepControls[nextMode].label;
    allSteps.disabled = list.length === 0;
    allSteps.setAttribute('aria-label', stepsLabel);
    allSteps.setAttribute('aria-pressed', String(nextMode === 'collapsed'));
    allSteps.title = stepsLabel;
    for (const [mode, control] of Object.entries(stepControls)) control.icon.toggleAttribute('hidden', mode !== nextMode);
    const hasNavigation = !!(feed.querySelector(own) || list.length || hasEarlier());
    node.hidden = !hasNavigation && (!search || search.hidden);
    read.hidden = previous.hidden = allSteps.hidden = next.hidden = !hasNavigation;
    read.disabled = false;
    previous.disabled = !!earlier?.busy() || (!before && !hasEarlier());
    next.disabled = !after && scroller.scrollTop + scroller.clientHeight >= scroller.scrollHeight - 2;
    const nextLabel = after ? tr("Следующее моё сообщение") : tr("В конец чата");
    next.setAttribute('aria-label', nextLabel);
    next.title = nextLabel;
  }

  async function jumpMessage(direction) {
    act();
    let target = messageNeighbours()[direction < 0 ? 'before' : 'after'];
    while (!target && direction < 0 && hasEarlier()) {
      const first = feed.querySelector(own);
      if (!await earlier.load() || !alive) return;
      const users = [...feed.querySelectorAll(own)];
      target = first ? users[users.indexOf(first) - 1] : users.at(-1);
    }
    if (!scroller) return;
    if (!target) {
      if (direction > 0) {
        messageTarget = null;
        follow(true);
        scroller.scrollTop = scroller.scrollHeight;
        paint();
      }
      return;
    }
    messageTarget = target;
    follow(false);
    scrollByViewportPixels(target.getBoundingClientRect().top - messageTop());
    messageScrollTop = scroller.scrollTop;
    paint();
  }

  previous.addEventListener('click', () => jumpMessage(-1));
  allSteps.addEventListener('click', () => {
    act();
    const list = [...feed.querySelectorAll(steps)];
    stepMode = nextStepMode(list);
    change(() => {
      feed.classList.toggle('steps-hidden', stepMode === 'hidden');
      for (const step of list) step.open = stepMode === 'expanded';
    });
    paint();
  });
  next.addEventListener('click', () => jumpMessage(1));
  scroller?.addEventListener('scroll', paint, { passive: true });
  window.addEventListener('resize', paint);

  return {
    node,
    exitReading() { if (!bar.hidden) reading(false); },
    paint,
    target: () => messageTarget,
    drop() { messageTarget = null; },
    pin() { messageScrollTop = scroller.scrollTop; },
    expanded: () => stepMode === 'expanded',
    scrollBy: scrollByViewportPixels,
    unmount() {
      alive = false;
      scroller?.removeEventListener('scroll', paint);
      window.removeEventListener('resize', paint);
    },
  };
}
