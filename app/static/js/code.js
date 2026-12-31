import { tr } from './i18n.js';
/* Раздел «Claude Code» (#/code) — спека 2026-10-29-studio-code-workspace-design (раскладка, панель, адреса, рабочее
 * место) поверх 2026-10-28-studio-claude-code-design (мост, PIN, чат, файлы).
 *
 * Раскладка строится один раз на показ раздела (mount) и живёт до unmount: слева — панель компьютеров и проектов
 * (code-panel.js), справа — строка пути, статус Git и «Описание проекта · Зеркало · Доступ · Файлы · Чат»;
 * под ними тело; update(ctx) перерисовывает
 * только правую часть. Компьютеров нет — панели нет, справа «Компьютеров пока нет.» и «Скачать мост» (ui.js
 * agentDownload). Списки прокручиваются в #view, открытый чат и файлы — в собственных областях.
 * Телефон (≤ 760 px): панель выезжает по ☰ (#code-panel-toggle), прячется после выбора проекта,
 * нажатия на фон и Escape; сама открыта, пока проекта нет, и при отказе closed.
 *
 * Адреса (§6.7):
 * - #/code — открытый проект, вид и активная вкладка из рабочего места учётки (code-workspace.js; location.replace на
 *   их адрес), их нет — «Выберите проект слева»; #/code/<aid> — входная ссылка: этот компьютер в панели, дальше как
 *   #/code;
 * - #/code/<aid>/<pid> — проект: есть вкладки — заменой на активную (или на «Файлы» / «Git», если рабочее место
 *   смотрело их у этого проекта), нет — создание чата и сессии во всю ширину (code-sessions.js); ?tab=new — тот же
 *   экран новой вкладки по «+»; ?tab=files|git — «Файлы» и «Git»
 *   (code-files.js: «Файлы» — один экземпляр, пока открыт тот же проект, «Git» — заново при каждом показе);
 * - #/code/<aid>/<pid>/<chat> — чат: section#code-chat сразу, затем chatView (code-chat.js); сессии нет во вкладках
 *   (push, «В работе») — она добавляется (act('open')); «Открыть файл» шага — «Файлы» проекта и файл: путь ждёт
 *   перехода в памяти модуля (wantFile), в адрес не попадает.
 * Проект — ссылкой (новая запись истории), вкладка и вид — заменой (location.replace): «Назад» не листает вкладки. Вид —
 * в рабочее место (act('place')). Плашка пути — имя компьютера (GET /api/agents) и проекта (GET …/projects — память на
 * время показа раздела, общая с панелью); не ссылка. Компьютер не на связи (по списку компьютеров) — справа только
 * слова, запросов к мосту нет.
 *
 * Вкладки (code-tabs.js, §6.4): ряд проекта — из рабочего места, показанная — активна (у «Файлов» и «Git» — ни одна);
 * названия и метки — из GET …/chats проекта (один запрос на открытие проекта, общий с сессиями и чатом). Выбор вкладки,
 * пункт «+», «Новый чат» — адрес чата заменой, вкладку открывает показ чата. «×» — act('close'), показанная — соседняя
 * справа, иначе слева, последняя — сессии проекта; так же «Закрыть чат» и 404 not_found истории (gone). Ряд
 * перерисовывается на каждую смену рабочего места; показанная здесь вкладка, которой там уже нет (убрали на другом
 * устройстве), остаётся, пока с неё не уйдут.
 *
 * PIN — в панели. Любой 409 closed или событие closed потока (сессию закрыли: блокировка, выход, 3 часа простоя,
 * перезапуск моста) — returnTo (адрес, где застал отказ, и файл отказа «Сохранить») и поле PIN этого компьютера в
 * панели; адрес не меняется. Второй отказ того же адреса returnTo не трогает. Компьютер открылся (opened) — правая
 * часть заново по этому адресу, у «Файлов» — с файлом и правкой. ?pin=<aid> (прежние ссылки) — то же поле, ?pin уходит
 * из адреса. PIN живёт только в поле панели и переменной её обработчика. Текст сервера и машины — только textContent.
 *
 * Правка файла не сохранена, а адрес уходит (переключатель, проект, «Назад», другой раздел студии) — адрес возвращается
 * (history.replaceState новой записи; «Назад» и «Вперёд» на запись с меткой entry роутера — pushState после неё) и
 * спрашивает окно «Изменения не сохранены» «Файлов»; «Уйти без сохранения» — снова туда (hold — его зовёт роутер
 * app.js до смены адреса или раздела). */
import { api, me, transientFailure } from './api.js';
import { icon, svg } from './icons.js';
import { projectGit, gitLevel, GIT_ACTIONS } from './code-git.js';
import { projectMembers } from './project-members.js';
import { projectMirrors } from './project-mirrors.js';
import { closeProjectPopup, openProjectPopup, projectPopupTrigger } from './project-popover.js';
import { projectPin } from './project-pin.js';
import { engineOrder } from './code-options.js';
import { panelView } from './code-panel.js';
import { sessionList } from './code-sessions.js';
import { tabBar } from './code-tabs.js';
import { act, get, load, reset, subscribe, tabs as tabsOf } from './code-workspace.js';
import { lazy } from './stale.js';
import { refreshAfterFailure, refreshRequested } from './refresh.js';
import { AGENT_DRAFTS, draftStore } from './dialog-drafts.js';
import { onSectionClear } from './section-clear.js';
import { agentDownload, el, words } from './ui.js';

const OFFLINE = tr("Компьютер не на связи — включите его и запустите мост");
const NONE = tr("Компьютеров пока нет.");
const PICK = tr("Выберите проект слева");
const NO_AGENT = tr("Нет такого компьютера");
const AID_RE = /^\d+$/;
const PID_RE = /^[0-9a-f]{16}$/;
const CHAT_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const VIEWS = [['files', 'folder', tr("Файлы")], ['chat', 'chat', tr("Чат")]];
const IDLE_POLL_SEC = 20;        // метки вкладок: GET …/chats открытого проекта (тесты подменяют паузу setTimeout)
const IDLE_POLL_FOR_SEC = 1800;  // ... не дольше этого после действия владельца в разделе (как опрос live чата)
const LISTING_RETRY_MS = 2500;
const LISTING_RETRIES = 2;

let host = null;
let ctx = null;
let gen = 0;            // номер отрисовки: ответ прежнего адреса новый не перерисует
let ui = null;          // раскладка раздела
let panel = null;
let none = false;       // компьютеров нет
let view = null;        // чат или сессии — снимаются со сменой адреса
/** Открытый проект: { key, aid, pid, naming, listing, items, info, bar, files, git, chatBox, filesBox, gitBox }. */
let proj = null;
let shownChat = null;   // чат на экране (вкладка, что подсвечена)
let shownKey = null;    // вид на экране: chat, files, git
let shownStatus = null; // строка отказов показанного адреса
let blocked = null;     // aid компьютера, о котором правая часть сказала «не на связи» / «нет такого» (без запросов)
let acted = 0;          // последнее действие владельца в разделе (нажатие, клавиша)
let pollTimer = null;   // следующий опрос меток
let wantFile = null;    // путь файла из шага чата до перехода на «Файлы» — только в памяти
let returnTo = null;    // { aid, hash, file } — где компьютер оказался закрыт: после PIN — туда (file — к файлу)
let freshChat = null;   // чат, заведённый «Новым чатом» в этом окне, до первого показа: ему — выбор устройства
let copyStart = null;   // { aid, pid, chat, text, skill? } — задание чата отдельной копии (separateCopy) или проверки
                        // другим помощником (verifyWith: текст и навык — в поле, без отправки) до его показа
