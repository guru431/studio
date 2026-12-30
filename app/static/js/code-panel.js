import { locale, message as serverMessage, tr } from './i18n.js';
import { refreshAfterFailure, refreshRequested } from './refresh.js';
/* Панель раздела «Claude Code» (спека 2026-10-29-studio-code-workspace-design, 6.1–6.3): компьютеры учётки строками,
 * под ними — проекты выбранного компьютера, поле PIN или «не на связи». Списки прокручиваются отдельно.
 *
 * panelView(host, { selected, opened, chose, list, openJournal }) → { select, pin, here, refresh, agents, unmount }:
 * - компьютеры — GET /api/agents (без моста): точка «на связи» (слова — для чтения с экрана), имя, версия моста,
 *   обновление, сведения и рабочий стол; версия Claude Code — подсказкой; agents() — последний прочитанный список,
 *   с опросом панели (обещание, пока показан раздел; ни разу не прочитался — null);
 * - показ компьютера (вход в раздел — selected, иначе первый; нажатие на имя): не на связи без открытого списка —
 *   p#code-offline; при обрыве уже открытый список владельца сохраняется. На связи — GET …/projects,
 *   при closed — проверка PIN или POST …/open {pin: null}: 204 — его проекты,
 *   409 pin_needed — поле PIN (#code-pin: не <form> и не password — менеджеры паролей не предложат
 *   сохранить PIN; Enter и «Открыть»);
 * - select(aid) — нажатие на имя: показ и act('panel'); уже выбранный и показанный (проекты, поле PIN, ждёт ответа) —
 *   проекты — перечитать, поле PIN — в фокус, идущий запрос — не повторять. Адрес и правую часть не трогает;
 * - pin(aid) — отказ closed справа и ?pin=: компьютер с PIN — сразу поле, без PIN — POST …/open; идущий POST …/open
 *   этого компьютера не повторяется — его итог и так придёт в opened или в поле PIN;
 * - opened(aid) — компьютер открыт (204 или верный PIN): code.js вернёт правую часть туда, где застал отказ;
 * - ready(aid) — правая часть ждёт идущего POST …/open этого компьютера (вход в раздел сразу в проект: иначе её
 *   запросы обгоняли бы открытие и получали closed); false — компьютер ждёт PIN;
 * - here(aid, pid) — открытый справа проект (aria-current); числа вкладок проектов (code-workspace.js, без запросов к
 *   мосту) — на каждую смену рабочего места (subscribe), refresh() — то же вручную;
 *   chose() — нажат проект или его ссылка (телефон прячет панель); openJournal(path) — повторный переход
 *   к журналу по уже открытому адресу, через обычную защиту несохранённых правок «Файлов».
 * PIN живёт только в поле и переменной обработчика, после ответа поле очищается. Текст сервера — только textContent. */
import { api, me, transientFailure } from './api.js';
import { icon } from './icons.js';
import { popupPanel } from './menu.js';
import { calendarDay, dateTime, timeOnly } from './time.js';
import { act, count, get, subscribe } from './code-workspace.js';
import { attemptsLeft } from './lock.js';
import { lazy } from './stale.js';
import { agentDownload, agentInstallers, computerPin, el, openDialog, words } from './ui.js';
import { gitLevel } from './code-git.js';
import { codeActivity, codeActivityState, codeActivityLabel, codeActivityEngine, refreshCodeActivity } from './code-activity.js';
import { MIRROR_POPUP_ID, projectMirrors } from './project-mirrors.js';
import { projectPopupTrigger } from './project-popover.js';
import { computerSplit } from './code-panel-split.js';

const OFFLINE = tr("Компьютер не на связи — включите его и запустите мост");
const PIN_LOCKED = tr("PIN заблокирован после 5 ошибок — разблокируйте его в окне моста на самом компьютере");
const snapshots = new Map(); // Только метаданные, отдельно по учётке; переживают переход между разделами.
const refreshedAgents = new Set(); // После полной перезагрузки — все проекты каждого открытого компьютера один раз.
const SUMMARY_MS = 20000;
document.addEventListener('studio-code-clear', () => {
  for (const scope of snapshots.values()) { scope.summaries.clear(); scope.checked.clear(); }
});
const UPDATE_WORDS = { preparing: tr("Скачивание и установка…"), waiting: tr("Ждём завершения заданий…"),
  restarting: tr("Перезапуск моста…"), pin: tr("Введите PIN для обновления моста"),
  failed: tr("Не удалось обновить мост. Повторите попытку.") };
// Мост ≥ 0.20.0 называет, что держит ожидание обновления: только числа и признак рабочего стола.
function waitingWords(holds) {
  const parts = [];
  if (holds?.tasks) parts.push(tr("идёт заданий: {0}", holds.tasks));
  if (holds?.asking) parts.push(tr("ждут вашего ответа: {0}", holds.asking));
  if (holds?.desktop) parts.push(tr("подключён удалённый рабочий стол"));
  if (holds?.requests) parts.push(tr("выполняется запросов: {0}", holds.requests));
  return parts.length ? tr("Ждём завершения — {0}", parts.join(', ')) : UPDATE_WORDS.waiting;
}
const versionParts = (value) => /^\d+\.\d+\.\d+$/.test(value || '') ? value.split('.').map(Number) : null;
function newer(latest, current) {
  const a = versionParts(latest), b = versionParts(current);
  if (!a || !b) return false;
  for (let i = 0; i < 3; i += 1) { if (a[i] !== b[i]) return a[i] > b[i]; }
  return false;
}

/** «был на связи …» отключённого компьютера (D2): сегодня/вчера — время, раньше — дата; пояс учётки (time.js). */
export function lastSeenText(stamp, now = Date.now() / 1000) {
  const days = calendarDay(now).number - calendarDay(stamp).number;
  if (days === 0) return tr("был на связи сегодня в {0}", timeOnly(stamp));
  if (days === 1) return tr("был на связи вчера в {0}", timeOnly(stamp));
  return tr("был на связи {0}", dateTime(stamp, { day: 'numeric', month: 'short', year: days > 300 ? 'numeric' : undefined,
    hour: '2-digit', minute: '2-digit' }));
}

/** Слова поиска проектов: регистр и е/ё не различаются. */
const searchable = (text) => text.toLocaleLowerCase('ru').replaceAll('ё', 'е');

function remoteBadge(remote, name) {
  return {
    current: ['✓', 'green', tr("{0} синхронизирован с текущей веткой", name)],
    behind: [`↓${remote.behind}`, 'red', tr("{0} отстаёт на {1} комм. от текущей ветки", name, remote.behind)],
    ahead: [`↑${remote.ahead}`, 'yellow', tr("{0} опережает текущую ветку на {1} комм.", name, remote.ahead)],
    diverged: ['↕', 'red', tr("Истории разошлись: {0} отстаёт на {1} и опережает на {2} комм.", name, remote.behind, remote.ahead)],
    missing: ['∅', 'red', tr("Текущая ветка ещё не опубликована на {0}", name)],
  }[remote.state] || ['?', 'unknown', tr("Не удалось проверить {0} или сравнить историю коммитов", name)];
}

