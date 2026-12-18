import { tr } from './i18n.js';
/* Оболочка студии: профиль, тема, разделы по hash, меню аватара, значок «В работе» (jobs.js),
 * лупа «Поиска» (#search-open — ссылка на #/search, search.js), служебный работник.
 *
 * Маршруты: #/chat, #/chat/<id>, #/photo, #/video, #/transcribe, #/speech, #/ocr, #/translate, #/owui,
 * #/owui/<id>[/<chat>] (owui.js), #/code, #/code/<aid>[/<pid>[/<chat>]] (code.js), #/search, #/settings, #/settings/<раздел>, #/help (help.js),
 * #/myfiles (my-files.js; значок папки рядом с поиском), #/admin (только
 * администратору); прежний #/profile — #/settings, прочее — #/chat. Раздел — модуль с
 * `mount(el, ctx)` и `unmount()`; ctx = { me, navigate, id, query, hint }, id — хвост адреса
 * (#/chat/<id>, #/settings/<раздел>) или null, query — URLSearchParams после `?`
 * (#/video?photo=<image_id> — «Создать видео» из раздела фото с контекстом; ?id=<запись> — переход к записи из
 * «В работе», jobs.js: раздел открывает её и убирает ?id из адреса). Смена id в том же разделе зовёт
 * `update(ctx)` модуля, если он его экспортирует, иначе раздел монтируется заново. Раздел с `hold()`
 * может задержать любую смену адреса (true — он сам вернул адрес и спросит; code.js — несохранённая правка).
 * Раздел без готовой модели (me.capabilities.photo === false) открывается всё равно — история
 * читается, скачивается и удаляется; hint(cls) — подсказка со ссылкой на настройки раздела, её
 * раздел ставит вместо поля создания (у готового раздела hint — null). Готовность
 * берётся при открытии раздела: открытый не пересобирается, когда профиль перечитан.
 * Готовая оболочка ставит <html data-ready="1"> (по нему ждут браузерные тесты). Профиль при запуске
 * не пришёл (нет связи) — «Повторить», и сам повтор при появлении сети и возвращении на экран.
 *
 * Меню аватара (#menu) — раскрывающаяся панель, не role="menu": имя и логин, сегмент «Тема: Авто · Светлая ·
 * Тёмная» (радиокнопки — стрелки переключают; меню после выбора остаётся открытым) со строкой сохранения и
 * «Повторить», «Настройки», «Администрирование» (администратору), разделитель, «Выйти». У аватара aria-expanded;
 * Escape и нажатие вне панели закрывают её, Escape возвращает фокус аватару; фокус, ушедший из панели Tab'ом, — тоже.
 * Тема и акцент — appearance.js (выбор уходит в PATCH /api/me; отказ виден под сегментом с повтором). Тема и вид
 * ленты — в учётке: вернувшись на экран, студия перечитывает профиль (их могли сменить на другом устройстве) —
 * тема меняется сразу, вид ленты — при следующем открытии раздела (открытый не пересобирается: набранное в нём цело).
 * Перечитанный профиль — событие `studio-me` на document: чат по нему перерисовывает кнопку «Интернет». */
import { api, loadMe, me, watchSession } from './api.js';
import { isFileDrag } from './chat-drop.js';
import { setupJobs } from './jobs.js';
import { setupCodeActivity } from './code-activity.js';
import { ensureSectionOpen, installLock, lockImmediately, sectionCanHold } from './lock.js';
import { cancelRecording } from './mic.js';
import { choose, current as look, deviceSizeControls, follow, paintSave, retrySave, setupAppearance } from './appearance.js';
import { setupMobileNavigation } from './mobile-navigation.js';
import { passwordResetNotice } from './account-security.js';
import { setupPushSync } from './push-sync.js';
import { offerReceived } from './share-target.js';
import { timezoneOffer } from './timezone-offer.js';
import { GROUPS, NAVIGATION, SECTIONS as SECTION_LIST, lockSection, navigationId, parseRoute as parse, sectionName } from './sections-meta.js';
import { groupHeader, sectionTabs } from './section-tabs.js';
import { icon as svgIcon } from './icons.js';
import { lazy, pageVersion, watchDeploys } from './stale.js';
import { cancelRefresh, refreshAfterFailure, reloadStudio } from './refresh.js';
import './dialog-drafts.js';
import './sound.js';               // сигналы «Агентов» слушают снимки и вне раздела
import './chat-tabs.js';           // выход стирает вкладки диалогов и без открытого «Чата»