let shownHash = null;   // адрес отрисованной правой части: сюда возвращает несохранённая правка
let shownState = null;  // метка записи отрисованного адреса ({ entry: n } в history.state — ставит роутер app.js)
/** Проекты компьютеров (GET …/projects): aid → обещание списка, пока показан раздел; отказ не запоминается. */
const lists = new Map();
// Только метаданные списков, в памяти этой страницы; ключ включает учётку, компьютер и проект.
const chatLists = new Map();
const CHAT_LISTS_MAX = 20;
let refreshModels = refreshRequested;
document.addEventListener('studio-code-clear', () => { lists.clear(); chatLists.clear(); });
/** Чаты с неотправленным черновиком: ✎ вкладки. */
const draftKeys = new Set();
function clearDraftTabs() { draftKeys.clear(); paintTabs(); }
onSectionClear('code', clearDraftTabs);
document.addEventListener('studio-before-auto-refresh', (event) => {
  if (proj?.files?.dirty() || view?.refreshBlocked?.()) event.preventDefault();
});
document.addEventListener('studio-code-draft', ({ detail }) => {
  if (detail.draft) draftKeys.add(detail.key);
  else draftKeys.delete(detail.key);
  if (proj && detail.key.startsWith(`${proj.aid}/`)) paintTabs();
});
document.addEventListener('studio-code-snapshot', ({ detail }) => {
  if (proj && Number(proj.aid) === detail.aid) {
    proj.queuePaused = new Set(detail.items.filter((item) => item.project === proj.pid && item.queue_paused)
      .map((item) => item.chat));
    paintTabs();
  }
});
let wantSearch = false; // Ctrl+K: экран новой вкладки ставит фокус в поиск сессий

function cacheKey(p) {
  return `${me.id}/${p.key}`;
}

/** Перенаправление без записи в истории браузера; своё — без вопроса о несохранённой правке. */
function redirect(path) {
  shownHash = `#/${path}`;
  location.replace(shownHash);
}

/** Роутер app.js перед любой сменой адреса (переключатель, проект, раздел, «Назад»): правка файла не сохранена —
 * адрес назад, вопрос окном «Файлов»; «Уйти без сохранения» — снова на новый адрес. true — переход задержан.
 * Новая запись (ссылка, location.hash =, location.replace) метки не несёт — она и становится адресом файла. С меткой —
 * переход по истории («Назад», «Вперёд») на запись, что студия уже показывала (любой раздел): её не трогать (иначе
 * запись, куда ушли, пропала бы из истории), адрес файла — новой записью после неё; «Уйти» — назад на неё. */
export function hold() {
  const files = proj && proj.files;
  if (!files || !files.dirty() || !shownHash || location.hash === shownHash) return false;
  const target = location.hash;
  if (history.state && history.state.entry) {
    history.pushState(shownState, '', shownHash);
    files.leave(() => history.back());
  } else {
    history.replaceState(shownState, '', shownHash);
    files.leave(() => location.replace(target));
  }
  return true;
}

function base(aid, pid) {
  return `/api/code/agents/${aid}${pid ? `/projects/${pid}` : ''}`;
}

function projectsOf(aid, fresh = false, force = false, passive = false) {
  const key = String(aid);
  if (fresh || !lists.has(key)) {
    const promise = api('GET', `${base(aid)}/projects${force ? '?refresh=true' : ''}`, undefined,
      { headers: passive ? { 'x-studio-passive': '1' } : {} }).then(({ items }) => {
        if (!items.some((item) => item.virtual)) return items;
        const names = new Set(), repeated = new Set();
        for (const item of items) {
          if (item.virtual) item.name = tr("Управление телефоном");
          if (names.has(item.name)) repeated.add(item.name);
          names.add(item.name);
        }
        for (const item of items) {
          if (!item.virtual && repeated.has(item.name)) item.name += ' · ' + item.pid.slice(0, 6);
        }
        return items;
      });
    lists.set(key, promise);
    promise.catch(() => {
      if (lists.get(key) === promise) lists.delete(key);
    });
  }
  return lists.get(key);
}

async function agentOf(aid) {
  return ((await panel.agents()) || []).find((a) => String(a.id) === String(aid)) || null;
}

/** Имя проекта (из списка проектов его компьютера) — один запрос на проект; отказ — повтор при следующем показе. */
function projectName(p) {
  if (!p.naming) {
    p.naming = projectsOf(p.aid).then((items) => {
      const project = items.find((x) => x.pid === p.pid);
      p.shared = !!project?.shared;
      p.readonly = project?.readonly === true;    // наблюдатель совместного проекта: только просмотр
      p.virtual = project?.virtual === true;
      p.upload = project?.upload === true;
      p.edit = project?.edit === true;
      p.memberCount = project?.member_count ?? 0;
      p.dir = typeof project?.dir === 'string' ? project.dir : null;   // ссылки на файлы в ответах (мост ≥ 0.41.0)
      return project?.name || null;
    });
    p.naming.catch(() => {
      p.naming = null;
    });
  }
  return p.naming;
}

/* ---- раскладка ------------------------------------------------------------------- */

function panelOpen(open) {
  if (!ui) return;
  ui.root.classList.toggle('panel-open', open);
  ui.backdrop.hidden = !open;
  ui.toggle.setAttribute('aria-expanded', String(open));
  panel?.visible();
}

function onKey(event) {
  if (event.key === 'Escape') panelOpen(false);
  else shortcut(event);
}

/** Клавиши раздела (D2), по event.code — работают и в русской раскладке. Ctrl+Alt+←/→ — соседняя вкладка (текста не
 * вводит, поэтому и из поля задания); Ctrl+K (⌘K) — поиск сессий проекта, без проекта — поиск проектов панели;
 * в поле на macOS Ctrl+K — «стереть до конца строки», его не трогаем. В открытом окне (dialog) — ничего. */
function shortcut(event) {
  if (event.defaultPrevented || event.isComposing || !ui || (event.target instanceof Element && event.target.closest('dialog'))) return;
  const arrow = event.code === 'ArrowLeft' ? -1 : event.code === 'ArrowRight' ? 1 : 0;
  if (arrow && event.ctrlKey && event.altKey && !event.shiftKey && !event.metaKey) {
    const p = proj;
    if (!p) return;
    const { tabs } = tabsOf(p.aid, p.pid);
    if (shownChat && !tabs.includes(shownChat)) tabs.push(shownChat);
    if (!tabs.length) return;
    event.preventDefault();
    const at = shownKey === 'chat' && shownChat ? tabs.indexOf(shownChat) : -1;
    toChat(p, at < 0 ? tabsOf(p.aid, p.pid).active || tabs[0] : tabs[(at + arrow + tabs.length) % tabs.length]);
    return;
  }
  if (event.code !== 'KeyK' || event.altKey || event.shiftKey || event.ctrlKey === event.metaKey) return;
  const field = event.target instanceof Element && event.target.closest('input, textarea, select, [contenteditable]');
  if (event.ctrlKey && field && /Mac|iPhone|iPad/.test(navigator.platform)) return;
  event.preventDefault();
  if (!proj) {
    panelOpen(true);
    panel?.search();
    return;
  }
  const search = document.getElementById('code-chat-search');
  if (search && shownKey === 'chat' && !shownChat) search.focus();
  else {
    wantSearch = true;
    location.replace(`#/code/${proj.aid}/${proj.pid}?tab=new`);
  }
}

