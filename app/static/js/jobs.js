import { message, tr } from './i18n.js';
/* «В работе» (спека 2026-10-21-studio-jobs-panel): значок, опрос GET /api/jobs и панель.
 *
 * Значок #jobs (полоса слева, на телефоне — вверху справа у темы): число идущих (`data-running`) и
 * точка, если есть готовые позже отметки просмотра (`data-new`). Отметка — время сервера `now` того
 * опроса, при котором панель открыли (localStorage `studio-jobs-seen`, удобство устройства, как тема:
 * пропала — новыми считаются все готовые за час). Панель — <dialog>: «Идёт» и «Готово» за час или с прошлого
 * просмотра (до суток), у
 * строки — «Открыть» (адрес раздела с ?id=, chat/<id>), у идущих и ждущих — ещё «Отменить» (адрес
 * отмены раздела из ответа, `cancel`; удаления в панели нет). Открытая
 * панель на опросе строки не пересобирает: сопоставляет по id (fill), фокус и нажатие не теряются.
 *
 * Опрос: раз в JOBS_POLL_MS, пока что-то идёт или открыта панель, иначе раз в IDLE_POLL_MS и при
 * возвращении на экран; первый и при открытии панели — без since (всё окно готового: удалённое уходит), дальше
 * since — `now` прошлого ответа. Повторённое задание (тот же id) — новый итог: строка заменяется (`take`).
 * У запроса срок POLL_TIMEOUT_MS: зависший fetch не держит следующие опросы.
 * Скрытая страница опрашивает, только если включены уведомления и что-то идёт. Запертая сессия: api() ждёт отпирания —
 * опрос стоит (отметку «на экране» он не ставит: она — только POST /api/lock/alive). Раздел, запустивший
 * задание, зовёт kick() — опрос сразу. Текст сервера — только textContent.
 *
 * Уведомления (по желанию, «Настройки» → «Уведомления»; флаг устройства localStorage `studio-notify`, как
 * тема): только ServiceWorkerRegistration.showNotification, только пока страница скрыта, только о
 * ставшем готовым за жизнь этой страницы (не о пришедшем первым опросом). Если у сессии есть подписка
 * push, уведомляет сервер — локальный опрос не дублирует его. Нажатие ведёт sw.js: адрес записи попадает
 * в URL окна до возврата фокуса; запасной postMessage({ jobs: href }) проверяет HREF. */
import { activeSessions, claimActiveSessions } from './refresh.js';
import { api } from './api.js';
import { svg } from './icons.js';
import { timeOnly, transferText } from './time.js';
import { button, el, openDialog, withCard, words } from './ui.js';
import { allCodeActivity, codeActivityState, codeActivityLabel, codeActivityEngine, refreshCodeActivity } from './code-activity.js';
import { jobSignal } from './sound.js';
import { NAVIGATION } from './sections-meta.js';

export const JOBS_POLL_MS = 5000;
const IDLE_POLL_MS = 30000;
const POLL_TIMEOUT_MS = 20000;   // срок одного опроса
const RECENT_SEC = 3600;
const SEEN_KEY = 'studio-jobs-seen';
const NOTIFY_KEY = 'studio-notify';
const BADGE = 'studio-badge';    // кэш числа значка — то же имя в sw.js
/** Слова уведомления раздела: готово, не получилось. Без промпта, текста и имён — их видно на запертом экране. */
const NOTICES = {
  media: [tr("обработка завершена"), tr("обработка не удалась")],
  photo: [tr("картинка готова"), tr("картинка не получилась")],
  video: [tr("ролик готов"), tr("ролик не получился")],
  transcribe: [tr("расшифровка готова"), tr("расшифровка не получилась")],
  ocr: [tr("распознавание готово"), tr("распознавание не получилось")],
  translate: [tr("перевод готов"), tr("перевод не получился")],
  speech: [tr("озвучка готова"), tr("озвучка не получилась")],
  chat: [tr("ответ готов"), tr("ответ не получился")],
  description: [tr("описание фото готово"), tr("описание фото не получилось")],   // строки «Фото» с `kind` (jobs.py)
  translation: [tr("перевод промпта готов"), tr("перевод промпта не получился")],
};
/** Адрес записи из ответа или от service worker (и строки «Поиска»): иное не открывается. Push Claude Code
 * (bridge.py) ведёт в чат: code/<agent_id>/<pid>/<chat>; описание и перевод промпта — раздел «Фото» без id. */
