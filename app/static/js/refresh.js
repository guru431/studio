/* Полная перезагрузка сохраняет адрес чата и метку истории. Одноразовый флаг в записи
 * переживает reload без local/sessionStorage и просит раздел заново прочитать кэши моста.
 * После перезагрузки окно сохраняет свой идентификатор. Перенос сессий доступен в панели «В работе».
 * Компьютер не на связи (409 `offline`) — не сбой страницы: перезагрузка его не вернёт, поток live ждёт `online` сам.
 * Несохранённое молча не теряется: идущая загрузка файла (holdRefresh) или вето события `studio-before-auto-refresh`
 * (черновики полей, запись голоса, ответ, который читает вкладка, правка файла или расшифровки) — вместо перезагрузки
 * плашка #studio-refresh-offer с «Обновить», автоматических попыток для этого адреса больше нет. Кнопка «Обновить»
 * при том же несохранённом спрашивает окном #refresh-confirm. */
import { api } from './api.js';
import { WINDOW } from './code-window.js';
import { tr } from './i18n.js';
import { sectionName } from './sections-meta.js';
import { button, el, openDialog } from './ui.js';

const KEY = 'studioRefresh';
const RETRIES = 'studioRefreshRetries';
const OWNER = 'studioWindow';
const asked = history.state?.[KEY];
export const refreshRequested = asked === true || asked === 'auto';
if (asked !== undefined) {
  const state = { ...history.state };
  delete state[KEY];
  history.replaceState(state, '');
}

let pending = null;
let timer;
let probing = false;
let reloadProbe = null;
let cancels = 0;             // cancelRefresh: проба /health в пути не перезагружает, даже если сбой снова взвёл тот же адрес
let offered = false;         // перезагрузку запретило несохранённое — плашка вместо неё, до перехода в другой адрес
let uploads = 0;             // идущие загрузки файлов (holdRefresh)
const delays = [5000, 10000, 20000, 40000, 60000];
/** Попыток подряд для одного адреса (счёт переживает перезагрузку): дальше — только кнопка «Обновить». */
const ATTEMPTS_MAX = 10;
let retryHash = location.hash;
let attempts = history.state?.[RETRIES]?.hash === retryHash ? history.state[RETRIES].attempts : 0;
if (attempts) {
  const state = { ...history.state };
  delete state[RETRIES];
  history.replaceState(state, '');
}

function reload(automatic) {
  clearTimeout(timer);
  pending = null;
  const state = { ...history.state, [KEY]: 'auto', [OWNER]: WINDOW };
  if (automatic) state[RETRIES] = { hash: location.hash, attempts };
  else delete state[RETRIES];
  history.replaceState(state, '');
  location.reload();
}

async function studioReachable() {
  try {
    return (await fetch('/health', { cache: 'no-store', signal: AbortSignal.timeout(7000) })).ok;
  } catch {
    return false;
  }
}

async function requestReload(automatic) {
  if (reloadProbe) return;
  const probe = Symbol();
  reloadProbe = probe;
  const hash = location.hash;
  try {
    const reachable = await studioReachable();
    if (reloadProbe !== probe || location.hash !== hash || document.visibilityState === 'hidden') return;
    if (reachable) {
      const { allowed, reasons } = refreshState();
      if (!allowed && !await confirmLoss(reasons)) return;
      if (reloadProbe === probe && location.hash === hash && document.visibilityState !== 'hidden') reload(automatic);
    }
    else offer(tr("Нет связи со Студией. Текущая страница остаётся открытой."), automatic);
  } finally {
    if (reloadProbe === probe) reloadProbe = null;
  }
}

/** Кнопка «Обновить». Несохранённое (то же, что бережёт автоматическая перезагрузка) — сначала вопрос: промах
 * пальцем по соседнему значку не стоит набранного текста. */
export async function reloadStudio() {
  return requestReload(false);
}

function confirmLoss(reasons) {
  return new Promise((resolve) => {
    const yes = button(tr("Обновить"), { class: 'btn btn-danger solid', id: 'refresh-confirm-yes' });
    const dialog = openDialog(document.body, { id: 'refresh-confirm', title: tr("Обновить и потерять набранное?"),
      body: [el('p', {}, tr("Несохранённая работа может пропасть при обновлении.")),
        reasons.length ? el('ul', {}, ...reasons.map(([section, reason]) => el('li', {},
          section ? el('a', { href: `#/${section}` }, tr(sectionName(section))) : null,
          section ? ' · ' : '', reason))) : null].filter(Boolean), actions: [yes] });
    for (const link of dialog.querySelectorAll('a')) link.addEventListener('click', () => dialog.close());
    let answer = false;
    yes.addEventListener('click', () => { answer = true; dialog.close(); });
    dialog.addEventListener('close', () => resolve(answer));
  });
}

/** При сбое связи, срока, сервера или модуля повторяем проверку с паузами. */
export function refreshAfterFailure(error) {
  if (error && !['network', 'timeout', 'busy', 'module', 'updated'].includes(error.code)
    && error.name !== 'TimeoutError' && !(error.status >= 500)) return;
  if (pending !== location.hash) {
    if (retryHash !== location.hash) attempts = 0;
    pending = retryHash = location.hash;
    scheduleRetry();
  }
}