function layout() {
  const toggle = el('button', { type: 'button', id: 'code-panel-toggle', class: 'icon-btn code-panel-toggle',
    'aria-controls': 'code-panel', 'aria-expanded': 'false', 'aria-label': tr("Компьютеры и проекты"),
    title: tr("Компьютеры и проекты") });
  toggle.innerHTML = svg('list');   // константа icons.js
  const placeAgent = el('span', { class: 'code-place-agent' });
  const placeProject = el('b', { class: 'code-place-project' });
  const placeShared = el('span', { id: 'code-project-shared', class: 'code-project-shared', hidden: true }, tr("Общий доступ"));
  const pin = projectPin(({ aid, pid }, pinned) => act('pin', { aid, pid, pinned }));
  const place = el('span', { id: 'code-place', class: 'code-place', hidden: true }, pin.node, placeAgent,
    el('span', { class: 'code-place-sep', 'aria-hidden': 'true' }, ' / '), placeProject);
  const switches = VIEWS.map(([key, glyph, text]) => {
    const button = el('button', { type: 'button', role: 'tab', id: `code-tab-${key}`, class: 'project-mode',
      'aria-selected': 'false', 'aria-label': text, title: text }, icon(glyph), el('span', {}, text));
    button.addEventListener('click', () => switchTo(key));
    return button;
  });
  const modeSwitch = el('div', { class: 'project-mode-switch', role: 'tablist', 'aria-label': tr("Вид проекта") }, ...switches);
  const tabsHost = el('div', { class: 'code-tabs-host', hidden: true });
  const repoStatus = el('button', { type: 'button', id: 'code-repo-status', class: 'code-repo-status', hidden: true });
  projectPopupTrigger(repoStatus, 'code-git-dialog', () => openGitPopup(repoStatus));
  const views = el('div', { class: 'code-views' }, modeSwitch);
  const tools = el('div', { class: 'code-project-tools', hidden: true }, repoStatus, views);
  const top = el('div', { class: 'code-top' },
    el('div', { class: 'code-head' }, el('div', { class: 'code-location' }, toggle, place), placeShared, tools),
    pin.error, tabsHost);
  const statusBox = el('div', { class: 'code-status-box' });
  const body = el('div', { class: 'code-body' });
  const backdrop = el('div', { class: 'code-backdrop', hidden: true });
  const root = el('div', { class: 'code-ws' }, el('section', { class: 'code-main' }, top, statusBox, body), backdrop);
  toggle.addEventListener('click', () => panelOpen(!root.classList.contains('panel-open')));
  backdrop.addEventListener('click', () => panelOpen(false));
  root.addEventListener('pointerdown', onAct);
  root.addEventListener('keydown', onAct);
  document.addEventListener('keydown', onKey);
  document.addEventListener('visibilitychange', onVisibility);
  host.replaceChildren(root);
  ui = { root, top, tabsHost, toggle, place, placeAgent, placeProject, placeShared, pin, tools, views, modeSwitch, switches,
    repoStatus, statusBox, body, backdrop };
}

/** Компьютеров нет: панели нет, справа во всю ширину подсказка, как подключить. */
function empty() {
  none = true;
  closeProject();
  panelOpen(false);
  if (panel) panel.unmount();
  ui.top.hidden = true;
  ui.statusBox.replaceChildren();
  const badge = el('span', { class: 'badge', 'aria-hidden': 'true' });
  badge.innerHTML = svg('code');   // константа icons.js
  ui.body.replaceChildren(el('div', { id: 'code-empty', class: 'empty' }, badge, el('p', {}, NONE),
    agentDownload(panel.androidRelease())));
}

/** Переключатели вида и плашка пути: key — вид открытого проекта, null — проекта нет. */
function frame(key) {
  ui.place.hidden = key === null;
  ui.tools.hidden = key === null;
  ui.repoStatus.hidden = key === null || !ui.repoStatus.textContent;
  if (key === null) ui.tabsHost.hidden = true;
  ui.tabsHost.classList.toggle('file-view-chats-hidden', key === 'files');
  for (const button of ui.switches) button.setAttribute('aria-selected', String(button.id === `code-tab-${key}`));
  if (!proj) return;
  if (key !== 'git' && proj.git) {
    proj.git.unmount();
    proj.git = null;
  }
  proj.chatBox.hidden = key !== 'chat';
  proj.filesBox.hidden = key !== 'files';
  proj.gitBox.hidden = key !== 'git';
}

/** «Чат» — активная вкладка (её нет — сессии проекта), «Файлы» — вид; адрес — заменой. */
function switchTo(key) {
  if (!proj) return;
  const { active } = tabsOf(proj.aid, proj.pid);
  const tail = key !== 'chat' ? `?tab=${key}` : active ? `/${active}` : '';
  const hash = `#/code/${proj.aid}/${proj.pid}${tail}`;
  if (location.hash !== hash) location.replace(hash);
  else if (key === 'chat') view?.focus?.();
}

async function openProjectReadme(p) {
  if (proj !== p || p.readmeButton.disabled) return;
  const mine = gen;
  const status = shownStatus;
  p.readmeButton.disabled = true;
  status.textContent = '';
  try {
    const { items } = await api('POST', `${base(p.aid, p.pid)}/files`, { path: '' });
    if (proj !== p || mine !== gen) return;
    const files = items.filter(item => !item.dir);
    const readme = files.find(item => item.name === 'README.md')
      || files.find(item => /^readme\.md$/i.test(item.name))
      || files.find(item => /^readme\.(?:markdown|mdown)$/i.test(item.name));
    if (!readme) {
      status.textContent = tr("В корне проекта нет README");
      return;
    }
    if (shownKey === 'files' && p.files) p.files.leave(() => p.files.open(readme.name));
    else {
      wantFile = readme.name;
      if (shownKey === 'files') render();
      else ctx.navigate(`code/${p.aid}/${p.pid}?tab=files`);
    }
  } catch (err) {
    if (proj === p && mine === gen) failed(err, p.aid, status);
  } finally {
    p.readmeButton.disabled = false;
  }
}

function toChat(p, chat, focus = true) {
  const hash = `#/code/${p.aid}/${p.pid}/${chat}`;
  if (location.hash !== hash) location.replace(hash);
  else if (focus) view?.focus?.();
}

function listingStatus(p, message) {
  if (proj === p && shownKey === 'chat' && !shownChat && shownStatus?.isConnected
      && (!shownStatus.textContent || shownStatus.textContent === p.listingNotice)) {
    shownStatus.textContent = p.listingNotice = message;
  }
}

/** Сессии проекта (GET …/chats): общий запрос; принудительное чтение моста — только при refresh. */
function chatsOf(p, { reload = false, passive = false, refresh = reload } = {}) {
  if (!p.listing || (reload && !p.listingPending)) {
    p.listingPending = true;
    if (!passive) p.listingRetries = 0;
    refresh ||= refreshRequested && !p.listing;
    const headers = { ...(refresh ? { 'x-studio-refresh': 'true' } : {}), ...(passive ? { 'x-studio-passive': '1' } : {}) };
    const promise = api('GET', `${base(p.aid, p.pid)}/chats`, undefined, { headers }).then((out) => {
      if (p.listing === promise) {
        const received = new Set(out.items.map((item) => item.chat));
        p.items = out.items.map((item) => item.unknown ? { ...item, title: p.info.get(item.chat)?.title } : item);
        if (out.complete === false) p.items.push(...[...p.info.values()].filter((old) => !received.has(old.chat))
          .map((old) => ({ ...old, empty: false, unknown: true })));
        p.loaded = true;
        p.complete = out.complete !== false;
        p.listingTrouble = !p.complete;
        if (p.complete) p.listingRetries = 0;
        p.info = new Map(p.items.map((c) => [c.chat, c]));
        if (proj === p) {
          const recover = retryListingSoon(p);
          listingStatus(p, !p.complete && !recover
            ? tr("Не все сессии удалось обновить. Показаны последние известные сведения.") : '');
          const key = cacheKey(p);
          chatLists.delete(key);
          // При возвращении метки активности ждут свежего ответа компьютера.
          chatLists.set(key, p.items.map((c) => ({ ...c, running: false, asking: false })));
          if (chatLists.size > CHAT_LISTS_MAX) chatLists.delete(chatLists.keys().next().value);
          if (passive) view?.updateSessions?.(p.items);
          paintTabs();
          p.gitActions?.controls();
          if (passive && shownStatus?.isConnected && shownStatus.dataset.retryChat
              && (p.complete || p.info.has(shownChat))) render();
        }
      }
      return p.items;
    });
    p.listing = promise;
    promise.then(() => {
      if (p.listing === promise) p.listingPending = false;
    }, (err) => {
      if (p.listing !== promise) return;
      p.listing = null;
      p.listingPending = false;
      if (transientFailure(err)) {
        p.listingTrouble = true;
        if (!retryListingSoon(p) && passive) listingStatus(p, words(err));
      }
    });
  }
  return p.listing;
}