export const HREF = /^(?:(?:photo|video|transcribe|ocr|translate|speech)\?id=[\w-]+|media\/(?:download|edit)\?id=[0-9a-f]{32}|photo|chat\/[\w-]+|chat\?new=1&work=1(?:&item=[0-9a-f]{32})?|code\/\d+\/[0-9a-f]{16}\/[0-9a-f-]{36})$/;
/** Адрес отмены из ответа (jobs.py CANCEL): иное не отправляется. */
const CANCEL = /^\/api\/(?:(?:images|videos|transcripts|ocr|translate|speeches|speeches\/chats)\/[\w-]+\/cancel|media-workbench\/jobs\/[0-9a-f]{32}|chats\/[\w-]+\/stop)$/;
let badge = null;
let count;
let dot;
let panel;
let runningList;
let finishedList;
let go = null;               // navigate оболочки
let waiting = [];
let running = [];
let finished = [];           // готовые за час, новые сверху
let since = null;            // now прошлого ответа сервера
let gotAt = 0;               // Date.now() того ответа: идущим время — от часов сервера
let first = true;            // первый ответ: готовое до открытия страницы, не «стало готовым»
let inflight = false;
let again = false;
let visibilityRevision = 0;  // ответ, начатый до блокировки разделов, может содержать закрытые строки
let timer = null;
let ticker = null;
let shownMark = 0;           // отметка до открытия панели: по ней выделены новые строки
let finishedTitle;
let sinceVisit = false;
let badgeShown = null;       // число, поставленное на значок приложения

function readSeen() {
  try {
    return Number(localStorage.getItem(SEEN_KEY)) || 0;
  } catch {
    return 0;
  }
}

function writeSeen(value) {
  try {
    localStorage.setItem(SEEN_KEY, String(value));
  } catch {
    // хранилище закрыто — новыми останутся все готовые за час
  }
}

function clock(sec) {
  const s = Math.max(0, Math.floor(sec));
  const h = Math.floor(s / 3600);
  const mm = Math.floor((s % 3600) / 60);
  const ss = String(s % 60).padStart(2, '0');
  return h ? `${h}:${String(mm).padStart(2, '0')}:${ss}` : `${mm}:${ss}`;
}

function serverNow() {
  return since === null ? Date.now() / 1000 : since + (Date.now() - gotAt) / 1000;
}

function icon(section) {
  const box = el('span', { class: 'jobs-ico', 'aria-hidden': 'true' });
  box.innerHTML = svg(section);   // константы icons.js: значок раздела — тот же, что на рельсе
  return box;
}

/** Заголовок строки: слова сервера (jobs.py — «Расшифровка «имя»», «Ролик · 5 с») — через словарь, имя внутри — как
 * есть; название сессии «Агентов» — пользовательский текст, не переводится. */
function titleText(item) {
  return item.section === 'code' ? item.title : message(item.title);
}

function detailText(item) {
  if (item.state === 'waiting') return clock(serverNow() - item.started);
  if (item.section === 'code') {
    const remaining = item.queue_paused && Number.isFinite(item.queue_until)
      ? clock(Math.max(0, (item.queue_until - Date.now()) / 1000)) : '';
    return [codeActivityEngine(item), codeActivityLabel(item),
      item.queue_paused && item.queue_count ? tr("В очереди: {0}", item.queue_count) : '', remaining].filter(Boolean).join(' · ');
  }
  if (item.transfer) return `${transferText(item.transfer)} · ${clock(serverNow() - item.started)}`;
  const when = item.finished === null
    ? [withCard(message(item.detail), item.card), item.progress ? `${item.progress}%` : '', clock(serverNow() - item.started)]
    : [message(item.detail), timeOnly(item.finished), item.expires ? tr("До {0}", new Date(item.expires * 1000).toLocaleString()) : ""];
  return when.filter(Boolean).join(' · ');
}

/** Раз в секунду — только время идущих: строки целиком не пересобираются (нажатие не промахнётся). */
function tick() {
  for (const item of running) {
    const node = runningList.querySelector(`.jobs-row[data-id="${CSS.escape(item.id)}"] .jobs-detail`);
    if (node) node.textContent = detailText(item);
  }
}

/** «Отменить» идущей или ждущей строки — обычный адрес отмены её раздела (ответ сервера `cancel`):
 * закрытый раздел отвечает 423, как любой его запрос. Отказ — словами в строке до следующего опроса. */