/** Сбой разбирают на месте (app.js: повтор профиля при запуске) — отложенная перезагрузка не нужна; отказ повтора
 * снова зовёт refreshAfterFailure. Проба `/health`, начатая тем же `online`, после этого не перезагрузит. */
export function cancelRefresh() {
  clearTimeout(timer);
  pending = null;
  cancels += 1;
}

/** Идущая загрузка файла (XHR разделов): пока она не кончилась, автоматическая перезагрузка её не оборвёт. */
export function holdRefresh(xhr) {
  uploads += 1;
  xhr.addEventListener('loadend', () => { uploads -= 1; }, { once: true });
}

function refreshState() {
  const reasons = [];
  const detail = { add: (section, reason) => {
    if (!reasons.some(([key, text]) => key === section && text === reason)) reasons.push([section, reason]);
  } };
  if (uploads) detail.add(null, tr("Идёт передача файлов"));
  const allowed = document.dispatchEvent(new CustomEvent('studio-before-auto-refresh', { cancelable: true, detail }));
  return { allowed: allowed && !uploads, reasons };
}

/** Плашка вместо молчаливой перезагрузки: несохранённое остаётся, обновить — по нажатию (как автоматическая). */
function offer(message, automatic = true) {
  offered = true;
  clearTimeout(timer);
  const retryClick = () => requestReload(automatic);
  const existing = document.getElementById('studio-refresh-offer');
  if (existing) {
    existing.firstElementChild.textContent = message;
    existing.lastElementChild.onclick = retryClick;
    return;
  }
  const bar = document.createElement('div');
  bar.id = 'studio-refresh-offer';
  bar.className = 'update-bar';
  bar.setAttribute('role', 'status');
  const words = document.createElement('span');
  words.textContent = message;
  const go = document.createElement('button');
  go.type = 'button';
  go.className = 'btn btn-accent';
  go.id = 'studio-refresh-go';
  go.textContent = tr("Обновить");
  go.onclick = retryClick;
  bar.append(words, go);
  document.body.append(bar);
}

function scheduleRetry() {
  clearTimeout(timer);
  if (pending === null || offered || document.visibilityState === 'hidden' || attempts >= ATTEMPTS_MAX) return;
  timer = setTimeout(retry, delays[Math.min(attempts, delays.length - 1)]);
}

async function retry() {
  if (reloadProbe || probing || offered || pending !== location.hash || document.visibilityState === 'hidden') return;
  probing = true;
  const hash = pending;
  const cancelled = cancels;
  attempts += 1;
  try {
    // Не заменяем открытую страницу ошибкой браузера, пока недоступна сама Студия.
    if (await studioReachable() && !reloadProbe && cancelled === cancels && pending === hash
      && location.hash === hash && document.visibilityState !== 'hidden') {
      if (refreshState().allowed) reload(true);
      else offer(tr("Связь восстановилась — обновите Студию, когда сохраните изменения"));
      return;
    }
  } finally { probing = false; }
  scheduleRetry();
}

window.addEventListener('hashchange', () => {
  reloadProbe = null;
  if (pending === location.hash) return;
  pending = null;
  cancels += 1;              // проба прежнего ожидания не перезагрузит, если новый сбой снова взведёт тот же адрес
  attempts = 0;
  offered = false;
  document.getElementById('studio-refresh-offer')?.remove();
  clearTimeout(timer);
});
window.addEventListener('online', retry);
document.addEventListener('visibilitychange', scheduleRetry);

/** То же «Продолжить здесь» для всех работающих сессий доступных компьютеров.
 * Каталог активности не открывает PIN. Независимые отказы не мешают остальным переносам;
 * внешний Codex writer не копируем (fork: false), завершённые сессии не трогаем. */
export async function activeSessions() {
  const [{ items: activity }, { items: agents }] = await Promise.all([
    api('GET', '/api/code/activity', undefined, { signal: AbortSignal.timeout(10000) }),
    api('GET', '/api/agents', undefined, { signal: AbortSignal.timeout(10000) }),
  ]);
  const capable = new Set(agents.filter((agent) => agent.chat_control).map((agent) => agent.id));
  return activity.filter(({ aid }) => capable.has(aid)).flatMap(({ aid, items }) =>
    items.filter(item => item.running || item.asking).map(item => ({ ...item, aid })));
}

export async function claimActiveSessions(items) {
  const requests = items.map(({ aid, project, chat, engine }) => {
    const suffix = engine && engine !== 'claude' ? `?engine=${encodeURIComponent(engine)}` : '';
    return api('POST', `/api/code/agents/${aid}/projects/${project}/chats/${chat}/claim${suffix}`,
      { fork: false }, { headers: { 'x-studio-window': WINDOW }, signal: AbortSignal.timeout(10000) });
  });
  const results = await Promise.allSettled(requests);
  return results.filter((result) => result.status === 'rejected' || result.value?.available === false).length;
}
