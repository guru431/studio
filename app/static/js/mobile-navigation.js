import { tr } from './i18n.js';
/* На телефоне — все пункты рельса либо 3–4 личных и «Ещё».
 * Сохранённые отдельные разделы переносятся в их группы. */
import { el } from './ui.js';
import { icon } from './icons.js';
import { AUDIO_TASKS, NAVIGATION, SHORT_NAV_NAMES, navigationId } from './sections-meta.js';

const DEFAULT = ['chat', 'generation', 'code'];

let openEditor = null;

export function setupMobileNavigation(me) {
  const rail = document.getElementById('rail');
  const tabs = [...rail.querySelectorAll('a.tab[data-section]')];
  const captions = tabs.map(tab => tab.lastElementChild);
  const names = new Map(NAVIGATION.map(({ id, name }) => [id, name]));
  const key = `studio-mobile-nav:${me.id}`;
  const modeKey = `studio-mobile-nav-mode:${me.id}`;
  const mobile = matchMedia('(max-width: 760px)');
  let active = '';
  let primary = [...DEFAULT];
  let mode = 'compact';
  try {
    const saved = JSON.parse(localStorage.getItem(key));
    if (Array.isArray(saved) && saved.length >= 3 && saved.length <= 4) {
      const migrated = [...new Set(saved.map(navigationId))];
      if (migrated.every(id => names.has(id))) {
        primary = migrated.length >= 3 ? migrated : [...new Set([...migrated, ...DEFAULT])].slice(0, 3);
      }
    }
    if (localStorage.getItem(modeKey) === 'all') mode = 'all';
  } catch { /* Закрытое или повреждённое хранилище — стандартные разделы. */ }

  const label = el('span', { id: 'mobile-more-label' }, tr("Ещё"));
  const more = el('button', { id: 'mobile-more', class: 'mobile-more', type: 'button',
    'aria-haspopup': 'dialog', 'aria-controls': 'mobile-sections', 'aria-expanded': 'false' },
    el('span', { class: 'tab-icon' }, icon('more', 'ico mobile-more-icon'),
      el('span', { id: 'mobile-running-count', class: 'tab-count', 'aria-hidden': 'true', hidden: true })), label);
  rail.insertBefore(more, rail.querySelector('.spacer'));
  const close = el('button', { id: 'mobile-sections-close', class: 'btn-link', type: 'button' }, tr("Закрыть"));
  const links = el('nav', { id: 'mobile-section-links', 'aria-label': tr("Остальные разделы") });
  const edit = el('button', { id: 'mobile-nav-edit', class: 'btn', type: 'button' }, tr("Настроить нижнюю панель"));
  const editor = el('form', { id: 'mobile-nav-editor', hidden: true });
  const compact = el('input', { id: 'mobile-nav-mode-compact', type: 'radio', name: 'mobile-nav-mode', value: 'compact' });
  const all = el('input', { id: 'mobile-nav-mode-all', type: 'radio', name: 'mobile-nav-mode', value: 'all' });
  const modes = el('fieldset', {}, el('legend', {}, tr("Нижняя панель")),
    el('label', {}, compact, tr("3–4 раздела и «Ещё»")),
    el('label', {}, all, tr("Все разделы")));
  const choices = el('fieldset', {}, el('legend', {}, tr("Выберите 3–4 основных раздела")));
  const count = el('p', { class: 'muted', role: 'status', 'aria-live': 'polite' });
  const save = el('button', { id: 'mobile-nav-save', class: 'btn btn-accent', type: 'submit' }, tr("Сохранить"));
  const cancel = el('button', { class: 'btn', type: 'button' }, tr("Отмена"));
  const reset = el('button', { id: 'mobile-nav-reset', class: 'btn-link', type: 'button' }, tr("Стандартный порядок"));
  const inputs = tabs.map(tab => {
    const section = tab.dataset.section;
    const input = el('input', { type: 'checkbox', value: section, 'data-nav-section': section });
    choices.append(el('label', {}, input, names.get(section)));
    return input;
  });
  let order = [];
  const preview = el('div', { class: 'nav-order-preview' });
  editor.append(modes, choices, preview, count, el('div', { class: 'actions' }, save, cancel), reset);
  const heading = el('h2', { id: 'mobile-sections-title' }, tr("Ещё"));
  const dialog = el('dialog', { id: 'mobile-sections', class: 'dialog mobile-sections',
    'aria-labelledby': 'mobile-sections-title' },
    el('div', { class: 'mobile-sections-head' }, heading, close), links, edit, editor);
  document.body.append(dialog);
  let returnFocus = more;
  let direct = false;           // редактор открыт из настроек: «Сохранить» и «Отмена» закрывают окно целиком

  function setActive(section) {
    active = navigationId(section);
    const secondary = mode !== 'all' && names.has(active) && !primary.includes(active);
    label.textContent = secondary ? tr("Ещё: {0}", names.get(active)) : tr("Ещё");
    more.setAttribute('aria-label', secondary ? tr("Ещё: {0}", names.get(active)) : tr("Ещё · все разделы"));
    if (secondary) more.setAttribute('aria-current', 'page');
    else more.removeAttribute('aria-current');
    for (const link of links.children) {
      if (link.dataset.section === active) {
        const tab = tabs.find(tab => tab.dataset.section === active);
        link.setAttribute('href', tab.getAttribute('href'));
        link.setAttribute('aria-current', 'page');
      } else link.removeAttribute('aria-current');
    }
    document.dispatchEvent(new Event('studio-navigation'));
  }

  function paint() {
    const ordered = mobile.matches && mode !== 'all'
      ? [...primary.map(id => tabs.find(tab => tab.dataset.section === id)).filter(Boolean), ...tabs.filter(tab => !primary.includes(tab.dataset.section))]
      : tabs;
    for (const tab of ordered) rail.insertBefore(tab, more);
    rail.classList.toggle('mobile-all', mode === 'all');
    more.hidden = mode === 'all';
    for (const tab of tabs) tab.classList.toggle('mobile-secondary', mode !== 'all' && !primary.includes(tab.dataset.section));
    measure();
    links.replaceChildren(...tabs.filter(tab => !primary.includes(tab.dataset.section)).map(tab => {
      const link = el('a', { href: tab.getAttribute('href'), 'data-section': tab.dataset.section },
        el('span', { class: 'section-icon' }, icon(tab.dataset.section),
          el('span', { class: 'section-running-count', 'aria-hidden': 'true', hidden: true })),
        el('span', {}, names.get(tab.dataset.section)));
      const task = { generation: AUDIO_TASKS.speech, recognition: AUDIO_TASKS.transcribe, media: AUDIO_TASKS.media }[tab.dataset.section];
      if (task) {
        link.title = task;
        link.lastChild.append(el('small', { class: 'muted', 'aria-hidden': 'true' }, task));
      }
      return link;
    }));
    setActive(active);
  }

  function showEditor(show) {
    heading.textContent = show ? tr("Нижняя панель") : tr("Ещё");
    editor.hidden = !show;
    links.hidden = edit.hidden = show;
    if (show) {
      order = [...primary];
      compact.checked = mode === 'compact';
      all.checked = mode === 'all';
      for (const input of inputs) input.checked = primary.includes(input.value);
      updateCount();
      (all.checked ? all : compact).focus();
    } else if (dialog.open) {
      edit.focus();
    }
  }

  function updateCount() {
    const selected = inputs.filter(input => input.checked).length;
    order = order.filter(id => inputs.some(input => input.value === id && input.checked));
    for (const input of inputs) if (input.checked && !order.includes(input.value)) order.push(input.value);
    choices.hidden = preview.hidden = all.checked;
    preview.replaceChildren(...order.map((id, i) => {
      const row = el('div', { class: 'row' }, el('span', {}, names.get(id)));
      for (const delta of [-1, 1]) {
        const label = delta < 0 ? tr("Левее") : tr("Правее");
        const move = el('button', { type: 'button', class: 'btn btn-sm', 'data-move': id,
          'aria-label': label + ' · ' + names.get(id), disabled: !order[i + delta] }, label);
        move.onclick = () => {
          [order[i], order[i + delta]] = [order[i + delta], order[i]];
          updateCount();
          preview.querySelector(`[data-move="${id}"]:not(:disabled)`)?.focus();
        };
        row.append(move);
      }
      return row;
    }));
    count.textContent = (all.checked ? tr("Все разделы видны в нижней панели.") : tr("Выбрано {0} из 3–4.", selected))
      + tr(" Настройка только этого браузера и учётки.");
    save.disabled = !all.checked && (selected < 3 || selected > 4);
    for (const input of inputs) input.disabled = all.checked || selected === 4 && !input.checked;
  }

  function store(next, nextMode = 'compact') {
    primary = next;
    mode = nextMode;
    try {
      localStorage.setItem(key, JSON.stringify(primary));
      localStorage.setItem(modeKey, mode);
    } catch { /* До закрытия окна. */ }
    paint();
    leaveEditor();
    if (mode === 'all') dialog.close();
  }

  function leaveEditor() {
    if (direct) dialog.close();
    else showEditor(false);
  }

  more.addEventListener('click', () => {
    returnFocus = more;
    direct = false;
    showEditor(false);
    dialog.showModal();
    more.setAttribute('aria-expanded', 'true');
  });
  openEditor = (from) => {      // «Настройки → Оформление»: фокус после закрытия — на открывшую кнопку
    returnFocus = from;
    direct = true;
    dialog.showModal();
    showEditor(true);
  };
  close.addEventListener('click', () => dialog.close());
  dialog.addEventListener('close', () => {
    if (dialog.open) return;
    more.setAttribute('aria-expanded', 'false');
    (mode === 'all' && returnFocus === more ? document.getElementById('avatar') : returnFocus).focus();
  });
  links.addEventListener('click', (event) => {
    const link = event.target.closest('a');
    if (!link || event.defaultPrevented || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    location.hash = link.hash;
    dialog.close();
  });
  // окно вне раздела: жест «назад» (iPhone) меняет раздел — лист не остаётся поверх нового
  window.addEventListener('hashchange', () => { if (dialog.open) dialog.close(); });
  edit.addEventListener('click', () => showEditor(true));
  cancel.addEventListener('click', leaveEditor);
  reset.addEventListener('click', () => store([...DEFAULT]));
  editor.addEventListener('change', updateCount);
  editor.addEventListener('submit', event => {
    event.preventDefault();
    const selected = inputs.filter(input => input.checked).map(input => input.value);
    if (all.checked) store(primary, 'all');
    else if (selected.length >= 3 && selected.length <= 4) store([...order]);
  });

  // Сначала проверяем полные подписи с текущим системным шрифтом, затем сокращаем только тесные.
  function measure() {
    for (const node of captions) {
      const name = names.get(node.parentNode.dataset.section);
      if (node.textContent !== name) node.textContent = name;
    }
    if (mobile.matches && mode === 'all') {
      for (const variant of [0, 1]) {
        const tight = captions.filter(node => node.scrollWidth > node.clientWidth);
        for (const node of tight) {
          const short = SHORT_NAV_NAMES[node.parentNode.dataset.section]?.[variant];
          if (short) node.textContent = short;
        }
      }
    }
    document.documentElement.style.setProperty('--tabs-h', mobile.matches ? `${rail.offsetHeight}px` : '0px');
  }
  new ResizeObserver(measure).observe(rail);
  document.addEventListener('studio-appearance', measure);
  mobile.addEventListener('change', () => { if (!mobile.matches && dialog.open) dialog.close(); paint(); });
  paint();
  return { setActive };
}

/** Настройка нижней панели из «Настройки → Оформление» (setup ещё не прошёл — ничего). */
export function openMobileNavigationEditor(from) {
  if (openEditor) openEditor(from);
}