function cancelButton(item) {
  if (typeof item.cancel !== 'string' || !CANCEL.test(item.cancel)) return null;
  const stop = el('button', { type: 'button', class: 'btn btn-sm jobs-cancel', 'aria-label': tr("Отменить: {0}", titleText(item)) },
    tr("Отменить"));
  stop.addEventListener('click', async () => {
    stop.disabled = true;
    try {
      await api(item.section === 'media' ? 'DELETE' : 'POST', item.cancel);
    } catch (err) {
      const detail = stop.closest('.jobs-row')?.querySelector('.jobs-detail');
      if (detail) {
        detail.textContent = words(err);
        detail.classList.add('error');
      }
      stop.disabled = false;
    }
    poll();
  });
  return stop;
}

function row(item, fresh) {
  const open = el('button', { type: 'button', class: 'btn btn-sm jobs-open', 'aria-label': tr("Открыть: {0}", titleText(item)) },
    tr("Открыть"));
  open.addEventListener('click', () => openHref(item.href));
  return el('li', { class: `jobs-row${fresh ? ' new' : ''}`, 'data-id': item.id, 'data-section': item.section,
    'data-state': item.state }, icon(item.section),
  el('div', { class: 'jobs-text' }, el('b', { class: 'jobs-title', title: titleText(item) }, titleText(item)),
    el('span', { class: `jobs-detail${item.state === 'error' ? ' error' : ''}` }, detailText(item))),
  el('div', { class: 'jobs-acts' }, item.finished === null ? cancelButton(item) : null, open));
}

/** Строка того же id — тот же узел: меняются только слова и состояние. */
function refresh(node, item) {
  node.dataset.state = item.state;
  node.querySelector('.jobs-title').textContent = titleText(item);
  node.querySelector('.jobs-title').title = titleText(item);
  node.querySelector('.jobs-open').setAttribute('aria-label', tr("Открыть: {0}", titleText(item)));
  const detail = node.querySelector('.jobs-detail');
  detail.textContent = detailText(item);
  detail.classList.toggle('error', item.state === 'error');
}

/** Список по id: ушедшие строки убираются, новые встают на место, прежние не пересоздаются и без нужды
 * не двигаются — фокус на «Открыть» и нажатие во время опроса не теряются. */
function fill(list, items, fresh, empty) {
  if (!items.length) {
    if (!list.querySelector('.jobs-empty')) list.replaceChildren(el('li', { class: 'muted small jobs-empty' }, empty));
    return;
  }
  const ids = new Set(items.map((i) => i.id));
  const old = new Map();
  for (const node of [...list.children]) {
    if (node.classList.contains('jobs-row') && ids.has(node.dataset.id)) old.set(node.dataset.id, node);
    else node.remove();
  }
  let at = list.firstChild;
  for (const item of items) {
    let node = old.get(item.id);
    if (node) refresh(node, item);
    else node = row(item, fresh(item));
    if (node === at) at = at.nextSibling;
    else list.insertBefore(node, at);
  }
}

async function chooseSessions() {
  const list = el('div', {});
  const status = el('p', { role: 'status' }, tr("Загрузка…"));
  const all = button(tr("Выбрать все"), { class: 'btn', disabled: true });
  const take = button(tr("Продолжить здесь"), { class: 'btn btn-accent', disabled: true });
  const dialog = openDialog(document.body, { id: 'jobs-claim-dialog', lockSection: 'code', title: tr("Продолжить здесь"), body: [list, status], actions: [all, take] });
  try {
    const items = await activeSessions();
    if (!dialog.open) return;
    const boxes = items.map(item => {
      const box = el('input', { type: 'checkbox', value: item.chat, 'data-agent': item.aid });
      list.append(el('label', { class: 'check' }, box, item.title || item.chat));
      return box;
    });
    const sync = () => { take.disabled = !boxes.some(box => box.checked); };
    list.addEventListener('change', sync);
    all.disabled = !items.length;
    all.onclick = () => { boxes.forEach(box => { box.checked = true; }); sync(); };
    status.textContent = tr("Активных сессий: {0}", items.length);
    take.onclick = async () => {
      const chosen = items.filter((_, n) => boxes[n].checked);
      take.disabled = all.disabled = true;
      for (const box of boxes) box.disabled = true;
      try {
        const failed = await claimActiveSessions(chosen);
        status.textContent = tr("Перенесено: {0} из {1}", chosen.length - failed, chosen.length);
        document.dispatchEvent(new Event('studio-session-claimed'));
      } catch (err) {
        status.textContent = words(err);
        all.disabled = false;
        for (const box of boxes) box.disabled = false;
        sync();
      }
    };
  } catch (err) { status.textContent = words(err); }
}