const LOADERS = {
  chat: () => import('./chat.js'),
  photo: () => import('./photo.js'),
  video: () => import('./video.js'),
  media: () => import('./media-workbench.js'),
  speech: () => import('./speech.js'),
  transcribe: () => import('./transcribe.js'),
  ocr: () => import('./ocr.js'),
  translate: () => import('./translate.js'),
  cleaner: () => import('./cleaner.js'),
  owui: () => import('./owui.js'),
  code: () => import('./code.js'),
  search: () => import('./search.js'),
  settings: () => import('./settings.js'),
  help: () => import('./help.js'),
  myfiles: () => import('./my-files.js'),
  admin: () => import('./admin.js'),
};
/** Экраны оболочки: имя — из реестра разделов (sections-meta.js), загрузка — модуль раздела. */
const SECTIONS = Object.fromEntries(Object.entries(LOADERS).map(([id, load]) =>
  [id, { title: sectionName(id), admin: id === 'admin', load }]));
const HINTS = Object.fromEntries(SECTION_LIST.filter((s) => s.hint).map((s) => [s.id, s.hint]));
const GROUP_ROUTES = new Map(NAVIGATION.filter(({ sections }) => sections.length > 1)
  .map(({ id, sections }) => [id, sections.map(({ id }) => `#/${id}`)]));
GROUP_ROUTES.set('media', ['#/media', '#/media/edit', '#/media/yandex-disk']);
const SHORTCUTS = new Map(SECTION_LIST.filter((s) => s.shortcut === undefined)
  .map(({ id }, index) => [index + 1, id]));
for (const { id, shortcut } of SECTION_LIST) {
  if (typeof shortcut === 'number') SHORTCUTS.set(shortcut, id);
}
/** Клавиши разделов (sectionKey): на macOS Option+цифра вводит символы — там Control+Option. */
const MAC = /Mac|iPhone|iPad/.test(navigator.platform);
const HOTKEY = MAC ? 'Control+Alt+' : 'Alt+';

const view = document.getElementById('view');
const tabs = sectionTabs('#/');
const preloadSection = document.getElementById('theme-start')?.preloadSection || (() => {});
const avatar = document.getElementById('avatar');
const menu = document.getElementById('menu');
let current = null;      // { section, module }
let renders = 0;         // номер последнего перехода: медленная загрузка раздела не перебьёт новый
let entries = 0;         // номера меток записей истории ({ entry: n } в history.state) — для hold() раздела
let mobileNavigation = null;
let announced = false;   // первая отрисовка: фокус остаётся у страницы

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
  node.append(...children);
  return node;
}

function icon(name) {
  return el('span', { class: 'badge', 'aria-hidden': 'true' }, svgIcon(name));
}

function head(section) {
  const { title } = SECTIONS[section];
  if (Object.hasOwn(GROUPS, navigationId(section))) return groupHeader(title);
  return el('header', { class: 'head' }, el('h1', {}, title));
}

function notice(iconName, text, kind, link) {
  const box = el('div', { class: kind }, icon(iconName), el('p', {}, text));
  if (link) box.append(el('a', { class: 'btn btn-accent', href: link.href }, link.text));
  return box;
}

/** Подсказка раздела без модели: новый узел на каждый вызов, `hint-bar` — полосой на месте поля
 * создания, без него — во весь пустой вид; раздел готов — null. */