/** Ряд вкладок открытого проекта: вкладки рабочего места и показанная здесь, если там её уже нет. */
function paintTabs() {
  const p = proj;
  if (!p || !p.bar) return;
  const { tabs } = tabsOf(p.aid, p.pid);
  if (shownChat && !tabs.includes(shownChat)) tabs.push(shownChat);
  // Компьютер не на связи — ряд остаётся с точкой «не на связи»; неизвестный компьютер — ряда нет.
  ui.tabsHost.hidden = (blocked === String(p.aid) && !p.offline) || !tabs.length;
  const info = p.queuePaused ? new Map([...p.info].map(([chat, item]) => [chat, { ...item, queue_paused: p.queuePaused.has(chat) }]))
    : p.info;
  p.bar.show({ tabs, active: shownKey === 'chat' ? shownChat : null, info, loaded: p.loaded,
    choosing: shownKey === 'chat' && !shownChat, offline: !!p.offline,
    drafts: new Set(tabs.filter((chat) => draftKeys.has(`${p.aid}/${chat}`))) });
  p.gitActions?.controls();
  ensurePoll();
}

/* ---- метки вкладок: опрос, пока страница видна и владелец недавно что-то делал в разделе ---------------------- */

/** Опрос — фоновые просьбы (`X-Studio-Passive`): мост с `passive_requests` срок PIN не продлевает, старый мост
 * продлевает (протокол §3), поэтому опрос всё равно идёт только при видимой странице, не дольше IDLE_POLL_FOR_SEC
 * после действия и только у открытого проекта; список чатов нужен для вкладок и повторной сверки неполного каталога. */
function polling(p) {
  return !!p && proj === p && document.visibilityState !== 'hidden' && Date.now() - acted < IDLE_POLL_FOR_SEC * 1000
    && p.canStart;
}

function stopPoll() {
  clearTimeout(pollTimer);
  pollTimer = null;
}

function retryListingSoon(p) {
  if (!p.listingTrouble || p.listingRetries >= LISTING_RETRIES || !polling(p)) return false;
  stopPoll();
  ensurePoll();
  return true;
}

function ensurePoll() {
  const p = proj;
  if (pollTimer || !polling(p)) return;
  const recovering = p.listingTrouble && p.listingRetries < LISTING_RETRIES;
  pollTimer = setTimeout(async () => {
    pollTimer = null;
    if (!polling(p)) return;
    if (recovering && !p.listingTrouble) return ensurePoll();
    try {
      if (recovering) {
        p.listingRetries++;
        await chatsOf(p, { reload: true, passive: true });
      } else {
        await Promise.all([!p.phone && p.repo.refresh(true, true),
          ...(view?.updateSessions || p.listingTrouble || tabsOf(p.aid, p.pid).tabs.length
            ? [chatsOf(p, { reload: true, passive: true })] : [])]);
      }
    } catch (err) {
      if (err.code === 'closed' || err.code === 'offline') return; // скажет о нём показанный чат
    }
    if (proj === p) ensurePoll();
  }, recovering ? LISTING_RETRY_MS : IDLE_POLL_SEC * (p.items.some((row) => row.running || row.asking) ? 1000 : 3000));
}

function onAct() {
  acted = Date.now();
  ensurePoll();
}

/** Вернулись на экран — рабочее место заново (другое устройство могло его поменять): панель и ряд — по нему, а проект,
 * вкладка и адрес на экране — прежние; ушли — опроса нет. */
function onVisibility() {
  if (document.visibilityState === 'hidden') {
    stopPoll();
    return;
  }
  load().catch(() => {});
  if (proj?.canStart && !proj.phone) proj.repo.refresh(true);
  ensurePoll();
}

/** Вкладка уходит (сессия на машине остаётся); показанная — на соседнюю справа, иначе слева, последняя — к сессиям. */
function closeTab(p, chat) {
  const shown = proj === p && shownKey === 'chat' && shownChat === chat;
  if (shown) shownChat = null;
  act('close', { aid: Number(p.aid), pid: p.pid, chat });
  if (!shown) {
    if (proj === p && shownKey === 'chat' && !shownChat && view) {
      view.unmount();
      sessions(gen, p, shownStatus);
    }
    return;
  }
  const { active } = tabsOf(p.aid, p.pid);
  if (active) toChat(p, active);
  else location.replace(`#/code/${p.aid}/${p.pid}`);
}

function created(p, chat, engine = 'claude') {
  freshChat = chat;
  p.info.set(chat, { chat, title: null, engine });
  toChat(p, chat);
}