function renderPanel() {
  const n = allCodeActivity().filter(item => item.running || item.asking).length;
  const claim = document.getElementById('jobs-claim');
  claim.textContent = tr("Продолжить здесь ({0})", n);
  claim.hidden = !n;
  for (const kind of ['running', 'asking', 'unread']) {
    const group = document.getElementById(`jobs-code-${kind}`);
    const items = allCodeActivity().filter((item) => codeActivityState(item) === kind).map((item) => ({
      ...item, id: `code-${item.aid}-${item.chat}`, section: 'code', state: kind, title: item.title || tr("Сессия"),
      href: `code/${item.aid}/${item.project}/${item.chat}`,
    }));
    if (kind === 'asking') {
      for (const item of waiting) {
        if (!items.some(other => other.href === item.href)) {
          items.push({ ...item, title: item.title || tr("Сессия"), state: 'waiting' });
        }
      }
    }
    group.hidden = !items.length;
    fill(group.querySelector('ul'), items, () => kind === 'unread', '');
  }
  fill(runningList, running, () => false, tr("Сейчас ничего не идёт"));
  finishedTitle.textContent = sinceVisit ? tr("Готово с прошлого просмотра") : tr("Готово за час");
  fill(finishedList, finished, (i) => i.finished > shownMark,
    sinceVisit ? tr("С прошлого просмотра ничего не закончилось") : tr("За час ничего не закончилось"));
}

/** Число на значке установленного приложения: непросмотренное готовое и сессии «Агентов», которые ждут действия или
 * не прочитаны; открытие панели снимает готовое. То же число — в кэш BADGE: push закрытой студии прибавит к нему
 * (sw.js raiseBadge). Нет API значка (Firefox, Safari без установки) — ничего. До первого опроса не трогается. */
function appBadge(n) {
  if (n === badgeShown || typeof navigator.setAppBadge !== 'function') return;
  badgeShown = n;
  (n ? navigator.setAppBadge(n) : navigator.clearAppBadge()).catch(() => {});
  if ('caches' in window) caches.open(BADGE).then((c) => c.put('/badge', new Response(String(n)))).catch(() => {});
}

function paint() {
  const agents = allCodeActivity();
  const fresh = waiting.length > 0 || finished.some((f) => f.finished > readSeen()) || agents.some((item) => item.unread && !item.running);
  const total = running.length + agents.filter((item) => item.running).length;
  badge.dataset.running = String(total);
  if (fresh) badge.dataset.new = '1';
  else delete badge.dataset.new;
  count.textContent = total ? String(total) : '';
  count.hidden = !total;
  dot.hidden = !fresh;
  const label = tr("В работе{0}{1}{2}", total ? `: ${total}` : '', waiting.length || agents.some((item) => codeActivityState(item) === 'asking') ? tr(", требуется ваше действие") : '', fresh ? tr(", есть готовое") : '');
  badge.setAttribute('aria-label', label);
  badge.title = label;
  if (!first) appBadge(finished.filter((f) => f.finished > readSeen()).length
    + agents.filter((item) => codeActivityState(item) !== 'running').length);
  const bySection = new Map();
  for (const item of running) bySection.set(item.section, (bySection.get(item.section) || 0) + 1);
  bySection.set('code', agents.filter((item) => item.running).length);
  const navCounts = new Map(NAVIGATION.map(({ id, sections }) =>
    [id, sections.reduce((sum, section) => sum + (bySection.get(section.id) || 0), 0)]));
  const navNames = new Map(NAVIGATION.map(({ id, name }) => [id, name]));
  for (const link of document.querySelectorAll('#rail .tab[data-section], #mobile-section-links a[data-section]')) {
    const mark = link.querySelector('.section-running-count');
    if (!mark) continue;                 // рельс «Агентов» обновляет code-activity.js, включая входящие
    const total = navCounts.get(link.dataset.section) || 0;
    mark.hidden = !total;
    mark.textContent = total ? String(total) : '';
    link.setAttribute('aria-label', navNames.get(link.dataset.section) + (total ? tr(" · в работе: {0}", total) : ''));
  }
  const moreCount = document.getElementById('mobile-running-count');
  if (moreCount) {
    const extra = [...document.querySelectorAll('#rail .tab.mobile-secondary')]
      .reduce((sum, link) => sum + (navCounts.get(link.dataset.section) || 0), 0);
    moreCount.hidden = !extra;
    moreCount.textContent = extra ? String(extra) : '';
    const name = document.getElementById('mobile-more-label').textContent;
    moreCount.closest('button').setAttribute('aria-label', (name === tr("Ещё") ? tr("Ещё · все разделы") : name)
      + (extra ? tr(" · в работе: {0}", extra) : ''));
  }
  if (panel.open) renderPanel();
}