function hintOf(section) {
  if (!(section in HINTS) || me.capabilities[section]) return null;
  return (cls = '') => notice(section, HINTS[section], `hint ${cls}`.trim(),
    { href: `#/settings/${section}`, text: tr("Открыть настройки") });
}

// Pass the local file to the next section in memory only.
let routeFile = null;
let opening;
function openingSection() {
  const status = el('p', { class: 'section-loading', role: 'status' }, tr("Открываем раздел…"));
  const timer = setTimeout(() => view.before(status), 400);
  opening = () => { clearTimeout(timer); status.remove(); };
}
function navigate(path, file) {
  const hash = '#/' + String(path).replace(/^#?\/?/, '');
  routeFile = file instanceof File ? { hash, file } : null;
  location.hash = hash;
}

function allowed({ section, id }) {
  const def = SECTIONS[section];
  return def && !(def.admin && !me.is_admin)
    && (id === null || section === 'chat' || section === 'settings' || section === 'code'
      || section === 'cleaner' || section === 'media' || section === 'owui' || section === 'help');
}

function revealView() {
  view.style.visibility = '';
  view.inert = false;
  // WebKit сохраняет hidden у потомков, созданных под шторкой. Явно обновляем наследование.
  // inherit оставляет их скрытыми, если lock.js всё ещё держит шторку.
  if (current?.section === 'settings') {
    getComputedStyle(view).visibility;
    for (const child of view.children) child.style.visibility = 'inherit';
  }
}

async function render() {
  opening?.();
  const file = routeFile?.hash === location.hash ? routeFile.file : null;
  routeFile = null;
  const mine = ++renders;
  if (current?.module.hold && (!view.inert || current.retryHold) && !document.documentElement.classList.contains('shrouded')) {
    let canHold;
    try {
      canHold = await sectionCanHold(current.guardedSection, current.retryHold);
    } catch (err) {
      if (mine !== renders) return;
      // Не уничтожать редактор при сбое сети. Повтор доступен и поверх модального редактора голоса.
      view.style.visibility = 'hidden';
      view.inert = true;
      current.retryHold = true;
      if (file) routeFile = { hash: location.hash, file };
      const retry = el('button', { type: 'button', class: 'btn', id: 'section-unlock-retry' }, tr("Повторить"));
      const dialog = el('dialog', { class: 'dialog', 'aria-label': tr("Проверка блокировки") },
        el('p', { role: 'alert' }, err.message), retry);
      dialog.addEventListener('cancel', event => event.preventDefault());
      retry.addEventListener('click', render);
      view.before(dialog);
      dialog.showModal();
      opening = () => { dialog.close(); dialog.remove(); };
      return;
    }
    if (mine !== renders) return;
    current.retryHold = false;
    if (canHold && current.module.hold()) {
      // hold вернул прежний адрес. Доступ к этому разделу проверен до вызова hold.
      revealView();
      return;
    }
  }
  if (mine !== renders) return;
  let route = parse(location.hash);
  if (route.section === 'profile') {            // прежний адрес профиля — настройки
    route = { section: 'settings', id: null, query: new URLSearchParams() };
    history.replaceState(history.state, '', '#/settings');
  }
  if (route.section === 'trash') {
    route = { section: 'myfiles', id: null, query: new URLSearchParams('trash=1') };
    history.replaceState(history.state, '', '#/myfiles?trash=1');
  }
  if (route.section === 'media' && route.id === 'yandex-disk' && !me.yandex_disk) {
    route = { section: 'media', id: null, query: new URLSearchParams() };
    history.replaceState(history.state, '', '#/media');
  }
  if (!allowed(route)) {
    route = { section: 'chat', id: null, query: new URLSearchParams() };
    history.replaceState(history.state, '', '#/chat');
  }
  preloadSection(route.section);
  // Проверка идёт до update/mount: старые узлы и кэш защищённого раздела не мелькают при переходе.
  openingSection();
  view.style.visibility = 'hidden';
  view.inert = true;
  const guardedSection = lockSection(route);
  try {
    await ensureSectionOpen(guardedSection);
  } catch (err) {
    if (mine !== renders) return;
    if (current) current.module.unmount();
    current = null;
    const retry = el('button', { type: 'button', class: 'btn', id: 'section-unlock-retry' }, tr("Повторить"));
    retry.addEventListener('click', render);
    view.replaceChildren(head(route.section), notice('wait', err.message, 'empty'), retry);
    showTabs(route.section);
    opening();
    revealView();
    announce(route.section);
    return;
  }
  if (mine !== renders) return;
  if (route.section === 'cleaner' && route.query.get('continue') === 'cleaner') {
    location.replace('/oidc/resume');
    return;
  }
  // метка записи: hold() раздела отличает «Назад»/«Вперёд» (запись с меткой) от новой записи; разделы, меняя адрес
  // своей записи, держат history.state
  if (!(history.state && history.state.entry)) history.replaceState({ ...history.state, entry: ++entries }, '');
  activateRail(route);
  const ctx = { me, navigate, id: route.id, query: route.query, hint: hintOf(route.section), file };
  if (current && current.section === route.section && current.module.update) {
    current.guardedSection = guardedSection;
    try { await current.module.update(ctx); } finally { if (mine === renders) opening(); }
    if (mine !== renders) return;
    revealView();
    return;
  }
  let module;
  try {
    module = await lazy(SECTIONS[route.section].load);
  } catch (err) {               // прежняя версия статики после выкладки — плашка «Студия обновилась» (stale.js)
    module = { mount(node) { node.replaceChildren(head(route.section),
      notice('wait', err.message, 'empty')); }, unmount() {} };
  }
  if (mine !== renders) return;
  opening();
  cancelRecording({ section: true });           // запись голоса прежнего раздела не переживает его (встреча — переживает)
  if (current) current.module.unmount();
  view.replaceChildren();
  current = { section: route.section, module, guardedSection };
  module.mount(view, ctx);
  showTabs(route.section);
  revealView();
  announce(route.section);
}

function showTabs(section) {
  tabs.setActive(section);
  if (!tabs.node.hidden) view.querySelector('.group-head')?.append(tabs.node);
}

function groupKey(id) {
  return `studio-group-tab:${me.id}:${id}`;
}

function restoreGroupTabs() {
  for (const tab of document.querySelectorAll('#rail a[data-section]')) {
    const group = tab.dataset.section;
    const routes = GROUP_ROUTES.get(group);
    if (!routes) continue;
    let href;
    try { href = localStorage.getItem(groupKey(group)); }
    catch { return; }       // При закрытом хранилище ссылки хранят текущий выбор до перезагрузки.
    if (routes.includes(href) && (href !== '#/media/yandex-disk' || me.yandex_disk)) tab.setAttribute('href', href);
  }
}

function activateRail({ section, id }) {
  const group = navigationId(section);
  for (const tab of document.querySelectorAll('#rail a[data-section]')) {
    if (tab.dataset.section !== group) {
      tab.removeAttribute('aria-current');
      continue;
    }
    tab.setAttribute('aria-current', 'page');
    const routes = GROUP_ROUTES.get(group);
    if (!routes) continue;
    // Запоминаем вкладку. Адрес записи и параметры запуска остаются только в истории браузера.
    const nested = id && `#/${section}/${id}`;
    const href = routes.includes(nested) && (nested !== '#/media/yandex-disk' || me.yandex_disk)
      ? nested : `#/${section}`;
    if (tab.getAttribute('href') !== href) tab.setAttribute('href', href);
    try { localStorage.setItem(groupKey(group), href); } catch { /* Ссылка уже обновлена. */ }
  }
  mobileNavigation?.setActive(section);
}

/** Показан новый раздел: имя во вкладке браузера и фокус на его заголовке — диктор слышит, куда перешли
 * (WCAG 2.4.2, 2.4.3). Фокус — кадром позже и только если раздел не взял его сам (поле ввода на компьютере,
 * ui.js focusDesktop) и он не внутри раздела; первая отрисовка страницы фокус не трогает. */
function announce(section) {
  document.title = tr("{0} — Студия", SECTIONS[section].title);
  if (!announced) { announced = true; return; }
  const mine = renders;
  requestAnimationFrame(() => {
    const active = document.activeElement;
    if (mine !== renders || view.inert || (active && active !== document.body && view.contains(active))
      || document.querySelector('dialog[open]')) return;
    const target = view.querySelector('h1') || view;
    if (!target.hasAttribute('tabindex')) target.setAttribute('tabindex', '-1');
    target.focus({ preventScroll: true });
  });
}

/** Вкладки рельса — из реестра разделов, группами; у «Агентов» — число работающих сессий и точка входящих
 * (code-activity.js). Подпись остаётся видимой на узком экране и продублирована в aria-label. */
function buildRail() {
  const rail = document.getElementById('rail');
  const refresh = document.getElementById('refresh-app');
  refresh.append(svgIcon('refresh'));
  refresh.addEventListener('click', reloadStudio);
  const search = document.getElementById('search-open');
  search.append(svgIcon('search'));
  search.setAttribute('aria-keyshortcuts', `${HOTKEY}/`);
  search.title = tr("Поиск · {0}/", HOTKEY);
  document.getElementById('myfiles-open').append(svgIcon('folder'));
  document.getElementById('jobs').prepend(svgIcon('jobs'));
  const spacer = rail.querySelector('.spacer');
  for (const { id, name, sections } of NAVIGATION) {
    const glyph = id === 'code'
      ? el('span', { class: 'tab-icon' }, svgIcon(id),
        el('span', { id: 'code-running-count', class: 'tab-count', 'aria-hidden': 'true', hidden: '' }),
        el('span', { id: 'code-inbox-dot', class: 'tab-dot', 'aria-hidden': 'true', hidden: '' }))
      : el('span', { class: 'tab-icon' }, svgIcon(id),
        el('span', { class: 'tab-count section-running-count', 'aria-hidden': 'true', hidden: '' }));
    const first = sections[0].id;
    const keys = [...SHORTCUTS].filter(([, section]) => sections.some(s => s.id === section))
      .map(([digit]) => HOTKEY + digit).join(' ');
    const tab = el('a', { class: 'tab', href: `#/${first}`,
      'data-section': id, 'aria-label': name, title: name,
      ...(keys ? { 'aria-keyshortcuts': keys, title: `${name} · ${keys}` } : {}) },
      glyph, el('span', {}, name));
    rail.insertBefore(tab, spacer);
  }
  meetingDot(rail, refresh);
}

/** «● Запись мм:сс» у рельса, пока идёт запись встречи (recorder.js, событие `studio-meeting`): смена раздела её не
 * прерывает, точка ведёт обратно в «Звук». На телефоне — плашкой над нижними вкладками. */
function meetingDot(rail, before) {
  const time = el('span', { class: 'rec-dot-time' });
  const dot = el('a', { id: 'rec-dot', class: 'rec-dot', href: '#/transcribe', hidden: '' },
    el('span', { class: 'rec-dot-mark', 'aria-hidden': 'true' }), el('span', {}, tr("Запись")), time);
  rail.insertBefore(dot, before);
  document.addEventListener('studio-meeting', ({ detail }) => {
    dot.hidden = !detail;
    if (!detail) return;
    const s = Math.floor(detail.seconds);
    const mmss = `${String(Math.floor((s % 3600) / 60)).padStart(2, '0')}:${String(s % 60).padStart(2, '0')}`;
    time.textContent = s >= 3600 ? `${Math.floor(s / 3600)}:${mmss}` : mmss;
    dot.classList.toggle('paused', detail.paused);
    const label = detail.paused ? tr("Запись на паузе · {0}", time.textContent) : tr("Идёт запись · {0}", time.textContent);
    dot.setAttribute('aria-label', label);
    dot.title = label;
  });
}

/** Клавиши разделов на компьютере: Alt+1…9 — прежние разделы, Alt+0 — «Очистка», Alt+/ — «Поиск»;
 * на macOS — Control+Option (Option+цифра там вводит символы). По event.code — работают и в русской раскладке.
 * Не срабатывают в открытом окне (dialog), при наборе IME, с Shift/Meta (и Ctrl вне macOS: Ctrl+Alt — это AltGr) и в
 * contenteditable. В обычном поле работают: Alt+цифра текста не вводит, а поле задания «Агентов» и «Чата» держит фокус.
 * Клавиши «Агентов» (code.js shortcut: Ctrl+Alt+←/→, Ctrl+K) с этими не пересекаются. */
function sectionKey(event) {
  if (event.defaultPrevented || event.isComposing || event.repeat || !event.altKey || event.shiftKey || event.metaKey
    || event.ctrlKey !== MAC) return;
  if (document.querySelector('dialog[open]')
    || (event.target instanceof Element && event.target.closest('[contenteditable]:not([contenteditable="false"])'))) return;
  if (event.code === 'KeyL' && me.screen_lock) {
    event.preventDefault();
    openMenu(false);
    lockImmediately();
    return;
  }
  const digit = /^Digit([0-9])$/.exec(event.code);
  const section = event.code === 'Slash' ? 'search' : SHORTCUTS.get(Number(digit?.[1]));
  if (!section) return;
  event.preventDefault();
  navigate(section);
}

function openMenu(open) {
  if (open) {
    const version = document.getElementById('menu-version');
    version.textContent = pageVersion ? `Studio ${pageVersion}` : '';   // версия страницы, не перечитанного профиля
    version.hidden = !pageVersion;
  }
  menu.hidden = !open;
  avatar.setAttribute('aria-expanded', String(open));
}

function setupMenu() {
  document.getElementById('menu-device-controls').append(deviceSizeControls('menu'));
  const lockMenu = document.getElementById('menu-lock');
  const syncLockMenu = () => { lockMenu.hidden = !me.screen_lock; };
  lockMenu.setAttribute('aria-keyshortcuts', `${HOTKEY}L`);
  lockMenu.title = `${tr("Запереть сейчас")} · ${HOTKEY}L`;
  lockMenu.addEventListener('click', () => { openMenu(false); lockImmediately(); });
  document.addEventListener('studio-me', syncLockMenu);
  syncLockMenu();
  const showName = () => {
    avatar.textContent = (me.name || me.login).slice(0, 1).toUpperCase();
    document.getElementById('menu-name').textContent = me.name || me.login;
    document.getElementById('menu-login').textContent = me.login;
    document.getElementById('menu-login').hidden = !me.name || me.name === me.login;
  };
  document.addEventListener('studio-me', showName);
  showName();
  document.getElementById('menu-admin').hidden = !me.is_admin;
  avatar.addEventListener('click', (event) => {
    event.stopPropagation();
    openMenu(menu.hidden);
  });
  document.addEventListener('click', (event) => {     // в фазе захвата: лента в режиме выделения глушит нажатие
    if (!menu.hidden && !menu.contains(event.target) && !avatar.contains(event.target)) openMenu(false);
  }, true);
  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape' && !menu.hidden) {
      const device = document.getElementById('menu-device');
      if (device.open && device.contains(document.activeElement)) {
        device.open = false;
        device.querySelector('summary').focus();
        return;
      }
      openMenu(false);
      avatar.focus();
    }
  });
  // фокус ушёл из панели (Tab за «Выйти», Shift+Tab за аватар) — панель закрыта; щелчок по пустому месту
  // (relatedTarget null) оставляет её — его закрывает обработчик нажатия выше
  document.addEventListener('focusout', (event) => {
    if (menu.hidden || (event.target !== avatar && !menu.contains(event.target))) return;
    const next = event.relatedTarget;
    if (next && !menu.contains(next) && next !== avatar) openMenu(false);
  });
  menu.addEventListener('click', (event) => {   // выбор темы меню не закрывает: видно, что тема сменилась
    const link = event.target.closest('a.menu-item');
    if (!link || event.defaultPrevented || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    navigate(link.hash);
    openMenu(false);
  });
  const themes = [...menu.querySelectorAll('input[name="menu-theme"]')];
  for (const input of themes) input.addEventListener('change', () => { if (input.checked) choose('theme', input.value); });
  const status = document.getElementById('theme-save-status');
  const retry = document.getElementById('theme-save-retry');
  retry.addEventListener('click', retrySave);
  follow(menu, () => {
    for (const input of themes) input.checked = input.value === look().theme;
    paintSave(status, retry);
  });
}