/** Проект справа: «Файлы» и «Git» прежнего проекта уходят, плашка — имя компьютера и проекта. */
function enter(aid, pid) {
  const key = `${aid}/${pid}`;
  if (proj && proj.key === key) {
    if (!ui.placeProject.textContent || ui.placeProject.textContent === tr("Проект")) plaque(proj);
    return;
  }
  closeProject();
  const pane = (hidden) => el('div', { class: 'code-pane', hidden });
  const p = { key, aid, pid, naming: null, listing: null, listingRetries: 0, loaded: false, items: [], info: new Map(), bar: null, files: null, git: null,
    repo: projectGit(aid, pid),
    chatBox: pane(false), filesBox: pane(true), gitBox: pane(true),
    readmeButton: el('button', { type: 'button', id: 'code-project-readme', class: 'chip', hidden: true,
      'aria-label': tr("Описание проекта"), title: tr("Описание проекта") }, icon('info')),
    mirrorButton: el('button', { type: 'button', id: 'code-project-mirror', class: 'chip', hidden: true }, tr("Зеркало"),
      el('span', { class: 'code-mirror-count', 'aria-hidden': 'true', hidden: true })),
    accessButton: el('button', { type: 'button', id: 'code-project-access', class: 'chip',
      title: tr("Совместная работа"), 'aria-label': tr("Доступ к проекту"), hidden: true },
      el('span', { class: 'compact-label' }, tr("Доступ")), icon('person', 'ico compact-icon'),
      el('span', { class: 'code-access-count', 'aria-hidden': 'true', hidden: true })) };
  ui.views.insertBefore(p.accessButton, ui.modeSwitch);
  ui.views.insertBefore(p.mirrorButton, p.accessButton);
  ui.views.insertBefore(p.readmeButton, p.mirrorButton);
  p.readmeButton.addEventListener('click', () => openProjectReadme(p));
  const cached = chatLists.get(cacheKey(p));
  if (cached) {
    p.items = cached;
    p.info = new Map(cached.map((c) => [c.chat, c]));
    p.loaded = true;
  }
  proj = p;
  ui.repoStatus.replaceChildren();
  ui.repoStatus.hidden = true;
  p.repo.subscribe((state) => {
    if (proj !== p) return;
    const { data, error } = state;
    ui.repoStatus.dataset.gitLevel = data ? gitLevel(data.files?.length, data.upstream ? data.ahead : data.unpushed) : 'unknown';
    ui.repoStatus.classList.toggle('unavailable', !!error);
    ui.repoStatus.hidden = !data && !error;
    if (!data) {
      ui.repoStatus.textContent = error?.code === 'not_git' ? tr("Без Git") : error ? tr("Git недоступен") : '';
      ui.repoStatus.title = error?.code === 'not_git' ? tr("Не репозиторий git") : tr("Действия Git и повторная проверка");
      ui.repoStatus.setAttribute('aria-label', ui.repoStatus.title);
      return;
    }
    const files = Array.isArray(data.files) ? data.files : [];
    const branch = typeof data.branch === 'string' && data.branch ? data.branch : 'HEAD';
    const ahead = data.upstream ? Number(data.ahead) || 0 : data.unpushed || 0;
    const behind = data.upstream ? Number(data.behind) || 0 : 0;
    const glyph = el('span', { class: 'code-repo-icon', 'aria-hidden': 'true' });
    glyph.innerHTML = svg('branch');   // константа icons.js
    ui.repoStatus.replaceChildren(glyph, el('span', { class: 'code-repo-branch' }, `${branch}${files.length ? '*' : ''}`));
    if (behind) ui.repoStatus.append(el('span', { class: 'code-repo-sync' }, `↓${behind}`));
    if (ahead) ui.repoStatus.append(el('span', { class: 'code-repo-sync' }, `↑${ahead}`));
    const changed = data.truncated ? `≥${files.length}` : files.length;
    ui.repoStatus.title = [tr("Ветка {0}", branch), files.length ? tr("Незакоммиченных файлов: {0}", changed) : tr("Изменений нет"),
      data.upstream || '', behind ? tr("Позади на {0}", behind) : '', ahead ? tr("Не запушено: {0}", ahead) : '',
      tr("По локальным данным Git, без fetch"), tr("Действия Git")].filter(Boolean).join(' · ');
    ui.repoStatus.setAttribute('aria-label', ui.repoStatus.title);
  });
  p.bar = tabBar(ui.tabsHost, {
    add: () => location.replace(`#/code/${aid}/${pid}?tab=new`),
    pick: (chat, keyboard = false) => toChat(p, chat, !keyboard),
    close: (chat) => closeTab(p, chat),
    move: (chat, index) => act('move', { aid: Number(aid), pid, chat, index }),
  });
  ui.body.replaceChildren(p.chatBox, p.filesBox, p.gitBox);
  ui.placeAgent.textContent = '';
  ui.placeProject.textContent = '…';
  panel.here(aid, pid);
  plaque(proj);
}

function paintProjectPin() {
  if (!proj?.name) {
    ui.pin.paint(null);
    return;
  }
  const { key, name, pid } = proj;
  const aid = Number(proj.aid);
  const pinned = (get().pins || []).some((item) => item.aid === aid && item.pid === pid);
  ui.pin.paint({ key, name, aid, pid, pinned });
}

function closeProject() {
  if (!proj) return;
  closeProjectPopup(ui.root);
  ui.placeShared.hidden = true;
  ui.pin.paint(null);
  proj.members?.unmount();
  proj.accessButton.remove();
  proj.mirrors?.unmount();
  proj.mirrorButton.remove();
  proj.readmeButton.remove();
  stopPoll();
  if (proj.bar) proj.bar.unmount();
  if (proj.files) proj.files.unmount();
  if (proj.git) proj.git.unmount();
  proj.repo.unmount();
  proj = null;
  if (panel) panel.here(null);
}

async function plaque(p) {
  const agent = await agentOf(p.aid);
  if (proj !== p) return;
  ui.placeAgent.textContent = agent ? agent.name : tr("Компьютер");
  if (!agent || !agent.online || !(await panel.ready(p.aid))) {
    if (proj === p) ui.placeProject.textContent = tr("Проект");
    return;
  }
  let name = null;
  try {
    name = await projectName(p);
  } catch {
    // отказ скажет правая часть
  }
  if (proj === p) {
    p.name = name;
    ui.placeProject.textContent = name || tr("Проект");
    paintProjectPin();
    ui.placeShared.hidden = !p.shared;
    p.readmeButton.hidden = !name || agent.platform === 'android';
    if (name && !agent.shared && !p.members && agent.platform !== 'android') {
      p.mirrors = projectMirrors(ui.root, p.mirrorButton, p.aid, { pid: p.pid, name, capable: agent.project_mirror });
      p.mirrors.refresh();
      p.mirrorButton.hidden = false;
      const badge = p.accessButton.querySelector('.code-access-count');
      const paintAccess = (count) => {
        badge.textContent = count ? String(count) : '';
        badge.hidden = !count;
        p.accessButton.setAttribute('aria-label', count ? tr("Доступ к проекту · {0} · участников: {1}", name, count)
          : tr("Доступ к проекту · {0}", name));
      };
      paintAccess(p.memberCount);
      p.members = projectMembers(ui.root, p.accessButton, p.aid, { pid: p.pid, name }, (count) => {
        if (count === p.memberCount) return;
        p.memberCount = count;
        lists.delete(String(p.aid));
        paintAccess(count);
        const shared = count > 0;
        if (p.shared === shared) return;
        p.shared = shared;
        panel.sharing(p.aid, p.pid, shared);
        if (proj === p) ui.placeShared.hidden = !shared;
      });
      p.accessButton.hidden = false;
    }
  }
}

/** Проект и вид — в рабочее место, если там другое. */
function remember(aid, pid, key) {
  const place = get().place;
  if (!place || place.aid !== Number(aid) || place.pid !== pid || place.view !== key) act('place', { aid: Number(aid), pid, view: key });
}

/* ---- отказы и PIN ------------------------------------------------------------------ */

/** Отказ запроса: closed — поле PIN этого компьютера в панели (с `file` — после PIN к этому файлу), offline — словами
 * из «Текстов», прочее — словами. Кэши раздела и метки активности сбрасывают только closed и 404 самого компьютера
 * (`computer: true`); «нет файла» или сессии моста — обычный отказ. */
function failed(err, aid, status, file = null) {
  if (['module', 'updated'].includes(err?.code)) refreshAfterFailure(err);
  if (err?.code === 'closed' || (err?.code === 'not_found' && err.detail?.computer === true)) {
    document.dispatchEvent(new Event('studio-code-clear'));
  }
  if (err && err.code === 'closed') {
    if (proj && String(proj.aid) === String(aid)) {
      proj.canStart = false;
      closeProjectPopup(ui.root);
      proj.repo.clear();
      chatLists.delete(cacheKey(proj));
      proj.listing = null;
      proj.items = [];
      proj.info.clear();
      proj.loaded = false;
    }
    const key = String(aid);
    if (!returnTo || returnTo.aid !== key || returnTo.hash !== location.hash) returnTo = { aid: key, hash: location.hash, file };
    else if (file !== null) returnTo.file = file;
    panelOpen(true);
    panel.pin(aid);
    return;
  }
  if (status) status.textContent = err && err.code === 'offline' ? OFFLINE : words(err);
}

/** Компьютер открыт (панель): назад, где его закрытость застала; справа о нём было «не на связи» (мост вернулся, его
 * нажали в панели) — правая часть заново; иначе она не меняется. */
function opened(aid) {
  const back = returnTo && returnTo.aid === String(aid) ? returnTo : null;
  if (!back) {
    if (blocked === String(aid)) render();
    return;
  }
  returnTo = null;
  panelOpen(false);
  wantFile = back.file;                 // render возьмёт его для «Файлов»
  if (location.hash !== back.hash) location.replace(back.hash);
  else render();
}