export function panelView(host, { selected: first = null, opened, chose, list, openJournal, initialAgents = null,
  agentsChanged }) {
  const agentsBox = el('ul', { id: 'code-agents', class: 'code-agents' });
  const orderKey = `studio-code-device-order:${me.id}`;
  let order = [];
  try {
    const saved = JSON.parse(localStorage.getItem(orderKey));
    if (Array.isArray(saved)) order = saved.filter(Number.isSafeInteger);
  } catch { /* Без сохранённого порядка используем порядок сервера. */ }
  let ordering = false;
  const orderButton = el('button', { type: 'button', id: 'code-agent-order', class: 'btn', 'aria-controls': agentsBox.id });
  const moved = el('span', { class: 'sr', role: 'status' });
  const addAgent = el('button', { id: 'code-add-agent', type: 'button', class: 'btn-link', 'aria-haspopup': 'dialog',
    hidden: true },
    tr("Добавить устройство"));
  const body = el('div', { class: 'code-panel-body' });
  const status = el('p', { id: 'code-panel-status', class: 'error', 'aria-live': 'polite' });
  const sort = el('select', { id: 'code-project-sort', hidden: true, 'aria-label': tr("Сортировка проектов") },
    ...[['name', tr("По имени")], ['modified', tr("По дате изменения")], ['last_message', tr("По последнему сообщению")],
      ['open_sessions', tr("По числу открытых сессий")],
      ['code_bytes', tr("По размеру кода")],
      ['findings', tr("По количеству проблем")],
      ['ideas', tr("По количеству идей")], ['unpushed', tr("Сначала незапушенные")],
      ['public', tr("Сначала публичные")], ['private', tr("Сначала приватные")], ['mirrors', tr("Сначала с зеркалом")]]
      .map(([value, label]) => el('option', { value }, label)));
  const sortKey = `studio-code-project-sort:${me.id}`;
  try {
    const saved = localStorage.getItem(sortKey);
    if ([...sort.options].some((option) => option.value === saved)) sort.value = saved;
  } catch { /* Закрытое хранилище не мешает пользоваться панелью. */ }
  const sortText = el('span', { class: 'code-project-sort-text', 'aria-hidden': 'true' }, sort.selectedOptions[0].textContent);
  const sortBox = el('button', { type: 'button', id: 'code-project-sort-open', class: 'input code-project-sort',
    'aria-label': tr("Поиск и сортировка проектов") }, sortText);
  const updated = el('p', { id: 'code-project-updated', class: 'muted', 'aria-live': 'polite' }, tr("Ещё не обновлено"));
  const newProject = el('button', { id: 'code-project-create', class: 'btn code-project-create-button', type: 'button', hidden: true,
    title: tr("Новый проект"), 'aria-label': tr("Новый проект"), 'aria-haspopup': 'dialog' },
    icon('plus'), el('span', { class: 'code-project-create-label' }, tr("Новый проект")));
  // Поиск проектов (D2): по словам названия, только в памяти панели; список проектов не перечитывает.
  const search = el('input', { id: 'code-project-search', class: 'input code-project-search', type: 'search',
    placeholder: tr("Поиск проектов"), 'aria-label': tr("Поиск проектов"), autocomplete: 'off', maxlength: '200',
    'aria-keyshortcuts': 'Control+K' });
  const sortOptions = el('fieldset', { id: 'code-project-sort-options', class: 'code-project-sort-options' },
    el('legend', {}, tr("Сортировка")), ...[...sort.options].map((option) => {
      const radio = el('input', { type: 'radio', name: 'code-project-order', value: option.value,
        checked: option.selected });
      radio.addEventListener('change', () => {
        if (!radio.checked) return;
        sort.value = radio.value;
        sort.dispatchEvent(new Event('change'));
        sortPopup.close(true);
      });
      return el('label', { class: 'code-project-sort-option' }, radio, el('span', {}, option.textContent));
    }));
  const sortPanel = el('div', { id: 'code-project-sort-menu', class: 'code-project-sort-menu' }, search, sortOptions);
  const sortPopup = popupPanel(sortBox, sortPanel, { label: tr("Поиск и сортировка проектов"), side: 'above',
    followViewport: true, autoFocus: false });
  const footer = el('div', { class: 'code-panel-footer', hidden: true }, newProject, sortBox, sort, sortPanel, updated);
  const agentPane = el('div', { class: 'code-panel-agents' }, agentsBox, addAgent);
  const root = el('aside', { id: 'code-panel', class: 'code-panel', 'aria-label': tr("Компьютеры и проекты") },
    agentPane, body, status, footer, moved);
  host.append(root);
  const splitter = computerSplit(root, agentPane, agentsBox, status, footer, `studio-code-computer-rows:${me.id}`, orderButton);
  let apk = null;
  addAgent.addEventListener('click', () => openDialog(root, { id: 'code-add-agent-dialog', title: tr("Добавить устройство"),
    cancelText: tr("Закрыть"), body: [agentDownload(apk)] }));

  let createDialog = null;
  let createLoading = false;
  newProject.addEventListener('click', () => changeProject());
  async function changeProject(project = null) {
    const agent = items.find((a) => a.id === selected), mine = gen;
    const phone = agent?.platform === 'android';
    if (createLoading || !(phone ? agent.android_projects : agent?.project_create) || agent.shared || mode !== 'projects') return;
    createLoading = true;
    newProject.setAttribute('aria-busy', 'true');
    try {
      const projectCreate = phone
        ? (await lazy(() => import('./code-android.js'), tr("Окно не загрузилось"))).phoneProject
        : (await lazy(() => import('./code-project-create.js'), tr("Окно не загрузилось"))).projectCreate;
      if (!alive || mine !== gen) return;
      createDialog?.close();
      createDialog = projectCreate(root, agent, {
        project,
        trigger: newProject,
        closed: () => pin(agent.id),
        created: async (row) => {
          if (!alive || agent.id !== selected || mode !== 'projects') return;
          const current = gen;
          // Сначала сбрасываем кэш списка code.js: новое имя нужно и правой части.
          let found;
          try { found = await list(agent.id, true, true); }
          catch (err) {
            if (alive && current === gen) {
              if (err.code === 'closed') pin(agent.id);
              else status.textContent = project ? words(err) : tr("Проект создан. {0}", words(err));
            }
            return;
          }
          if (!alive || current !== gen) return;
          search.value = '';
          projects(current, agent, found);
          if (project) {
            if (shown?.aid === agent.id && shown.pid === project.pid) {
              const fallback = found.find((item) => item.virtual);
              window.location.hash = fallback ? `#/code/${agent.id}/${fallback.pid}` : '#/code';
            }
            return;
          }
          window.location.hash = `#/code/${agent.id}/${row.pid}`;
          chose();
        },
      });
    } catch (err) { if (alive && mine === gen) status.textContent = words(err); }
    finally { createLoading = false; newProject.setAttribute('aria-busy', 'false'); }
  }

  let infoIntent = null;
  let infoKind = 'info';
  const viewers = new Map();
  async function showViewer(agent, kind) {
    try {
      if (!viewers.has(kind)) {
        const android = () => import('./code-android.js');
        const load = { info: () => import('./code-computer.js'), phone: android, screen: android, desktop: () => import('./code-desktop.js'),
          terminal: () => import('./code-terminal.js') };
        const module = await lazy(load[kind], tr("Окно не загрузилось"));
        if (!alive || infoIntent !== agent.id || infoKind !== kind) return;
        const create = { info: module.computerView, phone: module.phoneView, screen: module.phoneView,
          desktop: module.desktopView, terminal: module.terminalView }[kind];
        viewers.set(kind, create(root, { switchView: computerClicked,
          locked(aid) { infoKind = kind; infoIntent = aid; pin(aid); } }));
      }
      if (!alive || infoIntent !== agent.id || infoKind !== kind) return;
      infoIntent = null;
      if (kind === 'screen') viewers.get(kind).show(agent, true);
      else viewers.get(kind).show(agent);
    } catch (err) { if (alive) status.textContent = words(err); }
  }
  function showComputer() {
    if (infoIntent !== selected || mode !== 'projects') return;
    showViewer(items.find((a) => a.id === selected), infoKind);
  }
  async function computerClicked(aid, kind = 'info') {
    infoKind = kind;
    infoIntent = aid;
    await select(aid);
    if (!alive || infoIntent !== aid) return;
    const agent = items.find((a) => a.id === aid);
    if (agent && !agent.online) showViewer(agent, kind);
    else showComputer();
  }

  let alive = true;
  let gen = 0;             // номер показа компьютера: ответ прежнего показ не трогает
  let items = [];          // последний GET /api/agents
  let known = false;       // items хоть раз прочитан: agents() отдаёт его, а не первый ответ (опрос его обновляет)
  let agentsError = '';
  let summaryError = '';
  let treeMirrors;
  let agentsSignature = null; // что нарисовано в списке компьютеров (paintAgents)
  const updates = new Map(); // Только память панели: версия и стадия запрошенного обновления.
  let updateTimer = null;
  let updatePolling = false;
  const updating = (item) => item && ['preparing', 'waiting', 'restarting'].includes(item.state);
  function scheduleUpdates() {
    clearTimeout(updateTimer);
    if (!alive || document.visibilityState === 'hidden') return;
    updateTimer = setTimeout(pollUpdates, [...updates.values()].some(updating) ? 2000 : 30000);
  }
  async function pollUpdates() {
    if (updatePolling || !alive) return;
    updatePolling = true;
    try {
      const got = await readAgents();
      if (!got || !alive) return;
      for (const [aid, update] of updates) {
        if (!updating(update)) continue;
        const agent = got.find((a) => a.id === aid);
        if (agent?.online && agent.agent_version && !newer(update.version, agent.agent_version)) {
          update.state = 'complete';
          continue;
        }
        if (!agent?.online) {
          update.offlineSince ||= Date.now();
          update.state = Date.now() - update.offlineSince > 120000 ? 'failed' : 'restarting';
          if (update.state === 'failed') update.message = tr("Мост не подключился после обновления — проверьте компьютер");
          continue;
        }
        delete update.offlineSince;
        try {
          const data = await api('GET', `/api/code/agents/${aid}/update`);
          if (data.state === 'idle') update.state = 'failed';
          else { Object.assign(update, data); if (!data.holds) delete update.holds; }
        } catch (err) {
          if (['closed', 'offline'].includes(err.code)) update.state = 'restarting';
          else { update.state = 'failed'; update.message = words(err); }
        }
      }
      if (alive) {
        paintAgents();
        const agent = items.find((a) => a.id === selected);
        if (!agent && selected !== null) show(selected, 'open');
        else if (agent && !agent.online && mode === 'projects') {
          if (agent.shared) offline();
          else {
            retryProjectList = true;
            summaryError = OFFLINE;
            if (status.textContent !== OFFLINE) status.textContent = OFFLINE;
          }
        } else if (agent?.online && mode !== 'loading' && (retryProjectList || mode === 'offline')) {
          await rereadProjects(agent, true);
        } else if (agent?.online && summaryError) refreshSummaries(gen, agent, true);
      }
    } finally { updatePolling = false; scheduleUpdates(); }
  }
  async function updateAgent(agent) {
    if (updating(updates.get(agent.id))) return;
    const update = { state: 'preparing', version: agent.latest_version };
    updates.set(agent.id, update);
    paintAgents();
    try {
      // PIN остаётся обычным входом на компьютер; обновление его не обходит.
      await api('POST', `/api/code/agents/${agent.id}/open`, { pin: null });
      if (!alive) return;
      Object.assign(update, await api('POST', `/api/code/agents/${agent.id}/update`));
      if (update.state === 'idle') update.state = 'complete';
    } catch (err) {
      update.state = 'failed';
      update.message = words(err);
      if (err.code === 'pin_needed' || err.code === 'closed') {
        update.state = 'pin';
        update.message = '';
        pin(agent.id);
      }
    }
    if (alive) { paintAgents(); scheduleUpdates(); }
  }
  async function cancelUpdate(agent) {
    const update = updates.get(agent.id);
    if (!update) return;
    try {
      const data = await api('DELETE', `/api/code/agents/${agent.id}/update`);
      if (data.state === 'idle') updates.delete(agent.id);
      else { Object.assign(update, data); update.message = data.state === 'restarting' ? tr("Перезапуск уже начат — отменить нельзя") : ''; }
    } catch (err) {
      update.message = words(err);
    }
    agentsSignature = null;    // кнопка «Отменить» выключена нажатием: та же строка рисуется заново
    if (alive) { paintAgents(); scheduleUpdates(); }
  }
  function resumeUpdate(aid) {
    if (updates.get(aid)?.state === 'pin') updateAgent(items.find((a) => a.id === aid));
  }
  let selected = null;     // id показанного компьютера
  const activity = new Map();
  function refreshActivity() {
    const aid = selected;
    if (mode !== 'projects' || !items.find((a) => a.id === aid)?.project_activity) return;
    activity.set(aid, new Map(codeActivity(aid).map((item) => [item.chat, item])));
    paintCounts();
    refreshCodeActivity();
  }
  function onSnapshot({ detail }) {
    activity.set(detail.aid, new Map(detail.items.map((item) => [item.chat, item])));
    paintCounts();
  }
  function onVisibility() {
    if (document.visibilityState === 'visible') pollUpdates();
    else clearTimeout(updateTimer);
  }
  document.addEventListener('studio-code-snapshot', onSnapshot);
  document.addEventListener('visibilitychange', onVisibility);
  let mode = 'idle';       // idle | loading | projects | pin | offline | error
  let shown = null;        // { aid, pid } — проект справа
  let pending = 0;         // select/pin ждут списка: выбор при входе их не перебивает
  let opening = null;      // идущий POST …/open: { aid, done } — done: открылся ли (ready ждёт его)
  let projectItems = [];
  let codeSizes = new Map();
  let refreshing = null;
  let summariesBusy = false;
  let retryProjectList = false;
  const forcedSummaries = new Set();
  if (!snapshots.has(me.id)) snapshots.set(me.id, { summaries: new Map(), checked: new Map() });
  const { summaries, checked } = snapshots.get(me.id);
  while (snapshots.size > 4) snapshots.delete(snapshots.keys().next().value);
  const requests = new Set();
  let summaryFrame = null;
  const observer = new IntersectionObserver(() => visible(), { root: body });

  function visible() {
    if (summaryFrame || !alive || mode !== 'projects' || summariesBusy || summaryError === OFFLINE || forcedSummaries.size) return;
    summaryFrame = requestAnimationFrame(() => {
      summaryFrame = null;
      if (summariesBusy || !alive || mode !== 'projects') return;
      const agent = items.find((a) => a.id === selected);
      if (agent) refreshSummaries(gen, agent);
    });
  }
  body.addEventListener('scroll', visible, { passive: true });
  // Первый кадр открытия ещё за краем экрана. После выезда читаем видимые строки без ручного обновления.
  root.addEventListener('transitionend', (event) => {
    if (event.target === root && event.propertyName === 'transform') visible();
  });

  function filterProjects() {
    const words = searchable(search.value).split(/\s+/).filter(Boolean);
    sortText.textContent = sort.selectedOptions[0].textContent + (words.length ? tr(" · Поиск") : '');
    const listBox = body.querySelector('#code-projects');
    if (!listBox) return;
    let found = 0;
    for (const li of listBox.querySelectorAll(':scope > li[data-pid]')) {
      const name = searchable(li.querySelector('.code-project-name')?.textContent || '');
      li.hidden = !words.every((word) => name.includes(word));
      if (!li.hidden) found += 1;
    }
    let none = body.querySelector('#code-project-none');
    if (!found && words.length) {
      if (!none) body.append(none = el('p', { id: 'code-project-none', class: 'muted' }, tr("Проекты не найдены")));
    } else none?.remove();
    visible();
  }
  search.addEventListener('input', filterProjects);
  search.addEventListener('keydown', (event) => {
    if (event.key === 'Escape' && search.value) {
      event.preventDefault();
      event.stopPropagation();          // Escape сначала очищает поиск, а не закрывает панель телефона
      search.value = '';
      filterProjects();
    }
    if (event.key === 'Enter') {
      event.preventDefault();
      sortPopup.close(true);
    }
  });

  async function markRead(aid, pid, button) {
    const items = [...(activity.get(aid)?.values() || [])]
      .filter((item) => item.project === pid && item.unread && typeof item.attention === 'string')
      .slice(0, 200).map((item) => ({ chat: item.chat, attention: item.attention }));
    if (!items.length) return;
    button.disabled = true;
    try {
      await api('POST', `/api/code/agents/${aid}/projects/${pid}/seen`, { items });
      for (const item of items) document.dispatchEvent(new CustomEvent('studio-code-seen', { detail: { aid, ...item } }));
    } catch (err) {
      if (!alive) return;
      button.disabled = false;
      status.textContent = words(err);
    }
  }

  function dateText(stamp, compact = false) {
    if (!Number.isFinite(stamp)) return compact ? '—' : tr("нет данных");
    return dateTime(stamp, compact
      ? { day: '2-digit', month: '2-digit', year: '2-digit', hour: '2-digit', minute: '2-digit' } : undefined);
  }

  function paintUpdated() {
    const agent = items.find((a) => a.id === selected);
    updated.textContent = checked.has(selected) ? tr("Обновлено: {0}", dateText(checked.get(selected)))
      : agent?.online && !agent.project_summary ? tr("Для сведений обновите мост на компьютере") : tr("Ещё не обновлено");
  }

  function refreshBusy(busy) {
    summariesBusy = busy;
    footer.setAttribute('aria-busy', String(busy));
    if (busy) updated.textContent = tr("Обновляю сведения…");
    else paintUpdated();
  }

  function paintSummary(li, data) {
    if (li.classList.contains('code-phone-project')) return;
    const summary = li.querySelector('.code-project-summary');
    const metrics = li.querySelector('.code-project-journals');
    const href = li.querySelector('.code-project-name').getAttribute('href');
    const value = (key) => Number.isInteger(data?.[key]) ? String(data[key]) : '—';
    metrics.replaceChildren('(',
      el('a', { class: 'code-project-findings', href: `${href}?tab=files&journal=findings`, title: tr("Открыть FINDINGS.md · Проблемы: {0}", value('findings')),
        'aria-label': tr("Проблемы: {0}", value('findings')) }, tr("П: {0}", value('findings'))), ' · ',
      el('a', { class: 'code-project-ideas', href: `${href}?tab=files&journal=ideas`, title: tr("Открыть IDEAS.md · Идеи: {0}", value('ideas')),
        'aria-label': tr("Идеи: {0}", value('ideas')) }, tr("И: {0}", value('ideas'))), ')');
    const git = data?.git === 'not_git' ? tr("Без Git")
      : `Git: ${value('changed')} ↑${value('unpushed')}`;
    const gh = data?.github;
    const github = gh ? remoteBadge(gh, 'GitHub') : null;
    const githubAt = data && 'github_checked_at' in data ? data.github_checked_at : data?.checked_at;
    const githubTitle = github ? data.github_pending ? tr("Проверяю GitHub…")
      : tr("{0}. Проверено: {1}{2}", github[2], dateText(githubAt), data.stale ? tr(". Не удалось обновить") : '') : '';
    const remotes = (data?.remotes || []).filter((remote) => remote.name !== 'origin' && remote.name !== 'upstream'
      && !(remote.name === 'github' && gh))
      .map((remote) => {
        const [mark, level, description] = remoteBadge(remote, remote.name);
        const title = tr("{0}. По локальным данным Git, без fetch; состояние сервера может отличаться.", description)
          + `${data.stale ? tr(" Не удалось обновить.") : ''}`;
        return el('a', { class: 'code-project-remote', href: `${href}?tab=git`,
          'data-git-level': data.stale ? 'unknown' : level, title, 'aria-label': title }, `${remote.name} ${mark}`);
      });
    const gitLinks = [
      el('a', { class: 'code-project-git', href: `${href}?tab=git`,
        'data-git-level': data?.git === 'ok' && !data?.stale ? gitLevel(data.changed, data.unpushed) : 'unknown',
        title: tr("Изменено файлов: {0}. Не запушено коммитов: {1}. По локальным данным Git, без fetch.", value('changed'), value('unpushed')) }, git),
      ...(github ? [el('a', { class: 'code-project-github', href: `${href}?tab=git`,
        'data-git-level': data.stale ? 'unknown' : github[1], title: githubTitle, 'aria-label': githubTitle }, `GitHub ${data.github_pending ? '…' : github[0]}`)] : []),
      ...remotes,
    ];
    const bytes = codeSizes.get(li.dataset.pid);
    const size = bytes === undefined ? '—' : tr("{0} КБ", (bytes / 1000).toLocaleString(locale(), { maximumFractionDigits: 3 }));
    const byMessage = sort.value === 'last_message';
    const stamp = byMessage ? data?.last_message : data?.modified;
    const stampTitle = byMessage ? tr("Последнее сообщение: {0}", dateText(stamp)) : tr("Изменён: {0}", dateText(stamp));
    summary.replaceChildren(el('span', { class: 'code-project-size',
      title: bytes !== undefined && data?.code_bytes == null ? tr("Последний успешный замер") : '' }, tr("Код: {0}", size)),
    el('span', { class: 'code-project-modified', title: stampTitle }, dateText(stamp, true)),
    ...gitLinks.flatMap((link) => [el('span', { 'aria-hidden': 'true' }, ' · '), link]),
    ...(data?.stale ? [el('span', { class: 'error', title: tr("Не удалось обновить"), 'aria-label': tr("Не удалось обновить") }, ' ⚠')] : []));
    for (const link of metrics.querySelectorAll('a')) link.addEventListener('click', (event) => {
      if (link.hash === location.hash && openJournal && !event.ctrlKey && !event.metaKey && !event.shiftKey && !event.altKey) {
        event.preventDefault();
        openJournal(link.classList.contains('code-project-findings') ? 'FINDINGS.md' : 'IDEAS.md');
      }
      chose();
    });
    for (const link of summary.querySelectorAll('a')) link.addEventListener('click', chose);
    li.classList.toggle('has-unpushed', data?.unpushed > 0);
    if (data?.checked_at) summary.title = tr("Проверено: {0}", dateText(data.checked_at));
  }

  function paintMirrorCount(button, copies) {
    button.hidden = !(copies > 0);
    button.textContent = button.hidden ? '' : String(copies);
    button.title = button.hidden ? '' : tr("Зеркало · копий: {0}", copies);
    button.setAttribute('aria-label', button.title);
  }

  function mirrorCountChanged({ detail: { aid, pid, copies } }) {
    if (aid !== selected) return;
    const project = projectItems.find((item) => item.pid === pid);
    const button = body.querySelector(`li[data-pid="${pid}"] .code-project-mirror-count`);
    if (!project || !button) return;
    const hadMirror = project.mirror_count > 0;
    project.mirror_count = copies;
    paintMirrorCount(button, copies);
    if (sort.value === 'mirrors' && hadMirror !== (copies > 0)) sortProjects();
  }
  host.addEventListener('studio-code-mirror-count', mirrorCountChanged);

  function sortProjects() {
    const listBox = body.querySelector('#code-projects');
    if (!listBox) return;
    listBox.classList.toggle('by-code-size', sort.value === 'code_bytes');
    const details = summaries.get(selected);
    const projectsByPid = new Map(projectItems.map((project) => [project.pid, project]));
    const openCounts = sort.value === 'open_sessions'
      ? new Map(projectItems.map(({ pid }) => [pid, count(selected, pid)])) : null;
    const byMirror = sort.value === 'mirrors';
    const byVisibility = sort.value === 'public' || sort.value === 'private';
    const visibilityRank = (row) => {
      const data = details?.get(row.dataset.pid);
      if (data?.git !== 'ok' || !('github' in data) || data.github?.state === 'unknown'
        || (data.github === null && data.github_pending)) return 2;
      return (data.github !== null) === (sort.value === 'public') ? 0 : 1;
    };
    const rows = [...listBox.children];
    rows.sort((a, b) => {
      const pinned = Number(b.dataset.pinned === 'true') - Number(a.dataset.pinned === 'true');
      if (pinned) return pinned;
      const first = projectsByPid.get(a.dataset.pid), second = projectsByPid.get(b.dataset.pid);
      if (openCounts) {
        const diff = openCounts.get(b.dataset.pid) - openCounts.get(a.dataset.pid);
        if (diff) return diff;
      } else if (byMirror) {
        const diff = Number(second.mirror_count > 0) - Number(first.mirror_count > 0);
        if (diff) return diff;
      } else if (byVisibility) {
        const diff = visibilityRank(a) - visibilityRank(b);
        if (diff) return diff;
      } else if (sort.value !== 'name') {
        const av = sort.value === 'code_bytes' ? codeSizes.get(a.dataset.pid) : details?.get(a.dataset.pid)?.[sort.value];
        const bv = sort.value === 'code_bytes' ? codeSizes.get(b.dataset.pid) : details?.get(b.dataset.pid)?.[sort.value];
        const diff = (Number.isFinite(bv) ? bv : -1) - (Number.isFinite(av) ? av : -1);
        if (diff) return diff;
      }
      return first.name.localeCompare(second.name, 'ru', { numeric: true });
    });
    if (rows.every((row, index) => row === listBox.children[index])) return;
    const focused = listBox.contains(document.activeElement) ? document.activeElement : null;
    listBox.append(...rows);
    focused?.focus({ preventScroll: true });
  }

  async function refreshSummaries(mine, agent, passive = false) {
    if (refreshing) return;
    paintUpdated();
    if (!agent.project_summary || mode !== 'projects' || selected !== agent.id) return;
    const results = summaries.get(agent.id) || new Map();
    summaries.set(agent.id, results);
    const bounds = body.getBoundingClientRect();
    const panelBounds = root.getBoundingClientRect();
    const onScreen = panelBounds.right > 0 && panelBounds.left < innerWidth;
    const withSize = sort.value === 'code_bytes';
    const withMessage = sort.value === 'last_message';
    const sortBySummary = !['name', 'mirrors', 'open_sessions'].includes(sort.value);
    const force = forcedSummaries.size > 0;
    const queue = projectItems.filter((project) => {
      if (force) return forcedSummaries.has(project.pid);
      if (!onScreen) return false;
      const cached = results.get(project.pid);
      if (summaryError !== OFFLINE && cached && performance.now() - cached.readAt < SUMMARY_MS
        && (!withSize || 'code_bytes' in cached) && (!withMessage || 'last_message' in cached)) return false;
      if (sortBySummary) return true;
      const row = body.querySelector(`li[data-pid="${project.pid}"]`)?.getBoundingClientRect();
      return row && row.bottom >= bounds.top && row.top <= bounds.bottom;
    }).sort((a, b) => Number(b.pid === shown?.pid) - Number(a.pid === shown?.pid));
    if (!queue.length) return;
    const query = new URLSearchParams();
    if (force) query.set('refresh', 'true');
    if (withSize) query.set('code_size', 'true');
    if (withMessage) query.set('last_message', 'true');
    const suffix = query.size ? `?${query}` : '';
    const own = new AbortController();
    const options = { signal: own.signal, ...(passive ? { headers: { 'x-studio-passive': '1' } } : {}) };
    requests.add(own);
    refreshing = own;
    refreshBusy(true);
    const remoteJobs = [];
    let failures = 0;
    let blocked = false;
    function publish(project, data) {
      if (!alive || mine !== gen || own.signal.aborted) return;
      const previous = results.get(project.pid);
      const snapshot = { ...(withSize ? { code_bytes: null } : {}),
        ...(withMessage ? { last_message: previous?.last_message ?? null } : {}), ...data, readAt: performance.now() };
      const sizeChanged = Number.isSafeInteger(snapshot.code_bytes) && codeSizes.get(project.pid) !== snapshot.code_bytes;
      if (sizeChanged) codeSizes.set(project.pid, snapshot.code_bytes);
      results.set(project.pid, snapshot);
      const row = body.querySelector(`li[data-pid="${project.pid}"]`);
      if (row) paintSummary(row, snapshot);
      if (sort.value === 'public' || sort.value === 'private' || sort.value === 'last_message'
        || (sort.value === 'code_bytes' && sizeChanged)) sortProjects();
      return snapshot;
    }
    async function worker() {
      while (alive && mine === gen && queue.length && !blocked) {
        const project = queue.shift();
        try {
          const url = `/api/code/agents/${agent.id}/projects/${project.pid}/summary`;
          const data = await api('GET', url + suffix, undefined, options);
          const snapshot = publish(project, data);
          if (snapshot) forcedSummaries.delete(project.pid);
          if (snapshot && data.github_pending) remoteJobs.push(api('GET', `${url}?remote=true`, undefined, options)
            .then((remote) => {
              if (results.get(project.pid) === snapshot) {
                publish(project, { ...remote, ...(withSize ? { code_bytes: snapshot.code_bytes } : {}),
                  ...(withMessage ? { last_message: snapshot.last_message } : {}) });
              }
            }).catch(() => { /* Следующая сводка повторит проверку удалённого репозитория. */ }));
        } catch (err) {
          if (own.signal.aborted || !alive || mine !== gen) return;
          failures += 1;
          if (['closed', 'offline'].includes(err.code)) {
            blocked = true;
            own.abort();
            if (err.code === 'closed') pin(agent.id);
            else if (agent.shared) offline();
            else status.textContent = summaryError = OFFLINE;
          } else {
            if (!transientFailure(err)) forcedSummaries.delete(project.pid);
            publish(project, { ...results.get(project.pid), stale: true });
          }
        }
      }
    }
    try {
      await Promise.all(Array.from({ length: Math.min(4, queue.length) }, () => worker()));
      if (!alive || mine !== gen) return;
      if (force && !forcedSummaries.size) refreshedAgents.add(agent.id);
      if (!failures) {
        checked.set(agent.id, Date.now() / 1000);
        if (status.textContent === summaryError) status.textContent = '';
        summaryError = '';
      } else if (!blocked) {
        summaryError = tr("Не удалось обновить сведения: {0}. Студия повторит обновление.", failures);
        status.textContent = summaryError;
      }
      sortProjects();
      paintUpdated();
    } finally {
      Promise.allSettled(remoteJobs).then(() => requests.delete(own));
      if (refreshing === own) {
        refreshing = null;
        if (alive && mine === gen) refreshBusy(false);
        // Прокрутка во время предыдущей пачки могла открыть ещё строки.
        if (alive && mine === gen) visible();
      }
    }
  }

  sort.addEventListener('change', () => {
    for (const radio of sortOptions.querySelectorAll('input')) radio.checked = radio.value === sort.value;
    sortText.textContent = sort.selectedOptions[0].textContent + (search.value.trim() ? tr(" · Поиск") : '');
    const details = summaries.get(selected);
    for (const row of body.querySelectorAll('#code-projects li[data-pid]')) paintSummary(row, details?.get(row.dataset.pid));
    sortProjects();
    visible();
    try { localStorage.setItem(sortKey, sort.value); } catch { /* Выбор действует в открытой панели. */ }
  });

  /** Список компьютеров; не прочитался — null (прежний список остаётся, «компьютеров нет» не сказать). */
  async function readAgents() {
    try {
      const initial = initialAgents;
      initialAgents = null;
      const listing = await (initial || api('GET', '/api/agents'));
      const positions = new Map(order.map((id, i) => [id, i]));
      items = [...listing.items].sort((a, b) => (positions.get(a.id) ?? order.length) - (positions.get(b.id) ?? order.length));
      apk = listing.android_release;
      known = true;
      if (status.textContent === agentsError) status.textContent = '';
      agentsError = '';
      if ([...summaries.keys()].some((aid) => !items.some((agent) => agent.id === aid))) {
        document.dispatchEvent(new Event('studio-code-clear'));
      }
    } catch (err) {
      if (alive) {
        agentsError = words(err);
        status.textContent = agentsError;
        if (!known) refreshAfterFailure(err);
      }
      return null;
    }
    if (alive) {
      paintAgents();
      agentsChanged?.(items);
    }
    return items;
  }

  const unsubscribe = subscribe(() => {
    paintCounts();
    paintPins();
    if (sort.value === 'open_sessions') sortProjects();
  });
  let loaded = readAgents();
  loaded.then((got) => {
    scheduleUpdates();
    if (!alive || pending || !got || !got.length) return;
    show(got.some((a) => a.id === first) ? first : got[0].id, 'open');
  });

  orderButton.addEventListener('click', () => {
    ordering = !ordering;
    paintAgents();
  });
  root.addEventListener('keydown', (event) => {
    if (!ordering || event.key !== 'Escape' || !(event.target === orderButton || agentsBox.contains(event.target))) return;
    event.stopPropagation();
    ordering = false;
    paintAgents();
    orderButton.focus();
  });

  function moveDevice(id, to, focus = 'code-agent') {
    const from = items.findIndex(agent => agent.id === id);
    if (from < 0 || to === from || to < 0 || to >= items.length) return;
    const [agent] = items.splice(from, 1);
    items.splice(to, 0, agent);
    order = items.map(item => item.id);
    try { localStorage.setItem(orderKey, JSON.stringify(order)); } catch { /* Порядок действует в открытой панели. */ }
    paintAgents();
    const row = agentsBox.children[to];
    (row.querySelector(`.${focus}:enabled`) || row.querySelector('.code-agent')).focus({ preventScroll: true });
    row.scrollIntoView({ block: 'nearest' });
    moved.textContent = tr("{0} · позиция {1} из {2}", agent.name, to + 1, items.length);
  }

  function moveButton(agent, index, step) {
    const up = step < 0, cls = up ? 'code-agent-up' : 'code-agent-down';
    const label = up ? tr("Выше") : tr("Ниже");
    const button = el('button', { type: 'button', class: `btn ${cls}`, title: label,
      'aria-label': `${label} · ${agent.name}`, disabled: up ? index === 0 : index === items.length - 1 },
      icon(up ? 'upward' : 'downward'));
    button.addEventListener('click', () => moveDevice(agent.id, index + step, cls));
    return button;
  }

  let dragging = null, dropRow = null;
  function endDrag() {
    dragging = null;
    dropRow?.classList.remove('drop-above', 'drop-below');
    dropRow = null;
  }
  agentsBox.addEventListener('dragstart', (event) => {
    const button = event.target.closest('.code-agent');
    if (!button || items.length < 2) return;
    dragging = Number(button.closest('li').dataset.id);
    event.dataTransfer.effectAllowed = 'move';
    event.dataTransfer.setData('application/x-studio-device', 'move');
  });
  agentsBox.addEventListener('dragover', (event) => {
    const row = event.target.closest('li[data-id]');
    if (dragging === null || !row) return;
    event.preventDefault();
    event.dataTransfer.dropEffect = 'move';
    if (dropRow === row) return;
    dropRow?.classList.remove('drop-above', 'drop-below');
    dropRow = row;
    const from = items.findIndex(a => a.id === dragging), to = items.findIndex(a => a.id === Number(row.dataset.id));
    if (to !== from) row.classList.add(to < from ? 'drop-above' : 'drop-below');
  });
  agentsBox.addEventListener('dragend', endDrag);
  agentsBox.addEventListener('drop', (event) => {
    if (dragging === null) return;
    event.preventDefault();
    const id = dragging, target = Number(event.target.closest('li[data-id]')?.dataset.id);
    endDrag();
    moveDevice(id, items.findIndex(a => a.id === target));
  });

  /* Опрос раз в 30 с перерисовывает список, только если он изменился: иначе фокус клавиатуры и подсказка пропадали
   * бы на ровном месте. После перерисовки фокус возвращается на ту же кнопку той же строки. */
  function paintAgents() {
    addAgent.hidden = items.length > 0;
    if (items.length < 2) ordering = false;
    // Выбор компьютера в подпись не входит: его отметку ведёт paintSelected.
    const signature = JSON.stringify([items, ordering, [...updates],
      items.map((agent) => !agent.online && Number.isFinite(agent.last_seen) ? lastSeenText(agent.last_seen) : '')]);
    if (signature === agentsSignature && agentsBox.childElementCount === items.length) return;
    agentsSignature = signature;
    const active = document.activeElement;
    const focusRow = agentsBox.contains(active) ? active.closest('li[data-id]')?.dataset.id : null;
    const focusClass = focusRow ? [...active.classList].find((name) => name.startsWith('code-agent')) : null;
    endDrag();
    orderButton.setAttribute('aria-expanded', String(ordering));
    orderButton.replaceChildren(icon(ordering ? 'check' : 'sort'), ordering ? tr("Готово") : tr("Порядок"));
    orderButton.title = ordering ? tr("Готово") : tr("Порядок устройств");
    orderButton.setAttribute('aria-label', orderButton.title);
    agentsBox.classList.toggle('ordering', ordering);
    paintAgentRows();
    splitter.resize(); // Перестановка строк разной высоты может не изменить общую высоту списка.
    if (focusRow && focusClass && !agentsBox.contains(document.activeElement)) {
      agentsBox.querySelector(`li[data-id="${CSS.escape(focusRow)}"] .${CSS.escape(focusClass)}`)?.focus({ preventScroll: true });
    }
  }
  function paintAgentRows() {
    agentsBox.replaceChildren(...items.map((agent, index) => {
      const platform = agentInstallers[agent.platform];
      const phone = agent.platform === 'android';
      const installer = platform || agentInstallers.win32;
      const row = el('button', { type: 'button', class: 'code-agent', 'aria-current': agent.id === selected ? 'true' : null,
        draggable: items.length > 1 ? 'true' : null, 'aria-keyshortcuts': items.length > 1 ? 'Shift+ArrowUp Shift+ArrowDown' : null,
        title: agent.online && agent.cc_version ? `Claude Code ${serverMessage(agent.cc_version)}` : null },
      el('span', { class: `code-agent-state${agent.online ? ' on' : ''}` },
        el('span', { class: 'sr' }, agent.online ? tr("на связи") : tr("не на связи"))),
      platform ? el('span', { class: 'code-agent-platform', role: 'img', 'aria-label': platform.name,
        title: platform.name }, icon(platform.icon)) : null,
      el('span', { class: 'code-agent-name' }, agent.name),
      agent.has_pin ? el('span', { class: 'sr' }, tr("защищён PIN")) : null,
      el('span', { class: 'code-agent-version', title: agent.agent_version
        ? `Studio Agent ${agent.agent_version}` : tr("Этот мост ещё не сообщает свою версию") }, agent.agent_version || '—'));
      row.addEventListener('click', () => { infoIntent = null; select(agent.id); });
      row.addEventListener('keydown', (event) => {
        if (!event.shiftKey || event.ctrlKey || event.altKey || event.metaKey || !['ArrowUp', 'ArrowDown'].includes(event.key)) return;
        event.preventDefault();
        moveDevice(agent.id, index + (event.key === 'ArrowUp' ? -1 : 1));
      });
      const info = el('button', { type: 'button', class: 'btn code-agent-info',
        title: tr("Сведения о компьютере"), 'aria-label': tr("Сведения о компьютере · {0}", agent.name), 'aria-haspopup': 'dialog' },
        el('span', { 'aria-hidden': 'true' }, icon('info')));
      if (phone) {
        info.title = tr("Сведения о телефоне");
        info.setAttribute('aria-label', tr("Сведения о телефоне · {0}", agent.name));
      }
      info.addEventListener('click', () => computerClicked(agent.id, phone ? 'phone' : 'info'));
      const update = updates.get(agent.id);
      const available = newer(agent.latest_version, agent.agent_version);
      const busy = updating(update) || update?.state === 'pin';
      const automatic = agent.online && agent.agent_update && available;
      const current = agent.online && versionParts(agent.agent_version) && versionParts(agent.latest_version) && !available;
      const currentMessage = newer(agent.agent_version, agent.latest_version)
        ? tr("Установлена версия моста новее доступной") : tr("Уже установлена последняя версия моста");
      const download = !busy && !automatic && !current;
      const button = !download
        ? el('button', { type: 'button', class: 'btn code-agent-update',
          title: current ? currentMessage : tr("Обновить мост до {0}", agent.latest_version),
          'aria-label': tr("Обновить мост · {0}", agent.name), disabled: busy })
        : el('a', { class: 'btn code-agent-update', href: installer.href, download: installer.file,
          title: tr("Скачать установщик Studio Agent{0} для {1}", agent.latest_version ? ' ' + agent.latest_version : '', installer.name),
          'aria-label': tr("Скачать установщик моста · {0}", agent.name) });
      button.append(icon(download ? 'save' : 'sync'));
      if (available) button.classList.add('has-update');
      if (automatic) button.addEventListener('click', () => updateAgent(agent));
      if (current && !busy) button.addEventListener('click', () => {
        updates.set(agent.id, { state: 'current' });
        paintAgents();
      });
      const cancellable = agent.agent_update_cancel && ['preparing', 'waiting'].includes(update?.state);
      const cancel = cancellable ? el('button', { type: 'button', class: 'btn btn-link code-agent-update-cancel',
        'aria-label': tr("Отменить обновление · {0}", agent.name) }, tr("Отменить обновление")) : null;
      cancel?.addEventListener('click', () => { cancel.disabled = true; cancelUpdate(agent); });
      const note = update && update.state !== 'complete' && (update.state !== 'current' || current)
        ? el('span', { class: `code-agent-update-status${update.state === 'failed' ? ' error' : ''}` },
          el('span', { role: 'status' }, (update.message && serverMessage(update.message))
            || (update.state === 'current' ? currentMessage
              : update.state === 'waiting' ? waitingWords(update.holds) : UPDATE_WORDS[update.state]) || ''),
          cancel ? ' ' : null, cancel) : phone && available && apk
          ? el('span', { class: 'code-agent-update-status', role: 'status' },
            tr("Доступна новая версия Studio Agent · {0}", agent.latest_version)) : null;
      const remote = el('button', { type: 'button', class: 'btn code-agent-desktop' + (phone ? ' code-agent-screen' : ''),
        title: phone ? tr("Подключиться к экрану телефона") : tr("Подключиться к рабочему столу"),
        'aria-label': phone ? tr("Подключиться к экрану телефона · {0}", agent.name) : tr("Подключиться к рабочему столу · {0}", agent.name),
        'aria-haspopup': 'dialog' });
      remote.append(icon(phone ? 'phoneRemote' : 'remote'));
      remote.addEventListener('click', () => computerClicked(agent.id, phone ? 'screen' : 'desktop'));
      const linux = agent.platform === 'linux';
      const connection = linux && !agent.desktop
        ? el('button', { type: 'button', class: 'btn code-agent-terminal',
          title: tr("Терминал Linux"), 'aria-label': tr("Терминал Linux · {0}", agent.name),
          'aria-haspopup': 'dialog' }, icon('code'))
        : !phone || agent.desktop || agent.bridge_terminal ? remote : null;
      if (linux && !agent.desktop) connection.addEventListener('click', () => computerClicked(agent.id, 'terminal'));
      if ((phone && agent.bridge_terminal) || (linux && agent.desktop)) {
        remote.title = tr("Терминал и экран");
        remote.setAttribute('aria-label', tr("Терминал и экран · {0}", agent.name));
      }
      const seen = !agent.online && Number.isFinite(agent.last_seen)
        ? el('span', { class: 'code-agent-seen muted' }, lastSeenText(agent.last_seen)) : null;
      const install = agent.online && agent.software_versions && agent.claude_installed === false
        && !agent.codex && !agent.opencode && !agent.deepseek && !agent.antigravity && !agent.pi && !agent.studio
        ? el('button', { type: 'button', class: 'btn btn-link code-agent-update-status code-agent-install',
          'aria-haspopup': 'dialog' }, tr('Установить помощника')) : null;
      install?.addEventListener('click', () => computerClicked(agent.id));
      if (seen) row.title = seen.textContent;
      if (agent.shared) row.title = tr("Совместные проекты");
      return el('li', { 'data-id': agent.id, class: 'code-agent-row' }, row,
        ...(ordering ? [moveButton(agent, index, -1), moveButton(agent, index, 1)]
          : agent.shared ? [el('span', { class: 'muted small' }, tr("Совместные"))] :
          [phone && !apk ? null : button, info, connection, install]), seen, note);
    }));
  }

  function paintSelected() {
    for (const row of agentsBox.querySelectorAll('li[data-id]')) {
      const button = row.querySelector('.code-agent');
      if (Number(row.dataset.id) === selected) button.setAttribute('aria-current', 'true');
      else button.removeAttribute('aria-current');
    }
  }

  function paintHere() {
    for (const link of body.querySelectorAll('#code-projects .code-project')) {
      const li = link.closest('li');
      for (const target of [link, link.querySelector('.code-project-name')]) {
        if (shown && shown.aid === selected && li.dataset.pid === shown.pid) target.setAttribute('aria-current', 'page');
        else target.removeAttribute('aria-current');
      }
    }
  }

  function paintCounts() {
    for (const li of body.querySelectorAll('#code-projects li[data-pid]')) {
      const n = count(selected, li.dataset.pid);
      li.querySelector('.code-project-count').textContent = n ? String(n) : '';
      li.querySelector('.code-project-count').title = tr("Открыто вкладок: {0}", n);
      const tasks = [...(activity.get(selected)?.values() || [])].filter((item) => item.project === li.dataset.pid);
      for (const kind of ['running', 'asking', 'unread']) {
        const badge = li.querySelector(`.code-project-state.${kind}`);
        const total = tasks.filter((item) => codeActivityState(item) === kind).length;
        badge.hidden = !total;
        badge.textContent = String(total);
        const label = kind === 'asking' ? tr("Требуют вашего ответа: {0}", total)
          : kind === 'unread' ? tr("Завершены, не прочитаны: {0}", total) : tr("В работе: {0}", total);
        badge.title = label;
        badge.setAttribute('aria-label', label);
      }
      const list = li.querySelector('.code-project-sessions');
      const old = new Map([...list.querySelectorAll(':scope > a[data-chat]')].map((node) => [node.dataset.chat, node]));
      for (const item of tasks) {
        let link = old.get(item.chat);
        if (!link) {
          link = el('a', { 'data-chat': item.chat, href: `#/code/${selected}/${item.project}/${item.chat}` });
          link.addEventListener('click', chose);
          list.append(link);
        }
        old.delete(item.chat);
        const kind = codeActivityState(item);
        link.dataset.state = kind;
        const title = item.title || tr("Сессия");
        const status = codeActivityLabel(item);
        const engine = kind === 'running' && codeActivityEngine(item);
        const label = engine ? `${status} · ${engine}` : status;
        link.title = `${title} · ${label}`;
        link.setAttribute('aria-label', link.title);
        link.replaceChildren(el('span', { class: 'code-session-name' }, title),
          el('span', { class: 'code-session-state' }, label));
      }
      for (const link of old.values()) link.remove();
      // «Отметить прочитанными» (D2): только ревизии, показанные здесь; новое завершение останется непрочитанным.
      const unread = tasks.filter((item) => item.unread && typeof item.attention === 'string').length;
      let mark = list.querySelector('.code-project-read');
      if (unread) {
        if (!mark) {
          mark = el('button', { type: 'button', class: 'btn btn-sm code-project-read' });
          const pid = li.dataset.pid;
          mark.addEventListener('click', () => markRead(selected, pid, mark));
        }
        mark.textContent = tr("Отметить прочитанными · {0}", unread);
        mark.disabled = false;
        list.append(mark);
      } else mark?.remove();
      list.hidden = !tasks.length;
    }
  }

  function paintPins() {
    const pins = new Set((get().pins || []).filter((item) => item.aid === selected).map((item) => item.pid));
    let changed = false;
    for (const row of body.querySelectorAll('#code-projects li[data-pid]')) {
      const pinned = String(pins.has(row.dataset.pid));
      if (row.dataset.pinned === pinned) continue;
      changed = true;
      row.dataset.pinned = pinned;
    }
    if (changed) sortProjects();
  }

  /** Компьютер в панели: kind — open (вход, нажатие) или pin (отказ closed справа). */
  function show(aid, kind) {
    createDialog?.close();
    const mine = ++gen;
    if (infoIntent !== aid) infoIntent = null;
    selected = aid;
    paintSelected();
    status.textContent = '';
    summaryError = '';
    retryProjectList = false;
    forcedSummaries.clear();
    footer.hidden = true;
    refreshing?.abort();
    refreshing = null;
    refreshBusy(false);
    const agent = items.find((a) => a.id === aid);
    if (!agent) {
      status.textContent = agentsError;
      mode = 'idle';
      body.replaceChildren();
      return;
    }
    if (!agent.online) {
      offline();
      return;
    }
    mode = 'loading';
    body.replaceChildren();               // прежний список или поле PIN до ответа не остаётся
    if (kind === 'pin' && agent.has_pin) showPin(mine, agent);
    else openIt(mine, agent, kind === 'open');
  }

  function offline() {
    refreshing?.abort();
    summaries.delete(selected);
    checked.delete(selected);
    footer.hidden = true;
    mode = 'offline';
    body.replaceChildren(el('p', { id: 'code-offline', class: 'muted code-offline' }, OFFLINE));
  }

  function refused(err) {
    retryProjectList = transientFailure(err) || err?.code === 'offline';
    const agent = items.find((a) => a.id === selected);
    if (retryProjectList && !agent?.shared && body.querySelector('#code-projects')) {
      mode = 'projects';
      status.textContent = err.code === 'offline' ? OFFLINE : words(err);
      return;
    }
    mode = 'error';
    footer.hidden = true;
    if (err?.code === 'offline') offline();
    else {
      body.replaceChildren();
      status.textContent = words(err);
    }
  }

  async function openIt(mine, agent, resume = false) {
    let finish;
    const own = { aid: agent.id, done: new Promise((ok) => { finish = ok; }) };
    opening = own;
    let ok = true;                // false — только «нужен PIN»: прочие отказы правая часть получит от моста сама
    let found = null;
    try {
      if (resume) {
        try {
          found = await list(agent.id, true);
        } catch (err) {
          if (err.code !== 'closed') throw err;
        }
      }
      if (!alive || mine !== gen) return;
      if (found === null) await api('POST', `/api/code/agents/${agent.id}/open`, { pin: null });
    } catch (err) {
      ok = err.code !== 'pin_needed' && err.code !== 'pin_locked';
      if (!alive || mine !== gen) return;
      if (err.code === 'pin_needed') showPin(mine, agent);
      else if (err.code === 'pin_locked') {
        mode = 'error';
        status.textContent = PIN_LOCKED;
      } else refused(err);
      return;
    } finally {
      if (opening === own) opening = null;
      finish(ok);
    }
    if (!alive || mine !== gen) return;
    opened(agent.id);
    resumeUpdate(agent.id);
    projects(mine, agent, found);
  }

  async function projects(mine, agent, found = null, passive = false) {
    const force = refreshRequested && !refreshedAgents.has(agent.id) && !forcedSummaries.size;
    if (force) found = null;
    try {
      if (found === null) found = await list(agent.id, true, force, passive);
    } catch (err) {
      if (err.code === 'closed' && alive && mine === gen) {
        if (agent.has_pin) show(agent.id, 'pin');
        else await openIt(mine, agent);
        return;
      }
      if (alive && mine === gen) {
        refused(err);
      }
      return;
    }
    if (!alive || mine !== gen) return;
    mode = 'projects';
    if (retryProjectList) {
      status.textContent = '';
      if (summaryError === OFFLINE) summaryError = '';
    }
    retryProjectList = false;
    if (force) {
      if (agent.project_summary) for (const p of found) forcedSummaries.add(p.pid);
    }
    if (forcedSummaries.size) {
      const available = new Set(found.map((p) => p.pid));
      for (const pid of forcedSummaries) if (!available.has(pid)) forcedSummaries.delete(pid);
    }
    if (refreshRequested && !forcedSummaries.size) refreshedAgents.add(agent.id);
    if (passive) opened(agent.id);
    if (body.querySelector('#code-projects') && JSON.stringify(found) === JSON.stringify(projectItems)) {
      showComputer();
      await refreshSummaries(mine, agent, passive);
      return;
    }
    projectItems = found;
    codeSizes = new Map();
    for (const p of found) {
      const bytes = summaries.get(agent.id)?.get(p.pid)?.code_bytes ?? p.last_code_bytes;
      if (Number.isSafeInteger(bytes)) codeSizes.set(p.pid, bytes);
    }
    const rows = found.map((p) => {
      const link = el('a', { class: 'code-project-name', title: p.name, href: `#/code/${agent.id}/${p.pid}` }, p.name);
      const mirrors = el('button', { type: 'button', class: 'code-project-mirror-count' });
      paintMirrorCount(mirrors, p.mirror_count);
      projectPopupTrigger(mirrors, MIRROR_POPUP_ID, () => {
        treeMirrors?.unmount();
        treeMirrors = projectMirrors(host, null, agent.id, { ...p, capable: agent.project_mirror });
        treeMirrors.open(mirrors);
      });
      const row = el('div', { class: 'code-project' },
        el('span', { class: 'code-project-heading' },
          el('span', { class: 'code-project-title' },
            link,
            el('span', { class: 'code-project-metrics' }, el('span', { class: 'code-project-journals' }), mirrors)),
          el('span', { class: 'code-project-state running', hidden: true }),
          el('span', { class: 'code-project-state asking', hidden: true }),
          el('span', { class: 'code-project-state unread', hidden: true }),
          el('span', { class: 'code-project-count' })),
        el('span', { class: 'code-project-shared', hidden: !p.shared }, tr("Общий доступ")),
        el('span', { class: 'code-project-summary' }));
      link.addEventListener('click', (event) => {
        if (shown && shown.aid === agent.id && shown.pid === p.pid && !event.ctrlKey && !event.metaKey
          && !event.shiftKey && !event.altKey) event.preventDefault();
        chose();
      });
      row.addEventListener('click', (event) => {
        if (event.defaultPrevented || event.button !== 0 || event.target.closest('a, button, input, select, textarea')
          || window.getSelection()?.toString()) return;
        link.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true, view: window,
          ctrlKey: event.ctrlKey, metaKey: event.metaKey, shiftKey: event.shiftKey, altKey: event.altKey }));
      });
      const li = el('li', { 'data-pid': p.pid }, row, el('div', { class: 'code-project-sessions', hidden: true }));
      if (agent.platform === 'android') {
        li.classList.add('code-phone-project');
        row.querySelector('.code-project-metrics').remove();
        const description = p.virtual ? tr("Приложения, экран и диагностика")
          : !p.available ? tr("Папка недоступна · чаты сохранены")
          : p.edit ? tr("Папка · чтение и запись") : p.upload ? tr("Папка · чтение и добавление") : tr("Папка · только чтение");
        row.querySelector('.code-project-summary').textContent = description;
        if (agent.android_projects && !agent.shared && !p.virtual) {
          const remove = el('button', { type: 'button', class: 'icon-btn code-phone-remove',
            title: tr("Убрать проект"), 'aria-label': tr("Убрать проект «{0}»?", p.name), 'aria-haspopup': 'dialog' }, icon('trash'));
          remove.addEventListener('click', () => changeProject(p));
          row.append(remove);
        }
      }
      paintSummary(li, summaries.get(agent.id)?.get(p.pid));
      return li;
    });
    body.replaceChildren(el('ul', { id: 'code-projects', class: 'code-projects' }, ...rows));
    observer.disconnect();
    for (const row of rows) observer.observe(row);
    paintCounts();
    paintPins();
    paintHere();
    footer.hidden = false;
    newProject.hidden = !(agent.platform === 'android' ? agent.android_projects : agent.project_create) || !!agent.shared;
    filterProjects();
    showComputer();
    sortProjects();
    refreshActivity();
    await refreshSummaries(mine, agent, passive);
  }

  function showPin(mine, agent) {
    createDialog?.close();
    summaries.delete(agent.id);
    checked.delete(agent.id);
    forcedSummaries.clear();
    retryProjectList = false;
    summaryError = '';
    status.textContent = '';
    footer.hidden = true;
    mode = 'pin';
    footer.hidden = true;
    const input = computerPin({ id: 'code-pin-input', 'aria-label': tr("PIN компьютера") });   // вне <form>: ui.js
    const go = el('button', { id: 'code-pin-open', class: 'btn btn-accent', type: 'button' }, tr("Открыть"));
    const error = el('p', { id: 'code-pin-error', class: 'error', 'aria-live': 'polite' });
    const box = el('div', { id: 'code-pin', class: 'code-pin', role: 'group', 'aria-label': tr("PIN компьютера"), 'data-id': agent.id },
      el('h2', {}, tr("PIN компьютера")), el('p', { class: 'muted code-pin-name' }, agent.name),
      el('div', { class: 'code-pin-row' }, input, go), error);
    go.addEventListener('click', send);
    input.addEventListener('keydown', (event) => {
      if (event.key !== 'Enter' || event.isComposing) return;
      event.preventDefault();
      send();
    });
    async function send() {
      if (go.disabled || !input.value) return;
      const pin = input.value;
      go.disabled = true;
      error.textContent = '';
      try {
        await api('POST', `/api/code/agents/${agent.id}/open`, { pin });
        if (!alive || mine !== gen) return;
        mode = 'loading';
        body.replaceChildren();
        opened(agent.id);
        resumeUpdate(agent.id);
        projects(mine, agent);
        return;
      } catch (err) {
        if (!alive || mine !== gen) return;
        const left = err.detail && err.detail.left;
        if (err.code === 'pin') error.textContent = Number.isInteger(left) ? tr("Неверный PIN — {0}", attemptsLeft(left)) : tr("Неверный PIN");
        else if (err.code === 'pin_locked') error.textContent = PIN_LOCKED;
        else if (err.code === 'offline') error.textContent = OFFLINE;
        else error.textContent = words(err);
      } finally {
        input.value = '';
        go.disabled = false;
      }
      input.focus();
    }
    body.replaceChildren(box);
    input.focus();
  }

  /** Выбор и pin ждут списка компьютеров; выбранный при входе их не перебивает. */
  async function settled() {
    pending += 1;
    try {
      await loaded;
    } finally {
      pending -= 1;
    }
    return alive;
  }

  function focusPin() {
    const input = body.querySelector('#code-pin-input');
    if (input) input.focus();
  }

  function rereadProjects(agent, passive = false) {
    mode = 'loading';
    refreshing?.abort();
    refreshing = null;
    refreshBusy(false);
    return projects(++gen, agent, null, passive);
  }

  async function select(aid) {
    if (!(await settled())) return;
    aid = Number(aid);
    const agent = items.find((a) => a.id === aid);
    if (agent && aid === selected && mode === 'projects') {
      rereadProjects(agent);
      return;
    }
    if (aid === selected && (mode === 'pin' || mode === 'loading')) {
      focusPin();
      return;
    }
    if (get().panel !== aid) act('panel', { aid });
    if (!agent || !agent.online) {        // не на связи по прежнему списку — вдруг уже на связи
      loaded = readAgents();
      await loaded;
      if (!alive) return;
    }
    show(aid, 'open');
  }

  async function pin(aid) {
    if (!(await settled())) return;
    aid = Number(aid);
    if (aid === selected && (mode === 'pin' || mode === 'loading')) {     // идущий open сам придёт в opened или в поле
      focusPin();
      return;
    }
    const agent = items.find((a) => a.id === aid);
    if (!agent || !agent.online) {
      loaded = readAgents();
      await loaded;
      if (!alive) return;
    }
    show(aid, 'pin');
  }

  /** Можно ли правой части идти к мосту за этим компьютером: панель его открывает — дождаться итога; он ждёт PIN — нет
   * (правая часть сразу ведёт к полю, без запроса и отказа closed); прочее — да, отказ скажет сам мост. */
  async function ready(aid) {
    await loaded;
    aid = Number(aid);
    if (!alive || selected !== aid) return true;
    if (opening && opening.aid === aid) return opening.done;
    return mode !== 'pin';
  }

  return {
    visible,
    androidRelease: () => apk,
    programs: computerClicked,
    search() { sortPopup.open(); search.focus({ preventScroll: true }); },
    /** После конца задания, не по действию владельца: фоновая просьба, срок PIN компьютера не продлевает. */
    async updateSummary(aid, pid) {
      const agent = items.find((a) => a.id === Number(aid));
      if (!agent?.project_summary || selected !== Number(aid)) return;
      const mine = gen;
      try {
        const query = new URLSearchParams({ refresh: 'true' });
        const withMessage = sort.value === 'last_message';
        if (sort.value === 'code_bytes') query.set('code_size', 'true');
        if (withMessage) query.set('last_message', 'true');
        const data = await api('GET', `/api/code/agents/${aid}/projects/${pid}/summary?${query}`, undefined,
          { headers: { 'x-studio-passive': '1' } });
        if (!alive || mine !== gen) return;
        if (Number.isSafeInteger(data.code_bytes)) codeSizes.set(pid, data.code_bytes);
        const details = summaries.get(selected);
        if (withMessage && !('last_message' in data)) data.last_message = details?.get(pid)?.last_message ?? null;
        details?.set(pid, { ...data, readAt: performance.now() });
        const row = body.querySelector(`li[data-pid="${pid}"]`);
        if (row) paintSummary(row, data);
        sortProjects();
      } catch {
        // Оставляем последнюю сводку до очередного обновления панели.
      }
    },
    select,
    pin,
    ready,
    here(aid, pid) {
      shown = aid === null ? null : { aid: Number(aid), pid };
      paintHere();
    },
    refresh: paintCounts,
    sharing(aid, pid, shared) {
      if (selected !== Number(aid)) return;
      const project = projectItems.find((p) => p.pid === pid);
      if (project) project.shared = shared;
      const badge = body.querySelector(`li[data-pid="${pid}"] .code-project-shared`);
      if (badge) badge.hidden = !shared;
    },
    agents: () => loaded.then((got) => (known ? items : got)),
    unmount() {
      splitter.disconnect();
      alive = false;
      createDialog?.close();
      treeMirrors?.unmount();
      host.removeEventListener('studio-code-mirror-count', mirrorCountChanged);
      sortPopup.close();
      observer.disconnect();
      cancelAnimationFrame(summaryFrame);
      for (const controller of requests) controller.abort();
      clearTimeout(updateTimer);
      document.removeEventListener('studio-code-snapshot', onSnapshot);
      document.removeEventListener('visibilitychange', onVisibility);
      gen += 1;
      unsubscribe();
      for (const viewer of viewers.values()) viewer.unmount();
      root.remove();
    },
  };
}