/** Ответ опроса. Тот же id с более поздним `finished` — новый итог повторённого задания (скан, перевод, озвучка
 * заново): заменяет прежний и уведомляет; id, снова идущий, из «Готово за час» уходит. `full` — ответ без since
 * (открытие панели): список готового — целиком серверный, удалённые в разделе записи уходят. */
function take(out, full = false) {
  const known = new Map(finished.map((f) => [f.id, f.finished]));
  const fresh = out.finished.filter((f) => !known.has(f.id) || f.finished > known.get(f.id));
  if (!first && !out.push) for (const item of fresh) notify(item);
  if (!first && fresh.length) jobSignal(fresh);
  first = false;
  const floor = out.window_start ?? out.now - RECENT_SEC;
  sinceVisit = floor < out.now - RECENT_SEC;
  const taken = new Set(out.running.map((r) => r.id));       // идёт снова — не «готово»; первая строка id — свежая
  finished = (full ? out.finished : [...fresh, ...finished])
    .filter((f) => f.finished >= floor && !taken.has(f.id) && taken.add(f.id))
    .sort((a, b) => b.finished - a.finished);
  waiting = out.waiting || [];
  running = out.running;
  since = out.now;
  gotAt = Date.now();
  if (panel.open) writeSeen(out.now);       // открытая панель — просмотр
  badge.dataset.polled = '1';               // первый ответ пришёл (по нему ждут браузерные тесты)
  paint();
}

function schedule() {
  clearTimeout(timer);
  if (document.visibilityState !== 'visible' && !(notifyEnabled() && running.length)) return;
  timer = setTimeout(poll, running.length || panel.open ? JOBS_POLL_MS : IDLE_POLL_MS);
}

/** `full` — без since: весь «Готово за час» с сервера (открытие панели). */
async function poll(full = false) {
  if (!badge) return;
  if (inflight) {
    again = again || 'poll';
    if (full) again = 'full';
    return;
  }
  clearTimeout(timer);
  inflight = true;
  again = false;
  const revision = visibilityRevision;
  const whole = full || since === null;
  let out = null;
  try {
    // срок: iOS после сна держит fetch минуту и дольше, а inflight держал бы все следующие опросы
    // visible: страница на экране — сервер не шлёт ей push и ntfy о готовом (push.screen). Скрытие бывает и уходом
    // со страницы (закрытие, перезагрузка): keepalive доносит visible=0, навигация запрос не обрывает
    // (WebKit назвал бы оборванный ошибкой страницы)
    const visible = document.visibilityState === 'visible' ? 1 : 0;
    const seen = panel.open ? shownMark : readSeen();
    const query = new URLSearchParams({ visible });
    if (!whole) query.set('since', since);
    if (seen) query.set('seen', seen);
    out = await api('GET', `/api/jobs?${query}`, undefined,
      { signal: AbortSignal.timeout(POLL_TIMEOUT_MS), keepalive: !visible });
  } catch {
    // нет связи или срок вышел — следующий опрос по расписанию
  }
  inflight = false;
  if (out && revision === visibilityRevision) take(out, whole);
  if (again) poll(again === 'full');
  else schedule();
}

/** Опрос сразу: раздел только что запустил задание. */
export function kick() {
  poll();
}

function openHref(href) {
  if (typeof href !== 'string' || !HREF.test(href)) return;
  if (panel.open) panel.close();
  if (location.hash === `#/${href}`) window.dispatchEvent(new HashChangeEvent('hashchange'));
  else go(href);
}

export function openPanel() {
  shownMark = readSeen();
  if (since !== null) writeSeen(since);
  runningList.replaceChildren();              // «новые» — по отметке этого открытия
  finishedList.replaceChildren();
  renderPanel();
  panel.showModal();
  paint();
  clearInterval(ticker);
  ticker = setInterval(tick, 1000);
  poll(true);                                 // удалённые в разделах записи уходят из «Готово за час»
  refreshCodeActivity();
}

/* ---- уведомления ------------------------------------------------------------------ */

/** Уведомления умеет браузер: только через service worker — `new Notification()` на Android запрещён
 * («Illegal constructor»), хотя 'Notification' in window там истинно. */