function usable(agent, status) {
  if (!agent) status.textContent = NO_AGENT;
  else if (!agent.online) status.textContent = OFFLINE;
  return !!agent && agent.online;
}

/* ---- правая часть ------------------------------------------------------------------ */

async function lobby(mine, aid) {
  const pinFor = ctx.query && ctx.query.get('pin');
  const pinning = !aid && !!pinFor && AID_RE.test(pinFor);
  if (pinning) {
    history.replaceState(history.state, '', '#/code');     // метка записи (hold) — та же
    shownHash = location.hash;
    panel.pin(pinFor);
  } else if (aid) panel.select(aid);
  const place = !pinning && get().place;           // ссылка ради PIN — к месту не уводит: поле осталось бы скрытым
  if (place) {
    const { active } = tabsOf(place.aid, place.pid);
    const tail = place.view !== 'chat' ? `?tab=${place.view}` : active ? `/${active}` : '';
    redirect(`code/${place.aid}/${place.pid}${tail}`);
    return;
  }
  closeProject();
  frame(null);
  ui.body.replaceChildren();
  const items = await panel.agents();
  if (mine !== gen || none) return;
  if (items && !items.length) {
    empty();
    return;
  }
  ui.body.replaceChildren(el('p', { id: 'code-pick', class: 'muted code-pick-note' }, PICK));
  panelOpen(true);
}

/** Экран новой вкладки: создание чата и сессии без открытых вкладок во всю рабочую область. */
function sessions(mine, p, status) {
  const picker = el('section', { id: 'code-tab-menu', class: 'code-session-picker', 'aria-label': tr("Новая вкладка") });
  p.chatBox.replaceChildren(picker);
  const listing = chatsOf(p, { reload: true, refresh: p.loaded && p.complete !== false });
  view = sessionList(picker, { aid: p.aid, pid: p.pid, items: p.loaded ? p.items : listing,
    refresh: p.loaded ? listing : null, reload: () => chatsOf(p, { reload: true }), exclude: new Set(tabsOf(p.aid, p.pid).tabs),
    picked: (chat, row) => { if (row) p.info.set(chat, row); toChat(p, chat); },
    contentSearch: !!p.chatSearch,
    starts: !p.readonly, readonly: !!p.readonly,
    worktrees: !!p.worktrees, chatManage: !!p.chatManage, agent: p,
    worktreeOpened: async () => { lists.delete(String(p.aid)); await panel.select(p.aid); },
    created: (chat, engine) => created(p, chat, engine), claude: p.claude, codex: !!p.codex, opencode: !!p.opencode,
    deepseek: !!p.deepseek, antigravity: !!p.antigravity, pi: !!p.pi,
    install: p.softwareVersions ? () => panel.programs(Number(p.aid)) : null,
    failed: (err) => {
      if (mine !== gen) return;
      failed(err, p.aid, status);
      if (transientFailure(err)) p.listingNotice = status.textContent;
    } });
  const scroller = host.closest('#view');
  if (scroller) scroller.scrollTop = 0;
  if (wantSearch) picker.querySelector('#code-chat-search')?.focus();
  wantSearch = false;
}

/** «Запустить в отдельной копии»: git worktree из HEAD (`worktree_create`), в нём новый чат того же помощника, туда —
 * текст задания (`copyStart`, только память страницы). Имя копии — `task-` и время в base36 (шаблон имени моста). */
async function separateCopy(p, engine, text) {
  const copy = await api('POST', `${base(p.aid, p.pid)}/worktrees`, { name: `task-${Date.now().toString(36)}` });
  if (!/^[0-9a-f]{16}$/.test(copy?.pid || '')) throw new Error(tr("Рабочая копия не открылась"));
  const { chat } = await api('POST', `${base(p.aid, copy.pid)}/chats${engine === 'claude' ? '' : `?engine=${engine}`}`);
  lists.delete(String(p.aid));
  await panel?.select(p.aid);
  copyStart = { aid: p.aid, pid: copy.pid, chat, text };
  freshChat = chat;
  location.replace(`#/code/${p.aid}/${copy.pid}/${chat}`);
}

/** «Проверить другим помощником»: новый чат помощника `engine` в том же проекте, в поле — `text` и навык `skill`
 * (`copyStart`, только память страницы); отправляет человек. */
async function verifyWith(p, engine, text, skill, current) {
  if (!current() || !p.canStart) return;
  const { chat } = await api('POST', `${base(p.aid, p.pid)}/chats${engine === 'claude' ? '' : `?engine=${engine}`}`);
  p.listing = null;
  if (!current() || !p.canStart) return;
  copyStart = { aid: p.aid, pid: p.pid, chat, text, skill };
  created(p, chat, engine);
}

async function chat(mine, p, id, agent, section, status) {
  const gitAction = p.gitAction?.chat === id ? p.gitAction.prompt : null;
  p.gitAction = null;
  const start = copyStart?.pid === p.pid && copyStart.chat === id ? copyStart : null;
  const startText = start ? start.text : null;
  const startSkill = start?.skill || null;
  if (start) copyStart = null;
  let name;
  let row;
  let chatView;
  const listing = chatsOf(p);
  const cached = p.info.get(id);
  try {
    if (cached) await api('GET', `${base(p.aid)}/access?project=${p.pid}`);
    if (mine !== gen) return;
    [name, row, { chatView }] = await Promise.all([projectName(p),
      cached || listing.then((items) => items.find((c) => c.chat === id) || p.info.get(id) || null),
      lazy(() => import('./code-chat.js'), tr("Чат не загрузился"))]);
  } catch (err) {
    if (mine === gen) {
      failed(err, p.aid, status);
      if (err.code === 'offline' || transientFailure(err)) retryChat(status);
    }
    return;
  }
  if (mine !== gen) return;
  if (!row && p.complete === false) {
    failed({ message: tr("Не удалось проверить движок сессии.") }, p.aid, status);
    retryChat(status);
    return;
  }
  ui.statusBox.replaceChildren();            // у чата своя строка #code-status
  const fresh = freshChat === id;
  freshChat = null;                          // дальше «новый» — только по пустой истории (loadHistory)
  view = chatView(section, { aid: p.aid, pid: p.pid, chat: id, agent,
    project: name ? { pid: p.pid, name, ...(p.dir ? { dir: p.dir } : {}) } : null,
    origin: row ? row.origin : 'studio', fresh, engine: row?.engine || 'claude', title: row?.title, readonly: !!p.readonly,
    sharedProject: !!p.memberCount,
    git: p.repo, gitAction, startText, startSkill,
    verifyWith: p.readonly ? null : (engine, text, skill) =>
      verifyWith(p, engine, text, skill, () => proj === p && mine === gen),
    separateCopy: p.worktrees && !p.readonly ? (text) => separateCopy(p, row?.engine || 'claude', text) : null,
    onReady: () => {
      if (mine !== gen || proj !== p) return;
      p.bar?.restoreFocus(id);
      ensurePoll();
    },
    verify: cached ? listing.then(() => {
      const current = p.info.get(id);
      if (current && (current.engine || 'claude') !== (row?.engine || 'claude')) {
        if (mine === gen) {
          view?.unmount(); view = null;
          section.replaceChildren(); delete section.dataset.loaded;
          chat(mine, p, id, agent, section, status);
        }
        throw new DOMException(tr("Сведения о сессии изменились"), 'AbortError');
      }
    }, (err) => {
      // Проверка доступа уже прошла. История проверит доступ снова, а каталог сверит фоновый опрос.
      if (err.code !== 'offline' && !transientFailure(err)) throw err;
    }) : null,
    taskDone: () => { if (!p.phone) p.repo.refresh(true, true); panel.updateSummary(p.aid, p.pid); },
    forked: (data) => {
      p.info.set(data.chat, { chat: data.chat, engine: data.engine, origin: 'studio' });
      p.listing = null;
      toChat(p, data.chat);
    },
    closed: () => failed({ code: 'closed' }, p.aid, null),
    gone: () => closeTab(p, id),
    renamed: (title) => {
      p.info.set(id, { ...(p.info.get(id) || { chat: id }), title });
      if (proj === p) paintTabs();
      chatsOf(p, { reload: true }).catch(() => {});
    },
    openFile: (path) => {
      wantFile = path;
      ctx.navigate(`code/${p.aid}/${p.pid}?tab=files`);
    } });
}