async function start() {
  buildRail();
  // Публичный код выбранного раздела можно получать параллельно с профилем, до показа любых данных.
  if (parse(location.hash).section === 'code') SECTIONS.code.load().catch(() => {});
  const worker = 'serviceWorker' in navigator
    ? navigator.serviceWorker.register('/sw.js', { scope: '/' }).catch(() => null) : null;
  installLock();             // до профиля: запертая студия покажет экран блокировки раньше раздела
  watchSession();            // выход в другой вкладке этого браузера — на вход сразу
  try {
    await loadMe();
  } catch (err) {
    if (err.code !== 'login') retryLater(err, worker);
    return;
  }
  await enter(worker);
}

/** Профиль не пришёл: даём повторить вход в оболочку и запускаем общее обновление. */
function retryLater(first, worker) {
  let asking = false;
  const say = (err) => {
    const box = notice('wait', tr("Студия не открылась: {0}.", err.message), 'empty');
    const again = el('button', { type: 'button', class: 'btn btn-accent', id: 'start-retry' }, tr("Повторить"));
    again.addEventListener('click', retry);
    box.append(again);
    view.replaceChildren(box);
  };
  async function retry() {
    if (asking || document.visibilityState !== 'visible') return;
    asking = true;
    cancelRefresh();         // повтор на месте: перезагрузка refresh.js по тому же `online` открыла бы студию второй раз
    try {
      await loadMe();
    } catch (err) {
      asking = false;
      if (err.code !== 'login') {
        say(err);
        refreshAfterFailure(err);
      }
      return;
    }
    window.removeEventListener('online', retry);
    document.removeEventListener('visibilitychange', retry);
    await enter(worker);
  }
  say(first);
  refreshAfterFailure(first);
  window.addEventListener('online', retry);
  document.addEventListener('visibilitychange', retry);
}

/** Профиль есть: тема, меню, раздел по адресу. */
async function enter(worker) {
  setupAppearance();
  watchDeploys();            // выкладка при возвращении на экран — плашка «Студия обновилась»
  setupMenu();
  setupJobs({ navigate });
  restoreGroupTabs();
  mobileNavigation = setupMobileNavigation(me);
  window.addEventListener('hashchange', render);
  document.addEventListener('keydown', sectionKey);
  for (const type of ['dragover', 'drop']) window.addEventListener(type, (event) => {
    if (isFileDrag(event)) event.preventDefault();
  });
  await render();
  offerReceived();           // принятое листом «Поделиться» (sw.js) — окно выбора раздела
  const offer = timezoneOffer();   // пояс устройства не совпал с учёткой — предложить свой
  if (offer) view.prepend(offer);
  setupCodeActivity();
  await worker;
  setupPushSync();           // подписка push, которую служебный работник не смог отправить запертым (sw.js)
  passwordResetNotice(me, navigate);   // пароль сбросил администратор — совет про аварийный выход
  document.documentElement.dataset.ready = '1';
}

start();