export function notifySupported() {
  return 'Notification' in window && 'serviceWorker' in navigator && typeof ServiceWorkerRegistration !== 'undefined'
    && 'showNotification' in ServiceWorkerRegistration.prototype;
}

/** Включены на этом устройстве: флаг studio-notify и разрешение браузера. */
export function notifyEnabled() {
  try {
    return notifySupported() && Notification.permission === 'granted' && localStorage.getItem(NOTIFY_KEY) === '1';
  } catch {
    return false;
  }
}

/** Включить (спрашивает разрешение — звать из нажатия) или выключить; true — получилось. */
export async function setNotify(on) {
  try {
    if (!on) {
      localStorage.removeItem(NOTIFY_KEY);
      return true;
    }
    // старый Safari отвечает в обратный вызов, а не обещанием
    const answer = await new Promise((resolve) => {
      const pending = Notification.requestPermission(resolve);
      if (pending) pending.then(resolve, () => resolve('denied'));
    });
    if (answer !== 'granted') return false;
    localStorage.setItem(NOTIFY_KEY, '1');
    return true;
  } catch {
    return false;
  }
}

/** Готовое за жизнь страницы, пока она скрыта: текст без содержимого, tag — id (повтор не дублирует),
 * data.href — куда вести по нажатию (sw.js). Видимой странице хватает значка; отменённое — не повод. */
async function notify(item) {
  const words = NOTICES[item.section === 'photo' && item.kind] || NOTICES[item.section];
  if (!words || item.state === 'cancelled' || document.visibilityState === 'visible' || !notifyEnabled()) return;
  try {
    const registration = await navigator.serviceWorker.ready;
    await registration.showNotification(tr("Студия: {0}", words[item.state === 'done' ? 0 : 1]),
      // renotify: повторённое задание с тем же id — новый итог, не тихая замена прежнего уведомления
      { tag: item.id, renotify: true, icon: '/static/icons/icon-192.png', data: { href: item.href } });
  } catch {
    // браузер отказал — значок всё скажет при возвращении
  }
}

/** Оболочка зовёт после профиля (app.js, рядом с setupMenu). */
export function setupJobs({ navigate }) {
  go = navigate;
  badge = document.getElementById('jobs');
  count = badge.querySelector('.jobs-count');
  dot = badge.querySelector('.jobs-dot');
  panel = document.getElementById('jobs-panel');
  runningList = document.getElementById('jobs-running');
  finishedList = document.getElementById('jobs-finished');
  finishedTitle = document.getElementById('jobs-finished-title');
  badge.addEventListener('click', openPanel);
  document.getElementById('jobs-claim').onclick = chooseSessions;
  document.getElementById('jobs-close').addEventListener('click', () => panel.close());
  panel.addEventListener('click', (event) => { if (event.target === panel) panel.close(); });   // мимо листа
  // окно вне раздела: жест «назад» (iPhone) меняет раздел — панель не остаётся поверх нового
  window.addEventListener('hashchange', () => { if (panel.open) panel.close(); });
  panel.addEventListener('close', () => {
    clearInterval(ticker);
    paint();
    schedule();
  });
  // скрываясь, страница сразу говорит серверу «не на экране»: готовое после этого придёт push и ntfy
  // вернувшись, число значка ставится заново: push скрытой студии мог прибавить к нему (sw.js)
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible') badgeShown = null;
    poll();
  });
  document.addEventListener('studio-me', paint);
  // срок частичной защиты истёк (lock.js): строки закрытых разделов уходят сразу; готовые за час (и сканы их документов —
  // их раздел знает только сервер) перечитываются без since, как при открытии страницы, без уведомлений о них
  document.addEventListener('studio-sections-locked', ({ detail }) => {
    visibilityRevision += 1;
    waiting = waiting.filter(item => !detail.sections.includes(item.section));
    running = running.filter((item) => !detail.sections.includes(item.section));
    finished = [];
    since = null;
    first = true;
    paint();
    poll(true);
  });
  document.addEventListener('studio-code-snapshot', paint);
  document.addEventListener('studio-navigation', paint);
  // нажатие на уведомление при открытом окне студии: sw.js шлёт адрес записи
  if ('serviceWorker' in navigator) {
    navigator.serviceWorker.addEventListener('message', (event) => {
      if (event.data && typeof event.data.jobs === 'string') openHref(event.data.jobs);
    });
  }
  paint();
  poll();
}