function retryChat(status) {
  status.dataset.retryChat = '1';
  const retry = el('button', { type: 'button', class: 'btn btn-sm' }, tr("Повторить"));
  retry.addEventListener('click', () => {
    if (proj) proj.listing = null;
    render();
  });
  status.append(' ', retry);
}

async function files(mine, p, path, status) {
  let name, agent;
  let filesView;
  try {
    [name, agent, { filesView }] = await Promise.all([projectName(p), agentOf(p.aid),
      lazy(() => import('./code-files.js'), tr("Файлы не загрузились"))]);
  } catch (err) {
    if (mine === gen) failed(err, p.aid, status);
    return;
  }
  if (mine !== gen || proj !== p) return;
  const refuse = (err, box, file = null) => {
    if (proj === p) failed(err, p.aid, box, file);
  };
  if (p.virtual) {
    const show = el('button', { type: 'button', class: 'btn' }, tr("Выбрать подключённую папку"));
    show.addEventListener('click', () => panelOpen(true));
    p.filesBox.replaceChildren(el('p', {}, tr("Это встроенный чат для управления телефоном. Для работы с файлами выберите проект папки или нажмите «Новый проект».")), show);
    return;
  }
  if (!p.files) p.files = filesView(p.filesBox, { aid: p.aid, pid: p.pid, name: name || '', failed: refuse, path,
    workspaceKey: `agent/${me.id}/${p.aid}/${p.pid}`,
    git: p.repo, operations: agent?.file_operations === true && !p.readonly, readonly: !!p.readonly || (p.phone && !p.edit),
    phone: p.phone,
    upload: agent?.file_upload === true && !p.readonly && (!p.phone || p.upload), search: agent?.file_search === true });
  else if (path !== null) p.files.open(path);
}

function gitControls(p) {
  const { active } = tabsOf(p.aid, p.pid);
  const busy = p.info.get(active)?.running || p.info.get(active)?.asking;
  const known = !active || p.info.has(active);
  return { enabled: p.canStart && !p.readonly && known && !busy && !p.gitStarting,
    message: p.gitStarting ? tr("Подготавливаю действие Git…")
      : !known ? tr("Обновите список, чтобы проверить выбранную сессию")
      : busy ? tr("Дождитесь завершения задания в выбранном чате") : '' };
}

async function openGitPopup(trigger) {
  const p = proj;
  if (!p || p.gitActions) return;
  let hasGit = false;
  const status = el('p', { id: 'code-git-action-error', class: 'error', 'aria-live': 'polite' });
  const hint = el('p', { class: 'muted small code-git-hint', 'aria-live': 'polite' });
  const buttons = (p.readonly ? [] : GIT_ACTIONS).map(({ id, label, prompt }) => {
    const button = el('button', { type: 'button', id: `code-git-${id}`, class: 'btn', disabled: true }, label);
    button.addEventListener('click', () => {
      if (!hasGit || !gitControls(p).enabled) return;
      if (p.files?.dirty()) {
        const mine = gen;
        p.gitActions.unmount();
        p.files.leave(() => {
          if (proj !== p || mine !== gen) return;
          openGitPopup(trigger);
          runGitAction(p, prompt);
        });
      } else runGitAction(p, prompt);
    });
    return button;
  });
  const actions = el('div', { class: 'code-git-actions', role: 'group', 'aria-label': tr("Действия Git в чате проекта") }, ...buttons);
  const progress = el('p', { class: 'muted small', role: 'status' }, tr("Загружаю…"));
  const content = el('div', {}, progress);
  let mounted;
  const popup = openProjectPopup(ui.root, trigger, { title: 'Git', closeInHeading: true,
    body: buttons.length ? [actions, hint, status, content] : [content], onClose() {
      unsubscribe();
      mounted?.unmount();
      p.gitActions = null;
    } });
  function controls() {
    const allowed = gitControls(p);
    for (const button of buttons) button.disabled = !hasGit || !allowed.enabled;
    hint.textContent = allowed.message || '';
    hint.hidden = !hint.textContent;
  }
  const unsubscribe = p.repo.subscribe(({ data }) => {
    hasGit = !!data;
    controls();
  });
  p.gitActions = { controls, unmount: popup.close, status };
  p.repo.refresh(true);
  if (buttons.length) chatsOf(p, { reload: true }).catch((err) => { if (popup.isOpen()) failed(err, p.aid, status); });
  try {
    const { gitView } = await lazy(() => import('./code-files.js'), tr("Не удалось загрузить Git"));
    if (!popup.isOpen() || proj !== p) return;
    mounted = mountGitView(gitView, p, content, shownKey === 'git' ? 'code-git-popup-content' : 'code-git', popup.close);
    if (!popup.isOpen()) mounted.unmount();
  } catch (err) {
    if (popup.isOpen()) progress.textContent = words(err);
  }
}

async function runGitAction(p, prompt) {
  if (!gitControls(p).enabled || !p.gitActions) return;
  const popup = p.gitActions;
  const mine = gen;
  const current = () => proj === p && mine === gen && p.gitActions === popup;
  p.gitStarting = true;
  popup.controls();
  popup.status.textContent = '';
  try {
    await chatsOf(p, { reload: true });
    if (!current() || !p.canStart) return;
    const { active } = tabsOf(p.aid, p.pid);
    const row = p.info.get(active);
    if (row?.running || row?.asking) return;
    if (active) {
      p.gitAction = { chat: active, prompt };
      popup.unmount();
      if (shownKey === 'chat' && shownChat === active) render();
      else toChat(p, active);
    } else {
      const engine = engineOrder(me.code_defaults).find((name) => p[name]);
      if (!engine) {
        popup.unmount();
        await panel.programs(Number(p.aid));
        return;
      }
      const suffix = engine === 'claude' ? '' : `?engine=${engine}`;
      const { chat } = await api('POST', `${base(p.aid, p.pid)}/chats${suffix}`);
      p.listing = null;
      if (!current() || !p.canStart) return;
      p.gitAction = { chat, prompt };
      popup.unmount();
      created(p, chat, engine);
    }
  } catch (err) {
    if (current()) failed(err, p.aid, popup.status);
  } finally {
    p.gitStarting = false;
    if (proj === p) p.gitActions?.controls();
  }
}

function mountGitView(gitView, p, host, id, close = () => {}) {
  return gitView(host, { id, git: p.repo,
    compare: (path) => api('POST', `${base(p.aid, p.pid)}/git/compare`, { path }),
    openFile(path) {
      close();
      if (shownKey === 'files') {
        if (p.files) p.files.leave(() => p.files.open(path));
        else files(gen, p, path, shownStatus);
        return;
      }
      wantFile = path;
      ctx.navigate(`code/${p.aid}/${p.pid}?tab=files`);
    },
    failed: (err, box) => {
      if (proj === p) failed(err, p.aid, box);
    } });
}

async function git(p) {
  try {
    const { gitView } = await lazy(() => import('./code-files.js'), tr("Не удалось загрузить Git"));
    if (proj !== p || shownKey !== 'git') return;
    if (p.git) p.git.unmount();
    p.git = mountGitView(gitView, p, p.gitBox, 'code-git');
  } catch (err) {
    if (proj === p) failed({ message: err?.code === 'updated' ? err.message
      : tr("Не удалось загрузить Git. Проверьте связь и обновите страницу.") }, p.aid, shownStatus);
  }
}

async function project(mine, aid, pid, id, key, path, status) {
  const p = proj;
  const section = id ? el('section', { id: 'code-chat', class: 'code-chat', 'data-chat': id }) : null;
  if (key === 'chat') p.chatBox.replaceChildren(...(section ? [section] : []));
  const agent = await agentOf(aid);
  if (mine !== gen) return;
  p.claude = agent?.claude_installed !== false;
  p.phone = agent?.platform === 'android';
  p.softwareVersions = !!agent?.software_versions;
  p.codex = agent?.codex || null;
  p.chatSearch = !!agent?.chat_search;
  p.worktrees = !!agent?.worktrees;
  p.chatManage = !!agent?.chat_manage;       // участнику сервер отдаёт false: переименовать и удалить — владелец
  p.opencode = agent?.opencode || null;
  p.deepseek = agent?.deepseek || null;
  p.antigravity = agent?.antigravity?.models?.length ? agent.antigravity : null;
  p.pi = agent?.pi || null;
  p.studio = agent?.studio || null;
  p.offline = !!agent && !agent.online;
  p.canStart = false;
  if (agent && id) {
    // чат на экране — его вкладка активна (нет её — добавляется: push, «В работе», выбор в «+»), проект и вид — его
    const { tabs, active } = tabsOf(aid, pid);
    const place = get().place;
    if (!tabs.includes(id) || active !== id || !place || place.aid !== Number(aid) || place.pid !== pid
      || place.view !== 'chat') act('open', { aid: Number(aid), pid, chat: id });
  } else if (agent) remember(aid, pid, key);
  if (!usable(agent, status)) {
    blocked = String(aid);
    paintTabs();
    return;
  }
  const open = await panel.ready(aid);      // панель открывает этот компьютер — запросы моста после неё
  if (mine !== gen) return;
  if (!open) {
    failed({ code: 'closed' }, aid, status);
    return;
  }
  p.canStart = true;
  if (!p.phone) p.repo.refresh(key === 'git');
  ensurePoll();
  if (agent.shared) {                       // роль участника (наблюдатель) — до показа «Нового чата»
    await projectName(p).catch(() => null);
    if (mine !== gen) return;
  }
  if (id) chat(mine, p, id, agent, section, status);
  else if (key === 'files') files(mine, p, path, status);
  else if (key === 'git' && !p.phone) git(p);
  else sessions(mine, p, status);
  if (key !== 'chat') chatsOf(p, { reload: key === 'git' }).catch(() => {}); // Git также сверяет занятость выбранного чата.
}

function render() {
  const mine = ++gen;
  closeProjectPopup(ui.root);
  if (view) view.unmount();
  view = null;
  shownHash = location.hash;
  shownState = history.state;
  const journal = ctx.query && ctx.query.get('journal');
  const path = wantFile ?? (journal === 'findings' ? 'FINDINGS.md' : journal === 'ideas' ? 'IDEAS.md' : null);
  wantFile = null;
  if (none) return;
  const parts = ctx.id ? ctx.id.split('/') : [];
  const [aid, pid, id] = parts;
  const ok = parts.length <= 3 && (!aid || AID_RE.test(aid)) && (!pid || PID_RE.test(pid)) && (!id || CHAT_RE.test(id));
  if (!ok) {
    redirect('code');
    return;
  }
  // запомненный адрес живёт, пока на нём остаются: ушли куда-то ещё — забыт
  if (returnTo && returnTo.hash !== location.hash) returnTo = null;
  const status = el('p', { id: 'code-status', class: 'error', 'aria-live': 'polite' });
  ui.statusBox.replaceChildren(status);
  shownStatus = status;
  shownChat = null;
  shownKey = null;
  blocked = null;
  if (!pid) {
    lobby(mine, aid);
    return;
  }
  const tab = ctx.query && ctx.query.get('tab');
  const key = !id && (tab === 'files' || tab === 'git') ? tab : 'chat';
  if (!id && key === 'chat' && tab !== 'new') {
    const { active } = tabsOf(aid, pid);
    const place = get().place;
    const seen = place && place.aid === Number(aid) && place.pid === pid && place.view !== 'chat' ? place.view : null;
    if (active) {                            // у проекта есть вкладки: активная (или вид, что смотрели у него)
      redirect(`code/${aid}/${pid}${seen ? `?tab=${seen}` : `/${active}`}`);
      return;
    }
  }
  panelOpen(false);                          // проект открыт — панели на телефоне незачем (отказ closed откроет снова)
  enter(aid, pid);
  shownChat = id || null;
  shownKey = key;
  frame(key);
  paintTabs();
  project(mine, aid, pid, id, key, key === 'files' ? path : null, status);
}

export function mount(node, context) {
  host = node;
  ctx = context;
  none = false;
  for (const key of Object.keys(draftStore(AGENT_DRAFTS).saved())) draftKeys.add(key);
  acted = Date.now();                     // вход в раздел — действие владельца
  const mine = ++gen;
  layout();
  const agents = () => api('GET', '/api/agents');
  const initialAgents = refreshModels
    ? api('GET', '/api/agents?refresh=true', undefined, { signal: AbortSignal.timeout(10000) }).catch((err) => {
      if (err.code === 'network' || err.name === 'TimeoutError' || err.status >= 500) return agents();
      throw err;
    }) : agents();
  refreshModels = false;
  initialAgents.catch(() => {});
  load().catch((err) => { refreshAfterFailure(err); }).then(() => {
    if (mine !== gen || !host) return;
    const ws = get();
    const [aid, pid] = ctx.id ? ctx.id.split('/') : [];
    const pinFor = ctx.query && ctx.query.get('pin');
    const first = [pinFor, pid ? null : aid, ws.panel, aid, ws.place && ws.place.aid].map(Number)
      .find((n) => Number.isInteger(n) && n > 0);
    panel = panelView(ui.root, { selected: first ?? null, opened, initialAgents,
      agentsChanged(items) {
        if (!proj) return;
        const agent = items.find(row => row.id === Number(proj.aid));
        proj.antigravity = agent?.antigravity?.models?.length ? agent.antigravity : null;
        view?.antigravityChanged?.(!!proj.antigravity);
      },
      chose: () => panelOpen(false), list: projectsOf, openJournal: (path) => { const files = proj?.files; files?.leave(() => files.open(path)); } });
    ui.root.prepend(ui.root.querySelector('#code-panel'));
    const shown = panel;
    panel.agents().then((items) => {
      if (panel === shown && items && !items.length && !none) empty();
    });
    subscribe(() => { paintTabs(); paintProjectPin(); });
    render();
  });
}

export function update(context) {
  ctx = context;
  if (panel) render();
}

export function unmount() {
  gen += 1;
  if (view) view.unmount();
  view = null;
  closeProject();
  if (panel) panel.unmount();
  panel = null;
  stopPoll();
  document.removeEventListener('keydown', onKey);
  document.removeEventListener('visibilitychange', onVisibility);
  reset();
  lists.clear();
  shownChat = null;
  shownKey = null;
  shownStatus = null;
  shownHash = null;
  wantFile = null;
  wantSearch = false;
  returnTo = null;
  none = false;
  host = null;
  ctx = null;
  ui = null;
}
