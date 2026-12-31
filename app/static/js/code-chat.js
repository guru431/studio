import { isSectionLocked, onSectionClear } from './section-clear.js';
import { locale, message, tr } from './i18n.js';
import { opencodeView } from './code-opencode.js';
import { deepseekView } from './code-deepseek.js';
/* Чат Claude Code (#/code/<aid>/<pid>/<chat>) — спека 2026-10-28-studio-claude-code-design 6.6 и 6.10,
 * протокол канала §4 (history, turn, watch, answer, stop) и §7 (события).
 *
 * chatView(host, { aid, pid, chat, agent, project, origin, fresh, closed, gone, openFile }) → { unmount() }:
 * - закрытие — крестик вкладки; история отвечает 404
 *   not_found (сессии на машине нет, студия её не заводила) — gone() вместо слов (вкладка уходит сама);
 * - лента #code-feed — хвост 12 сообщений (GET …/chats/<chat>), «Показать раньше» (#code-more) —
 *   страницы по 30 сообщений;
 *   предыдущая (before = start); сообщения — .code-msg.user (текст как есть) и .code-msg.assistant
 *   (текст markdown.js и свёрнутые details.code-step в хронологическом порядке);
 * - сразу за историей — поток live: idle — ничего, snapshot — всё состояние идущего хода вместо прежнего
 *   хвоста; «Отправить» — поток turn; события text, step, result, ask (карточка .code-ask; у вопроса — ещё
 *   «Свой ответ»), asked (карточка уходит), done (stopped — «Ход прерван», error — «Ошибка: …» или «Ошибка»;
 *   done раньше снимка — ход кончился между watch и снимком: история заново);
 * - хода нет и страница видна — live раз в IDLE_POLL_SEC: ход, начатый в другой вкладке, на другом устройстве
 *   или в VS Code, страница увидит; не дольше IDLE_POLL_FOR_SEC после действия владельца в чате — опрос
 *   продлевает открытость компьютера (протокол §3), и забытая вкладка держала бы его открытым вечно;
 * - во время хода — steer; чужое окно сначала забирает управление через claim. Codex/Claude получают
 *   уточнение в текущем клиенте, OpenCode и DeepSeek Harness — очередь до конца ответа (QUEUE_ONLY). Отказ turn 409 running и 504 timeout — live;
 * - offline (событие или 409, и у «Отправить») — «Компьютер пропал со связи — жду его»; live без компьютера
 *   ждёт online. При обрыве связи live переподключается на месте и после idle или snapshot сверяет историю
 *   в фоне. Ошибка загрузки истории — слова и «Повторить» (#code-reload) в строке статуса; временные сбои
 *   повторяются через RETRY_MS, пока страница видна;
 *   closed (событие или 409) — closed() из code.js: к панели PIN этого компьютера, после
 *   PIN — снова сюда; ответ, пришедший после ухода с чата, никуда не уводит;
 * - страница ушла с экрана — свой поток она снимает (push от сервера уходит, только если чат никто не
 *   смотрит), вернулась — снова live: снимок догонит ход, ход на машине от этого не прерывается.
 * Модель и усилие: первый пункт — «по умолчанию» (null — прежние модель и усилие чата, протокол §4). Выбор
 * учётки — из me.code_defaults, подставляется только в новый чат (fresh — заведён
 * «Новым чатом» в этом окне, или история пуста), пока выбор не трогали; существующий начинает с «по умолчанию».
 * Черновик текста — в текущей вкладке по чату (drafts): перезагрузка и уход к PIN его сохраняют; снимается, когда ход
 * принят — идущий запрос «Отправить» ни уход с экрана, ни уход с чата не обрывают, поток снимается после ответа. Текст поля —
 * в sessionStorage вкладки (dialog-drafts.js) до отправки, блокировки, выхода или страницы входа; ленты там нет. Текст машины —
 * только textContent и markdown.js. */
import { api as request, me, transientFailure, unknownOutcome } from './api.js';
import { icon, iconButton } from './icons.js';
import { canDelete, canRename, deleteChat, renameChat } from './code-chat-manage.js';
import { ACCESS, ENGINE_NAMES, NATIVE_ACCESS_ONLY, QUEUE_ONLY, STUDIO_DEFAULTS, USAGE_BY_MODEL, accessChoices, accessLabel, fillEfforts, engineHas } from './code-options.js';
import { picker as choice } from './picker.js';
import { enterSends, fieldBox, fitText } from './field.js';
import { renderMarkdown, renderMarkdownInto, renderNodesInto } from './markdown.js';
import { readSSE } from './sse.js';
import { button, el, field as labeledField, focusDesktop, openDialog, words } from './ui.js';
import { requestCopyButton, requestPaste } from './request-clipboard.js';
import { historyPrompt, promptFiles, readAttachment, rememberPrompt } from './code-prompts.js';
import { usageView } from './code-usage.js';
import { turnMetrics } from './turn-metrics.js';
import { contextView } from './code-context.js';
import { changeView } from './code-diff.js';
import { progressView } from './code-progress.js';
import { changesView } from './code-changes.js';
import { withFollowups } from './code-followups.js';
import { fileHints } from './code-autocomplete.js';
import { queueView } from './code-queue.js';
import { distanceFromEnd } from './feed.js';
import { subagentView } from './code-subagents.js';
import { taskNotice } from './code-task-notice.js';
import { projectFilePath } from './code-file-links.js';
import { visualizationsView } from './code-visualizations.js';
import { shareMenu } from './chat-share.js';
import { menuItem, popupMenu } from './menu.js';
import { fixedStatus, statusActions } from './status-bar.js';
import { messageNav } from './message-nav.js';
import { historyImages } from './code-chat-images.js';
import { commandsView } from './code-commands.js';
import { agentSources, sourcesView } from './session-sources.js';
import { WINDOW } from './code-window.js';
import { AGENT_DRAFTS, draftStore } from './dialog-drafts.js';
import { codeActivity, refreshCodeActivity } from './code-activity.js';
import { attachCounts, countRefusal, IMAGE_TYPES } from './code-attach-limits.js';
import { findView } from './code-find.js';
import { answerTools } from './code-answer-tools.js';
import { quoteChip, selectionQuote } from './quote.js';
import { messageMenu, userMessageActions } from './message-menu.js';
import { agentSkills } from './code-skills.js';
import { fileDrop } from './chat-drop.js';

const WAITING = tr("Компьютер пропал со связи — жду его");
const SHARED = tr("Чат начат вне Studio. Если он ещё открыт в другом приложении, пишите только в одном месте, чтобы ответы не перемешались.");
const STOPPED = tr("Ход прерван");
const INSTEAD = tr("Что сделать вместо этого (необязательно)");
const OWN = tr("Свой ответ");
const OWN_MAX = 2000;            // claude_code.ANSWER_MAX
const DEFAULT = tr("Загрузка…");
const RETRY_MS = 5000;           // повтор live, пока компьютера нет
const AGAIN_MS = 1000;           // поток кончился без конца хода (предел прокси, сеть) — снова live
const IDLE_POLL_SEC = 20;        // опрос live на простое (тесты подменяют паузу setTimeout)
const IDLE_POLL_FOR_SEC = 1800;  // ... не дольше этого после действия владельца в чате
const PAINT_MS = 80;             // текст хода перерисовывается не чаще
const STICK_PX = 80;             // лента у низа — новое её прокручивает
// Codex can double the backslashes in a quoted Windows executable path.
const WINDOWS_POWERSHELL = /^\s*(?:&\s*)?(["']?)[a-z]:[\\/]{1,2}windows[\\/]{1,2}system32[\\/]{1,2}windowspowershell[\\/]{1,2}v1\.0[\\/]{1,2}powershell\.exe\1(?=\s|$)/i;
const POWERSHELL_COMMAND = /^(powershell(?:\s+-(?:NoExit|NoLogo|NoProfile|NonInteractive|Sta|Mta))*)\s+-Command(?=\s|$)/i;
const FILE_TOOLS = new Set(['Read', 'Edit', 'Write']);
// Пределы вложений, МиБ: мост с hello.large_attachments (0.22.1+) — 10 на файл и 30 на сообщение, старый — 5 и 8
// (сервер, claude_code.py, отказал бы уже после загрузки всего сообщения).
const attachLimits = (agent) => agent?.large_attachments ? { file: 10, total: 30 } : { file: 5, total: 8 };
const MIB = 1024 * 1024;

/** Черновики чатов (`${aid}/${chat}`). Смена «есть черновик / нет» — событие
 * `studio-code-draft` { key, draft } на document: по нему вкладка показывает ✎ (code.js, code-tabs.js). */
class Drafts extends Map {
  set(key, value) {
    const had = hasDraft(key);
    super.set(key, value);
    announceDraft(key, had);
    return this;
  }

  delete(key) {
    const had = hasDraft(key);
    const out = super.delete(key);
    announceDraft(key, had);
    return out;
  }
}
function hasDraft(key) {
  return drafts.has(key) || imageDrafts.has(key);
}
function announceDraft(key, had) {
  if (had !== hasDraft(key)) document.dispatchEvent(new CustomEvent('studio-code-draft', { detail: { key, draft: !had } }));
}
const agentDrafts = draftStore(AGENT_DRAFTS);
const drafts = new class extends Drafts {
  set(key, value) {
    if (isSectionLocked('code')) return this;
    const receipt = sendIds.get(key);
    agentDrafts.save(key, value, receipt?.value === value.trim() && !receipt.images.length ? receipt.id : null);
    return super.set(key, value);
  }
  delete(key) {
    agentDrafts.save(key, '');
    return super.delete(key);
  }
}();
const imageDrafts = new Drafts();  // вложения черновика живут в памяти страницы
const draftTitles = new Map();
const historyCache = new Map(); // последние 12 историй, только память этой страницы
const completedAnswers = new Map(); // модель и время ответов Codex, которые thread/read мог пропустить
document.addEventListener('studio-code-clear', () => {
  historyCache.clear();
  completedAnswers.clear();
});
const pendingInputs = new Map(); // до подтверждения, что CLI принял исходное задание
document.addEventListener('studio-before-auto-refresh', event => {
  const keys = new Set(imageDrafts.keys());
  for (const [key, pending] of pendingInputs) if (pending.images.length) keys.add(key);
  for (const key of keys) {
    event.detail?.add('code', tr("Неотправленные вложения · {0}", draftTitles.get(key) || key.slice(key.indexOf('/') + 1)));
    event.preventDefault();
  }
});
/** Квитанции отправки (`${aid}/${chat}` → { id, value, images }): исход не известен (обрыв связи) — тот же текст и
 * те же картинки уходят с тем же `request_id`, и сервер второй раз ход не начнёт; правка — новый id. */
const sendIds = new Map();
// Блокировка очищает текст, вложения и квитанции отправки.
function clearDrafts() {
  for (const key of [...drafts.keys()]) drafts.delete(key);
  for (const key of [...imageDrafts.keys()]) imageDrafts.delete(key);
  draftTitles.clear();
  pendingInputs.clear();
  queuedInputs.clear();
  sendIds.clear();
}
onSectionClear('code', clearDrafts);
const queuedInputs = new Map(); // принятые OpenCode уточнения до передачи в CLI

function attachmentBody(items) {
  const images = items.filter((i) => IMAGE_TYPES.has(i.mime)).map(({ mime, data }) => ({ mime, data }));
  const attachments = items.filter((i) => !IMAGE_TYPES.has(i.mime)).map(({ name, mime, data }) => ({ name, mime, data }));
  return { ...(images.length ? { images } : {}), ...(attachments.length ? { attachments } : {}) };
}

/** Краткий ввод шага. Для системного PowerShell отделяет запуск оболочки от команды. */
function preview(input) {
  let launcher = '';
  let text = '';
  if (typeof input?.command === 'string') {
    text = input.command.replace(WINDOWS_POWERSHELL, 'powershell');
    const invocation = text !== input.command ? POWERSHELL_COMMAND.exec(text) : null;
    if (invocation) {
      launcher = `${invocation[1].replace(/\s+/g, ' ')} -c`;
      text = text.slice(invocation[0].length);
    }
  } else if (input && Object.keys(input).length) {
    const first = Object.values(input).find((v) => typeof v === 'string');
    text = first ?? JSON.stringify(input);
  }
  return { launcher, text: text.replace(/\s+/g, ' ').trim() };
}

export function chatView(host, { aid, pid, chat, agent, project, origin, fresh = false, engine = 'claude', closed: toPin, gone,
  openFile, git, gitAction = null, taskDone, forked, verify = null, onReady = null, title = null, readonly = false, renamed = null,
  separateCopy = null, startText = null, startSkill = null, verifyWith = null, sharedProject = false }) {
  const api = (method, path, body, options = {}) => request(method, path, body,
    { ...options, headers: { ...options.headers, 'x-studio-window': WINDOW } });
  const url = `/api/code/agents/${aid}/projects/${pid}/chats/${chat}`;
  const endpoint = (tail = '') => `${url}${tail}${engine !== 'claude' ? `?engine=${engine}` : ''}`;
  const assistant = ENGINE_NAMES[engine];
  const childSessions = engine !== 'deepseek' && !NATIVE_ACCESS_ONLY.has(engine)
    && (engine !== 'opencode' || !!agent?.opencode_features);
  const canListSubtasks = childSessions || engine === 'antigravity' && !sharedProject && !agent?.shared
    && engineHas(agent, engine, 'subagents');
  const branching = !!agent?.chat_fork && (childSessions || engineHas(agent, engine, 'fork'));
  const forkBeforeMessage = branching && (childSessions || engineHas(agent, engine, 'fork_point'));
  const canRevertPrompt = !readonly && !sharedProject && !agent?.shared && engine === 'codex' && agent?.codex_prompt_revert;
  const queueOnly = QUEUE_ONLY.has(engine) && !engineHas(agent, engine, 'steer');
  const draftKey = `${aid}/${chat}`;
  const saved = agentDrafts.saved()[draftKey];
  if (saved && !drafts.has(draftKey)) {
    if (saved.receipt) sendIds.set(draftKey, { id: saved.receipt, value: saved.text.trim(), images: [] });
    drafts.set(draftKey, saved.text);
  }
  const historyKey = `${me.id}/${aid}/${pid}/${engine}/${chat}`;
  const workspace = document.getElementById('view');
  const scroller = el('div', { id: 'code-chat-scroll', class: 'code-chat-scroll', tabindex: '0',
    role: 'region', 'aria-label': tr("Лента чата") });
  const visualizations = visualizationsView(host, { aid, pid, supported: agent.visualizations, images: agent.visualization_images,
    closed });
  const fileLinks = { resolve: (href) => projectFilePath(href, agent, project), open: openFile,
    visualization: visualizations.open };
  let alive = true;
  let touched = false;           // выбор модели или усилия меняли в этом чате
  let controller = null;         // поток (turn или live), который читает страница
  let retry = null;              // таймер следующего live
  let historyRetry = null;
  let stateRetry = null;
  let reconnecting = false;
  let liveError = null;
  let running = false;
  let sending = false;
  let composing = false;         // текст навыка ещё грузится: отправка заперта
  let resolving = true;
  let historyLoading = true;
  let settingsReady = !agent?.chat_state;
  let stateError = null;
  let stateRequest = null;
  let adding = false;
  let images = imageDrafts.get(draftKey) || [];
  let turn = null;               // ответ идущего хода: узлы, текстовые сегменты и модели шагов
  let start = 0;                 // номер первого показанного сообщения истории
  let paintTimer = null;
  let acted = Date.now();        // последнее действие владельца в чате (открыл, вернулся, ввёл, ответил)
  let foreign = false;
  let external = false;
  let waitingForRelease = false;
  let claimTimer = null;
  let claiming = false;
  let historyEmpty = false;
  let accessFixed = false;       // DeepSeek Harness: права чата заданы при создании (settings.access_fixed)
  const stepData = new WeakMap();
  const stepPaint = new WeakMap();
  const messageViews = new WeakMap();
  const prompts = new WeakMap();
  const pendingPaints = new Set();
  let historyRevision = 0;
  let completedTurns = 0;        // ответ из истории может прийти уже после done в live
  let opened = false;            // история хоть раз загрузилась (и запрошено состояние сессии)
  let loadError = null;          // слова последней ошибки загрузки в строке статуса
  let renderedHistory = null;    // снимок и узлы хвоста: неизменившаяся история сохраняет раскрытие и выделение
  let attention = null;
  let markingRead = false;
  let interactions = 0;
  const interacted = () => { interactions += 1; };
  for (const event of ['pointerdown', 'wheel', 'keydown']) workspace?.addEventListener(event, interacted, { passive: true });
  const followups = new Map();
  const sentFollowups = new Set();
  const unsentFollowups = new Set();

  const status = el('p', { id: 'code-status', class: 'error', 'aria-live': 'polite' });
  const defaultsNotice = el('p', { id: 'code-defaults-notice', class: 'muted', role: 'status', hidden: true },
    tr("Часть умолчаний недоступна на этом компьютере — выберите модель и усилие в чате"));
  function showStatus(message, error = true) {
    status.classList.toggle('error', error);
    status.classList.toggle('muted', !error);
    status.textContent = message;
  }
  const more = el('button', { type: 'button', id: 'code-more', class: 'btn btn-sm code-more', hidden: true, disabled: true },
    tr("Показать раньше"));
  const feed = el('div', { id: 'code-feed', class: 'code-feed' });
  const historyNotice = el('p', { id: 'code-history-notice', class: 'code-shared-note', role: 'status', hidden: true },
    tr("Историю этой версии DeepSeek Harness студия пока не читает"));
  const pictures = historyImages(scroller, feed, { api, endpoint, closed: () => closed() });
  const find = findView(host, { scroller, feed, earlier: () => loadEarlier(), hasEarlier: () => start > 0 });
  const nav = messageNav({ scroller, feed, heading: () => title || assistant, stuck, ready: () => !historyLoading,
    search: find.button, hideLabel: tr("Скрыть все команды"),
    earlier: { has: () => start > 0, busy: () => more.disabled, load: () => loadEarlier() },
    act: () => { interacted(); acted = Date.now(); }, follow: (on) => { followTail = on; }, change: grow });
  const text = el('textarea', { id: 'code-text', rows: '1', 'aria-label': tr("Задание"),
    placeholder: tr("Задание…"), maxlength: '100000' });
  const catalog = engine === 'claude' ? agent : agent?.[engine];
  const models = Array.isArray(catalog?.models) ? catalog.models : [];
  const displayModel = (id) => ((engine === 'deepseek' || NATIVE_ACCESS_ONLY.has(engine))
    && models.find((item) => String(item.id) === id)?.label) || id;
  const model = el('select', { id: 'code-model', class: 'chip' }, el('option', { value: '' }, DEFAULT),
    ...models.map((m) => el('option', { value: String(m.id) }, String(m.label || m.id))));
  const effort = el('select', { id: 'code-effort', class: 'chip' }, el('option', { value: '' }, DEFAULT));
  const phone = agent?.platform === 'android';
  const rights = phone ? [['confirm', tr("С подтверждением")], ['observe', tr("Наблюдение")], ['auto', tr("Автоматически")],
    ...(agent.android_system ? [['system', tr("Системный")]] : [])]
    : accessChoices(engine, engineHas(agent, engine, 'rights'), !!agent?.shared);
  const access = el('select', { id: 'code-access', class: 'chip', 'aria-label': tr("Права доступа") },
    el('option', { value: '' }, phone ? tr("С подтверждением") : DEFAULT), ...rights.map(([value, label]) =>
      el('option', { value }, label)));
  const delivery = el('select', { id: 'code-delivery', class: 'chip code-delivery',
    'aria-label': tr("Когда передать сообщение") },
    el('option', { value: 'steer' }, tr("Уточнить сейчас")), el('option', { value: 'queue' }, tr("После текущей задачи")));
  const picks = new Map();
  const metrics = turnMetrics('code-turn-metrics');
  const context = contextView(host, { chat, engine, project,
    messages: () => feed.querySelectorAll('.code-msg').length, onCache: metrics.cache });
  const contextBox = context.button;
  let effectiveModel = '';
  let effectiveEffort = DEFAULT;
  function updateEfforts(value = effort.value) {
    fillEfforts(effort, [catalog], model.value || effectiveModel, effectiveEffort, { value });
  }
  const canReadUsage = !['pi', 'studio'].includes(engine) && (engine !== 'antigravity' || agent?.antigravity_usage);
  const usage = usageView(host, { aid, engine, supported: agent?.subscription_usage && canReadUsage, shared: !!agent?.shared,
    canReset: engine === 'claude' ? agent?.claude_usage_reset : agent?.usage_reset,
    model: () => model.value || effectiveModel || catalog?.defaults?.model || '' });
  if (!canReadUsage) usage.button.hidden = true;
  const changedFiles = changesView(host, {
    relative: (path) => projectFilePath(path.replaceAll('%', '%25').replaceAll('#', '%23'), agent, project),
    windows: agent?.platform === 'win32', openFile, closed,
    compare: (path) => api('POST', `/api/code/agents/${aid}/projects/${pid}/git/compare`, { path }),
  });
  function paintChangedFiles() {
    const latest = [...feed.children].findLast((node) => node.classList.contains('assistant'));
    changedFiles.update(messageViews.get(latest)?.progress.changes());
  }
  let hasGit = false;
  const unsubscribeGit = git?.subscribe(({ data }) => {
    hasGit = !!data;
    changedFiles.git(data);
  });

  const profileDefaults = me?.code_defaults?.[engine] || {};
  const savedDefaults = engine === 'studio' ? { ...profileDefaults,
    effort: profileDefaults.effort ?? STUDIO_DEFAULTS.effort,
    access: profileDefaults.access ?? STUDIO_DEFAULTS.access } : profileDefaults;
  let usingDefaults = false;
  /** Умолчания учётки — в новый чат, пока свой выбор не тронут. */
  function applyDefaults() {
    if (touched) return;
    usingDefaults = true;
    if (models.some((m) => String(m.id) === savedDefaults.model)) model.value = savedDefaults.model;
    updateEfforts(savedDefaults.effort);
    if (!phone && [...access.options].some(({ value }) => value === savedDefaults.access)) access.value = savedDefaults.access;
    paintPicks();
  }

  if (fresh) applyDefaults();
  else updateEfforts();
  const send = el('button', { type: 'submit', id: 'code-send', class: 'btn btn-accent composer-go',
    'aria-label': tr("Отправить"), title: tr("Отправить") }, el('span', { class: 'go-label' }, tr("Отправить")));
  const stop = el('button', { type: 'button', id: 'code-stop', class: 'btn composer-go composer-stop', hidden: true,
    'aria-label': tr("Остановить"), title: tr("Остановить") }, el('span', { class: 'go-label' }, tr("Остановить")));
  let stopping = false;
  send.prepend(icon('send', 'ico go-icon'));
  stop.prepend(icon('stop', 'ico go-icon'));
  const activityText = el('span', {}, tr("Нет активной задачи"));
  const activity = el('div', { id: 'code-activity', class: 'code-activity', role: 'status',
    'aria-live': 'polite', 'aria-atomic': 'true', 'data-state': 'idle' },
    el('span', { class: 'code-activity-dot', 'aria-hidden': 'true' }), activityText);
  const activeTools = new Map();
  const reloadButton = el('button', { type: 'button', id: 'code-reload', class: 'btn btn-sm code-reload', hidden: true,
    'data-keep': '', title: tr("Загрузить чат заново"), 'aria-label': tr("Повторить") }, el('span', { class: 'code-reload-label' }, tr("Повторить")));
  reloadButton.prepend(icon('refresh'));
  reloadButton.addEventListener('click', () => reload());
  const actions = el('div', { class: 'code-chat-actions' });
  const sharing = shareMenu(actions, { id: 'code-share-chat', content: scroller, request: api, failed: (err) => {
    if (err.code === 'closed') closed();
    else showStatus(words(err));
  } });
  sharing.set({ title: typeof title === 'string' ? title : tr("Чат"), share: agent?.shared ? null : endpoint('/share'),
    export: endpoint('/export') });
  let phoneTurn = null, paused = false;
  const pause = el('button', { class: 'btn btn-sm', type: 'button', hidden: true }, tr("Пауза"));
  if (phone) {
    actions.append(pause);
    pause.addEventListener('click', async () => {
      pause.disabled = true;
      try {
        const data = await api('POST', endpoint(paused ? '/resume' : '/pause'), { turn: phoneTurn });
        paused = data.paused;
        pause.textContent = paused ? tr("Продолжить") : tr("Пауза");
      } catch (err) { showStatus(words(err)); } finally { pause.disabled = false; }
    });
  } else actions.append(sharing.button);
  // Мост 0.47.0, владелец компьютера: своё название и удаление сессии (code-chat-manage.js).
  const canManage = agent?.chat_manage && !agent?.shared && !readonly;
  const renamable = canManage && canRename({ engine }, agent);
  const deletable = canManage && canDelete({ engine, origin }, agent);
  let sessionPopup = null;
  if (renamable || deletable) {
    let shownTitle = typeof title === 'string' ? title : '';
    const manage = { url, engine, request: api };
    const label = tr("Действия с сессией");
    const trigger = iconButton('pencil', label, { id: 'code-session-actions' });
    const menu = el('div', { 'aria-label': label });
    const popup = popupMenu(trigger, menu, { align: 'end' });
    sessionPopup = popup;
    if (renamable) menu.append(menuItem(tr("Переименовать сессию"), { attrs: { id: 'code-chat-rename' }, onSelect: () => {
      popup.close(true);
      renameChat(host, { ...manage, title: shownTitle, done: (value) => {
        shownTitle = value;
        sharing.set({ title: value, share: agent?.shared ? null : endpoint('/share'), export: endpoint('/export') });
        renamed?.(value);
      } });
    } }));
    if (deletable) menu.append(menuItem(tr("Удалить чат"), { attrs: { id: 'code-chat-delete', class: 'danger' },
      onSelect: () => {
        popup.close(true);
        deleteChat(host, { ...manage, title: shownTitle, done: () => { if (alive) gone(); } });
      } }));
    actions.append(trigger, menu);
  }
  actions.append(reloadButton);
  const statusBar = el('div', { class: 'code-status-bar' });
  const field = fieldBox(text, { fold: true });
  const attachments = el('div', { id: 'code-images', class: 'code-images' });
  const picker = el('input', { type: 'file', id: 'code-image-input',
    multiple: true, hidden: true, 'aria-label': tr("Вложения") });
  const attach = el('button', { type: 'button', id: 'code-attach', class: 'icon-btn', 'aria-label': tr("Добавить вложение"),
    title: agent?.attachments ? tr("Прикрепить файлы любого типа · до {2} файлов, {0} МиБ на файл, {1} МиБ на сообщение",
      attachLimits(agent).file, attachLimits(agent).total, attachCounts(agent).attachments)
      : tr("Изображения · обновите мост для файлов любого типа"), disabled: !agent?.images && !agent?.attachments });
  attach.append(icon('clip'));
  field.box.querySelector('.field-tools').insertBefore(attach, field.box.querySelector('.mic'));
  const sessionText = el('p');
  const waitSession = el('button', { type: 'button', id: 'code-wait-session', class: 'btn btn-sm' }, tr("Дождаться завершения"));
  const takeSession = el('button', { type: 'button', id: 'code-take-session', class: 'btn btn-sm' }, tr("Продолжить здесь"));
  const sessionNotice = el('div', { id: 'code-session-notice', class: 'code-session-notice', hidden: true, role: 'status' },
    sessionText, el('div', { class: 'code-session-actions' }, waitSession, takeSession));
  // DeepSeek Harness: чат открыт в DSH Web/Desktop (отказ writer_active) — копии сессии нет, только закрыть там и повторить.
  const writerText = el('p');
  const writerRetry = el('button', { type: 'button', id: 'code-writer-retry', class: 'btn btn-sm' }, tr("Понятно"));
  const writerNotice = el('div', { id: 'code-writer-notice', class: 'code-session-notice', hidden: true, role: 'status' },
    writerText, el('div', { class: 'code-session-actions' }, writerRetry));
  function writerActive(said) {
    writerText.textContent = said || tr("Чат открыт в DeepSeek Harness на компьютере — закройте DeepSeek Harness и повторите");
    writerNotice.hidden = false;
  }
  // Просмотр чата блокировку DSH не проверяет (state читает файл сессии): занятость покажет только следующая отправка.
  // Настройки перечитываются — отказ state прежнего моста (writer_active) иначе оставил бы отправку запертой.
  writerRetry.addEventListener('click', () => {
    writerNotice.hidden = true;
    loadState();
  });
  const busyCopy = separateCopy ? menuItem(tr("Запустить в отдельной копии"), { attrs: { id: 'code-busy-copy' } }) : null;
  const forkChat = branching && !readonly ? menuItem(tr("Создать ветку чата"), { attrs: { id: 'code-fork-chat',
    class: 'code-fork', title: tr("Создать ветку чата · копия переписки, файлы в текущем состоянии") } }) : null;
  let branchPopup = null;
  let copying = false;
  const othersRunning = () => codeActivity(aid).filter((item) => item.project === pid && item.chat !== chat && item.running).length;
  /** Задание копии — как при отправке здесь: цитата в начале поля, текст навыка (из этого проекта) перед ним; лента
   * копии узнаёт навык по `skills.label` (тексты навыков — на модуль) и показывает «Навык: имя». */
  async function runInCopy() {
    if (!canCopy()) return;
    quote.fold();
    const typed = text.value;
    const selected = skills.selected();
    copying = true;
    updateControls();
    showStatus(tr("Создаю отдельную копию…"), false);
    try {
      const lead = await skills.lead();
      if (!alive) return;
      if (text.value !== typed || skills.selected() !== selected || quote.value()) {
        showStatus(tr("Задание изменилось — проверьте текст и отправьте снова"));
        return;
      }
      const value = lead ? [lead.text, typed].filter((s) => s.trim()).join('\n\n') : typed;
      if (value.length > 100000) {
        showStatus(tr("Навык вместе с уточнением длиннее 100 000 знаков"));
        return;
      }
      await separateCopy(value);
      if (lead) skills.clear();
      if (text.value === typed) { text.value = ''; drafts.delete(draftKey); autosize(); }   // текст ушёл в чат копии
      if (alive) showStatus('');
    } catch (err) {
      if (!alive) return;
      if (err.code === 'closed') closed();
      else showStatus(words(err));
    } finally {
      copying = false;
      if (alive) updateControls();
    }
  }
  const pick = (label, select) => {
    const view = choice(host, label, select);
    picks.set(select, view);
    return view.wrap;
  };
  const deliveryPick = pick(tr("Когда передать сообщение"), delivery);
  deliveryPick.hidden = true;
  const shortDelivery = el('span', { class: 'code-delivery-short', 'aria-hidden': 'true' }, tr("Сейчас"));
  picks.get(delivery).trigger.append(shortDelivery);
  delivery.addEventListener('change', () => {
    shortDelivery.textContent = delivery.value === 'queue' ? tr("Потом") : tr("Сейчас");
  });
  const form = el('form', { class: 'composer code-composer', id: 'code-composer' }, attachments, picker, field.box, field.error,
    el('div', { class: 'composer-bar' },
      el('div', { class: 'composer-opts' },
        pick(tr("Модель"), model), pick(tr("Усилие"), effort), pick(tr("Права"), access)),
      el('div', { class: 'composer-actions' }, deliveryPick, stop, send)));
  // «Цитировать» и меню сообщения (quote.js, message-menu.js): цитата — чипом над полем, при отправке — в начало поля
  const quote = quoteChip(form, text, { id: 'code-quote', changed: paintCopy });
  const quoteText = (node) => (node.matches('.user') ? node.querySelector('.code-user-text')?.textContent || ''
    : [...node.querySelectorAll('.code-timeline-text')].map((n) => n.textContent.trim()).filter(Boolean).join('\n\n'));
  const selQuote = readonly ? null   // только чтение: поля нет — и кнопки у выделения
    : selectionQuote(scroller, { texts: '.code-user-text, .code-timeline-text', quote: quote.set });
  const msgMenu = messageMenu(scroller, { message: '.code-msg', text: quoteText,
    quote: readonly ? null : quote.set, actions: readonly ? null : promptActions });
  // Навыки: меню «/», чип над полем, кнопки пустого чата, набор в проект, проверка другим помощником (code-skills.js).
  // Создаются раньше enterSends и statusActions: меню «/» ловит Enter первым, пункты попадают в меню веток.
  const skills = agentSkills(host, { aid, pid, key: draftKey, agent, engine, text, chipHost: form, readonly, changed: paintCopy, failed: (err) => {
    if (!alive) return;
    if (err.code === 'closed') closed();
    else showStatus(words(err));
  } });
  const quickActions = skills.quickActions({
    available: () => alive && !send.disabled && !composing,
    busy: (value) => { composing = value; if (alive) updateControls(); },
    submit: (value) => { if (alive) submit(value, false); },
    paint: () => { if (alive) paintQuickActions(); },
  });
  const skillItems = skills.menuItems({ verify: verifyWith,
    changed: () => messageViews.get([...feed.children].findLast((node) => node.classList.contains('assistant')))
      ?.progress.changes().files || [] });
  if (busyCopy || forkChat || skillItems.length) {
    const label = tr("Ветки и рабочие копии");
    const trigger = iconButton('fork', label, { id: 'code-branch-actions' });
    const menu = el('div', { 'aria-label': label }, ...[busyCopy, forkChat, ...skillItems].filter(Boolean));
    const popup = popupMenu(trigger, menu, { align: 'end' });
    branchPopup = popup;
    busyCopy?.addEventListener('click', () => { popup.close(true); runInCopy(); });
    forkChat?.addEventListener('click', () => { popup.close(true); forkAt(null); });
    for (const item of skillItems) item.addEventListener('click', () => popup.close(true));
    actions.append(trigger, menu);
  }
  host.dataset.engine = engine;
  // Наблюдатель совместного проекта: поле ввода, ответы на карточки, ветки и «Продолжить здесь» скрыты (CSS
  // [data-readonly]); сервер их и так отклонит (403 readonly).
  if (readonly) host.dataset.readonly = '';
  else delete host.dataset.readonly;
  scroller.append(
    ...(readonly ? [el('p', { id: 'code-readonly-note', class: 'code-shared-note' },
      tr("Вы наблюдатель: чаты, файлы и Git этого проекта — только для просмотра"))] : []),
    ...(origin === 'other' ? [el('p', { id: 'code-shared-note', class: 'code-shared-note' }, SHARED)] : []),
    more, historyNotice, feed, quickActions);
  // Плашка ожидающего вопроса над полем (D2): на узком экране карточка .code-ask часто вне ленты на экране.
  // Кнопки нажимают кнопки самой карточки — тот же ответ, те же блокировки (чужое окно, отправка).
  const askText = el('span', { class: 'code-ask-pin-text' });
  const askAllow = el('button', { type: 'button', id: 'code-ask-pin-allow', class: 'btn btn-sm btn-accent' }, tr("Разрешить"));
  const askDeny = el('button', { type: 'button', id: 'code-ask-pin-deny', class: 'btn btn-sm' }, tr("Отклонить"));
  const askShow = el('button', { type: 'button', id: 'code-ask-pin-show', class: 'btn btn-sm' }, tr("Показать"));
  const askPin = el('div', { id: 'code-ask-pin', class: 'code-ask-pin', role: 'region', 'aria-label': tr("Ждёт вашего ответа"),
    hidden: true }, askText, el('div', { class: 'code-ask-pin-actions' }, askAllow, askDeny, askShow));
  const firstAsk = () => feed.querySelector('.code-ask');
  function paintAskPin() {
    const cards = feed.querySelectorAll('.code-ask');
    const card = cards[0];
    paintSessionNotice();
    askPin.hidden = !card;
    if (!card) return;
    const yes = card.querySelector('.code-ask-yes');
    const no = card.querySelector('.code-ask-no');
    const tool = card.querySelector('.code-ask-tool')?.textContent;
    askText.textContent = (yes ? tr("{0} просит разрешения{1}", assistant, tool ? `: ${tool}` : '') : tr("{0} задаёт вопрос", assistant))
      + (cards.length > 1 ? tr(" · ещё {0}", cards.length - 1) : '');
    askAllow.hidden = !yes;
    askDeny.hidden = !no;
    askAllow.disabled = !!yes?.disabled;
    askDeny.disabled = !!no?.disabled;
  }
  askAllow.addEventListener('click', () => firstAsk()?.querySelector('.code-ask-yes')?.click());
  askDeny.addEventListener('click', () => firstAsk()?.querySelector('.code-ask-no')?.click());
  askShow.addEventListener('click', () => {
    const card = firstAsk();
    if (!card) return;
    card.scrollIntoView({ block: 'center', behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' });
    card.querySelector('button:not([disabled]), input')?.focus({ preventScroll: true });
  });
  const askObserver = new MutationObserver(paintAskPin);
  askObserver.observe(feed, { childList: true, subtree: true, attributes: true, attributeFilter: ['disabled'] });
  host.append(el('div', { class: 'code-chat-history' }, scroller, nav.node),
    el('div', { class: 'code-compose-area' }, status, defaultsNotice, sessionNotice, writerNotice, askPin, statusBar, metrics.node, form));
  const queueHost = el('div', { hidden: true });
  form.before(queueHost);
  const queue = queueView(queueHost, { endpoint, request: api, preview: (item) => {
    const skill = skills.label(item.text);
    return skill ? [tr("Навык: {0}", skill.name), skill.rest].filter(Boolean).join(' · ') : item.text;
  }, failed: (err) => {
    if (err.code === 'closed') closed();
    else showStatus(words(err));
  } });
  const openCode = opencodeView(form, { enabled: engine === 'opencode' && agent?.opencode_features,
    pick, changed: () => loadState() });
  // Сводка наложения — настройки компьютера владельца: участнику совместного проекта её не показываем
  const deepseek = engine === 'deepseek' && !agent?.shared ? deepseekView(form, agent?.deepseek?.settings) : null;
  const subtaskControl = subagentView(host, { endpoint, supported: !!agent?.subagents && canListSubtasks,
    polling: (active) => (running || engine === 'antigravity' && active) && Date.now() - acted < IDLE_POLL_FOR_SEC * 1000 });
  if (engine === 'deepseek' || (NATIVE_ACCESS_ONLY.has(engine) && !canListSubtasks)) subtaskControl.button.hidden = true;
  const children = subtaskControl.button.disabled ? null : subtaskControl;
  const commands = commandsView(host, { stepNode, repaint: node => stepPaint.get(node)?.() });
  const sources = sourcesView(host, { id: 'code-sources', closed,
    collect(rows) {
      for (const node of feed.children) agentSources(rows, messageViews.get(node)?.models);
    },
    earlier: (before, signal) => api('GET', historyEndpoint(before), undefined,
      { signal, headers: { 'x-studio-passive': '1' } }),
  });
  const statusFixed = fixedStatus({ subtasks: subtaskControl.button, commands: commands.button, sources: sources.button,
    files: changedFiles.button, context: contextBox, usage: usage.button });
  const statusControls = statusActions(host, statusBar, activity, actions, statusFixed);
  const hintsHost = el('div', { hidden: true });
  form.insertBefore(hintsHost, field.box);
  const hints = agent?.file_suggestions ? fileHints(text, hintsHost, { aid, pid, failed: (err) => {
    if (err.code === 'closed') closed();
    else showStatus(words(err));
  } }) : null;
  if (drafts.has(draftKey)) {
    text.value = drafts.get(draftKey);     // после fieldBox: «очистить» видит текст
    autosize();
  }
  paintImages();

  function paintPicks() {
    for (const view of picks.values()) view.sync();
  }

  function paintSettings(data) {
    openCode.settings(data);
    skills.commands(data.commands);          // команды помощника — строки меню «/»
    if (engine === 'deepseek') {
      // Права чата DeepSeek Harness закрепляются при создании: ход шлёт то же значение, что ответил state.
      accessFixed = data.access_fixed === true;
      if (accessFixed && ACCESS[engine][data.access]) access.value = data.access;
      deepseek?.update(data.overlay, { fixed: accessFixed });
    }
    const previousModel = effectiveModel;
    effectiveModel = typeof data.model === 'string' ? data.model : '';
    if (USAGE_BY_MODEL.has(engine) && previousModel !== effectiveModel) usage.refresh();
    context.settings(data);
    // id модели DeepSeek Harness — JSON-массив «провайдер, модель»: на кнопке — подпись каталога.
    const modelText = displayModel(data.model);
    model.options[0].textContent = typeof data.model === 'string' && data.model ? modelText : tr("Не получено");
    model.title = typeof data.model === 'string' ? data.model : '';
    effectiveEffort = data.effort;
    updateEfforts();
    if (phone) {
      access.options[0].textContent = rights.find(([key]) => key === data.android_mode)?.[1] || tr("С подтверждением");
    } else access.options[0].textContent = accessLabel(engine, data.access);
    if (model.value && typeof data.model === 'string' && data.model) model.selectedOptions[0].textContent = modelText;
    paintPicks();
  }

  function paintContext(data) {
    context.update(data);
    metrics.report({ sessionTokens: context.sessionTokens() });
  }

  function acceptSettings(data) {
    paintSettings(data);
    // Claude Code returns a concrete version after accepting an alias from its catalog.
    const alias = engine === 'claude' && typeof data.model === 'string'
      ? /^claude-(opus|sonnet|haiku)-\d/.exec(data.model)?.[1] : null;
    const modelMatches = savedDefaults.model === data.model
      || (savedDefaults.model === model.value && savedDefaults.model === alias);
    defaultsNotice.hidden = !usingDefaults || touched
      || !((savedDefaults.model && !modelMatches)
        || (savedDefaults.effort && savedDefaults.effort !== data.effort));
    settingsReady = true;
    if (stateError && status.textContent === stateError) showStatus('');
    stateError = null;
    updateControls();
  }

  async function loadState(passive = false) {
    clearTimeout(stateRetry);
    stateRetry = null;
    stateRequest?.abort();
    const own = new AbortController();
    stateRequest = own;
    resolving = true;
    model.disabled = effort.disabled = access.disabled = true;
    openCode.busy(true);
    paintPicks();
    send.disabled = true;
    try {
      const data = await api('POST', endpoint('/state'), { model: model.value || null, effort: effort.value || null,
        ...(phone ? { android_mode: access.value || null } : { access: access.value || null }), ...openCode.options() },
        { signal: own.signal, ...(passive ? { headers: { 'x-studio-passive': '1' } } : {}) });
      if (!alive || own.signal.aborted) return;
      acceptSettings(data.settings || {});
      paintContext(data.context);
      context.timing(data);
    } catch (err) {
      if (!alive || stateRequest !== own) return;
      if (err.code === 'closed') closed();
      else if (err.code === 'writer_active') writerActive(words(err));
      else {
        if (!settingsReady) paintSettings({});
        stateError = words(err);
        showStatus(stateError);
        if ((transientFailure(err) || err.code === 'offline') && document.visibilityState === 'visible') {
          stateRetry = setTimeout(() => loadState(true), RETRY_MS);
        }
      }
    } finally {
      if (stateRequest === own) {
        resolving = false;
        stateRequest = null;
        model.disabled = effort.disabled = access.disabled = false;
        updateControls();
      }
    }
  }

  function paintImages() {
    paintCopy();
    attachments.replaceChildren(...images.map((image) => {
      const remove = el('button', { type: 'button', class: 'icon-btn code-image-remove',
        'aria-label': tr("Убрать {0}", image.name), title: tr("Убрать"), disabled: sending }, icon('x'));
      remove.addEventListener('click', () => {
        images = images.filter((i) => i !== image);
        keepImages();
      });
      return el('div', { class: `code-image${IMAGE_TYPES.has(image.mime) ? '' : ' code-file'}`, title: image.name },
        IMAGE_TYPES.has(image.mime) ? el('img', { src: `data:${image.mime};base64,${image.data}`, alt: image.name })
          : el('span', { class: 'composer-attachment-label' }, icon('doc'),
            el('span', { class: 'code-attachment-name' }, image.name)), remove);
    }));
  }

  function keepImages() {
    if (images.length && !isSectionLocked('code')) {
      imageDrafts.set(draftKey, images);
      if (title) draftTitles.set(draftKey, title);
    }
    else { imageDrafts.delete(draftKey); draftTitles.delete(draftKey); }
    paintImages();
    acted = Date.now();
  }

  function validateFiles(kept, files) {
    if (!agent?.images && !agent?.attachments) {
      throw new Error(tr("Обновите мост на компьютере для отправки изображений"));
    }
    const refusal = countRefusal(kept, files, attachCounts(agent));
    if (refusal) throw new Error(refusal);
    if (!agent?.attachments && files.some(f => !IMAGE_TYPES.has(f.mime || f.type))) {
      throw new Error(tr("Обновите мост на компьютере для отправки файлов любого типа"));
    }
    const limits = attachLimits(agent);
    if (files.some(f => f.size > limits.file * MIB)) throw new Error(tr("Размер файла — до {0} МиБ", limits.file));
    if ([...kept, ...files].reduce((sum, f) => sum + f.size, 0) > limits.total * MIB) {
      throw new Error(tr("Общий размер вложений — до {0} МиБ", limits.total));
    }
  }

  async function addImages(files, source = null, insert = null) {
    if ((!source && !files.length) || sending || adding) return;
    adding = true;
    updateControls();
    attach.disabled = true;
    showStatus('');
    try {
      if (!source) validateFiles(images, files);
      const selected = source ? await promptFiles(source, api, added => validateFiles(images, added))
        : await Promise.all(files.map(file => readAttachment(file)));
      if (insert && (!alive || !insert())) return;
      // Даже после ухода к PIN черновик остаётся у своего чата.
      images = [...images, ...selected];
      keepImages();
    } catch (err) {
      if (alive && err.code === 'closed') closed();
      else if (alive) showStatus(words(err));
    } finally {
      adding = false;
      updateControls();
      attach.disabled = sending || (!agent?.images && !agent?.attachments);
    }
  }

  attach.addEventListener('click', () => picker.click());
  picker.addEventListener('change', () => {
    addImages([...picker.files]);
    picker.value = '';
  });
  if (!readonly) {
    fileDrop(form, addImages, host, () => alive && !attach.disabled);
    requestPaste(text, 'code', (source, insert) => addImages([], source, insert));
  }

  function promptActions(node) {
    const prompt = prompts.get(node);
    if (!prompt || promptActionsDisabled()) return [];
    const { message, source } = prompt;
    const items = [];
    if (!message.editable && (message.text || source.images.length)) {
      items.push({ label: tr("Вернуть в поле"), onSelect: () => restorePrompt(message.text || '', source) });
    }
    if (forkBeforeMessage && message.forkable !== false && (message.live || typeof message.id === 'string')) {
      items.push({ label: tr("Создать ветку до этого сообщения"), attrs: { 'data-menu-key': 'branch-message' },
        onSelect: () => forkAt(message, source) });
    }
    return items;
  }

  function promptActionsDisabled() {
    return running || sending || adding || resolving || historyLoading || !settingsReady;
  }

  function restorePrompt(value, source) {
    if (readonly || promptActionsDisabled()) return;
    const insert = () => {
      if (text.value || images.length || skills.selected() || quote.value() || running) {
        showStatus(tr("Сначала освободите поле сообщения"), false);
        return false;
      }
      text.value = value;
      text.dispatchEvent(new Event('input', { bubbles: true }));
      showStatus(tr("Изменённое задание уйдёт новым сообщением"), false);
      text.focus();
      return true;
    };
    if (source.images?.length) addImages([], source, insert);
    else insert();
  }

  function promptEditor(node, prompt, source, remove) {
    if (!canRevertPrompt || !prompt.editable || promptActionsDisabled() || foreign || external) return;
    let busy = false;
    const label = remove ? tr("Удалить") : tr("Отправить изменённое сообщение");
    const title = remove ? tr("Удалить сообщение?") : tr("Изменить сообщение");
    const input = remove ? null : el('textarea', { class: 'input', rows: '6', maxlength: '100000', autofocus: true });
    if (input) input.value = prompt.text;
    const missing = !remove && prompt.missing?.length ? el('input', { type: 'file', multiple: true }) : null;
    const error = el('p', { class: 'error', role: 'alert' });
    const action = button(label, { class: remove ? 'btn btn-danger solid' : 'btn btn-accent', id: 'code-prompt-confirm' });
    const dialog = openDialog(host, { id: 'code-prompt-editor', title, lockSection: 'code', guard: () => !busy,
      body: [el('p', {}, remove
        ? tr("Сообщение и его ответ будут удалены из истории Codex.")
        : tr("Codex ответит заново на исправленное сообщение в этом же чате.")),
      input ? labeledField(tr("Сообщение"), input) : null,
      missing ? labeledField(tr("Приложите исходные файлы заново"), missing) : null, error], actions: [action] });
    const failed = (err) => {
      busy = action.disabled = false;
      if (input) input.disabled = false;
      if (missing) missing.disabled = false;
      if (dialog.open && alive) error.textContent = words(err);
    };
    action.addEventListener('click', async () => {
      if (busy || !alive) return;
      if (promptActionsDisabled() || foreign || external || !node.isConnected) {
        failed(new Error(tr("Обновите историю и повторите действие")));
        return;
      }
      busy = action.disabled = true;
      if (input) input.disabled = true;
      if (missing) missing.disabled = true;
      error.textContent = '';
      try {
        if (remove) {
          sending = true;
          updateControls();
          try {
            await api('POST', endpoint('/message/delete'), { message_id: prompt.id });
            historyCache.delete(historyKey);
            dialog.close();
            if (alive) await loadHistory(false, true);
          } finally {
            sending = false;
            if (alive) updateControls();
          }
          return;
        }
        const files = await promptFiles(source, api, added => validateFiles([], added));
        if (missing) {
          const selected = [...missing.files];
          if (prompt.missing.some(name => !selected.some(file => file.name === name))) {
            throw new Error(tr("Приложите исходные файлы заново"));
          }
          validateFiles(files, selected);
          files.push(...await Promise.all(selected.map(file => readAttachment(file))));
        }
        if (!dialog.open || !alive) return;
        if (!input.value.trim() && !files.length) throw new Error(tr("Введите сообщение"));
        await submit(null, false, { text: input.value, source: node, messageId: prompt.id, position: prompt.position, files,
          accepted: () => dialog.close(), failed });
      } catch (err) {
        if (alive && err.code === 'closed') closed();
        else failed(err);
      }
    });
  }

  /* ---- лента -------------------------------------------------------------------- */

  let followTail = true;
  let lastScrollTop = scroller.scrollTop;
  let followFrame = null;

  function stuck() {
    return !scroller || distanceFromEnd(scroller) <= STICK_PX;
  }

  /** Правка ленты: была внизу — остаётся внизу. */
  function grow(change) {
    trackScroll();
    const was = !nav.target() && followTail;
    change();
    if (was && scroller) {
      scroller.scrollTop = scroller.scrollHeight;
      lastScrollTop = scroller.scrollTop;
    }
  }

  function trackScroll() {
    if (host.classList.contains('reading') || !quickActions.hidden) {
      followTail = false;
      return;
    }
    const gap = distanceFromEnd(scroller);
    const tolerance = Math.max(160, Math.min(320, scroller.clientHeight / 2));
    if (gap <= tolerance && !nav.target()) followTail = true;
    else if (scroller.scrollTop < lastScrollTop - 2) followTail = false;
    lastScrollTop = scroller.scrollTop;
  }

  // Markdown, раскрытие деталей и изменение высоты поля заканчиваются после события потока.
  // Их перерисовка тоже держит конец, пока владелец не ушёл читать далеко вверх.
  const tailObserver = new ResizeObserver(() => {
    trackScroll();
    if (host.classList.contains("reading") || followFrame !== null || historyLoading || !followTail || nav.target()) return;
    followFrame = requestAnimationFrame(() => {
      followFrame = null;
      trackScroll();
      if (alive && !historyLoading && followTail && !nav.target()) {
        scroller.scrollTop = scroller.scrollHeight;
        lastScrollTop = scroller.scrollTop;
      }
    });
  });
  tailObserver.observe(feed);
  tailObserver.observe(scroller);

  function stepNode(s) {
    const stepInput = () => s.input && typeof s.input === 'object' ? s.input : null;
    let input = stepInput();
    const links = el('span', { class: 'code-step-files' });
    let filesSerial = null;
    const state = el('span', { class: 'code-step-state' });
    const timing = el('span', { class: 'code-step-duration' });
    const fileCount = el('span', { class: 'code-step-file-count' });
    const launcher = el('span', { class: 'code-step-launcher' });
    const label = el('span', { class: 'code-step-tool' }, el('b', {}, message(String(s.tool ?? ''))), launcher);
    const heading = el('span', { class: 'code-step-heading' }, label);
    const head = el('span', { class: 'code-step-head' });
    const summaryContent = el('span', { class: 'code-step-preview' }, head, links);
    const details = el('details', { class: `code-step${s.error ? ' error' : ''}`, 'data-id': String(s.id ?? '') },
      el('summary', {}, heading, state,
        el('span', { class: 'code-step-metrics' }, timing, fileCount), summaryContent));
    stepData.set(details, s);
    let filled = false, changeSerial = null;
    let result, inputNode, changeNode;
    const progress = el('p', { class: 'code-step-progress muted small', hidden: true });
    function paintInput() {
      inputNode.textContent = typeof input?.command === 'string'
        ? `${input.command}${input.cwd ? `\n${input.cwd}` : ''}` : input && Object.keys(input).length ? JSON.stringify(input, null, 2) : '';
    }
    function paint() {
      const latest = stepInput();
      if (input !== latest) {
        input = latest;
        if (filled) paintInput();
      }
      const changes = Array.isArray(s.changes) && s.changes.length ? s.changes : Array.isArray(input?.changes) ? input.changes : [];
      const changedPaths = changes.map((change) => change?.path).filter((path) => typeof path === 'string');
      const paths = [...new Set(changedPaths.length ? changedPaths : typeof input?.file_path === 'string' ? [input.file_path] : [])];
      const multipleFiles = paths.length > 1;
      const compact = multipleFiles || paths[0] ? null : preview(input);
      launcher.textContent = compact?.launcher ? ` ${compact.launcher}` : '';
      head.textContent = multipleFiles ? '' : paths[0] || compact?.text || '';
      const pathsKey = JSON.stringify(paths);
      if (filesSerial !== pathsKey) {
        filesSerial = pathsKey;
        fileCount.textContent = multipleFiles ? tr("Файлов: {0}", paths.length) : '';
        head.classList.toggle('code-step-path', paths.length === 1);
        head.title = paths.length === 1 ? paths[0] : '';
        summaryContent.classList.toggle('code-step-file-list', multipleFiles);
        links.replaceChildren();
        (s.tool === 'Edit' && paths.length === 1 ? heading : summaryContent).append(links);
        for (const path of paths) {
          const tail = FILE_TOOLS.has(s.tool) ? projectFilePath(path, agent, project) : null;
          if (!tail) {
            if (multipleFiles) links.append(el('span', { title: path }, path));
            continue;
          }
          const link = el('a', { href: `#/code/${aid}/${pid}`, class: 'code-step-file', title: tr("Открыть файл: {0}", path) },
            multipleFiles ? path : tr("Открыть файл"));
          link.addEventListener('click', (event) => {
            event.preventDefault();               // и заголовок шага не раскрывается
            openFile(tail);
          });
          links.append(link);
        }
      }
      details.classList.toggle('error', !!s.error);
      details.dataset.state = s.error ? 'failed' : s.status || 'completed';
      state.textContent = s.error ? tr("Ошибка") : ({ running: tr("Выполняется"), completed: tr("Готово"), failed: tr("Ошибка"),
        stopped: tr("Остановлено"), unknown: tr("Статус не сообщается") }[s.status] || tr("Готово"));
      timing.textContent = Number.isFinite(s.duration_ms) && s.duration_ms >= 0
        ? tr("{0} с", (s.duration_ms / 1000).toLocaleString(locale(), { maximumFractionDigits: 2 })) : '';
      if (Number.isInteger(s.exit_code)) timing.textContent += tr("{0}код {1}", timing.textContent ? ' · ' : '', s.exit_code);
      progress.hidden = !s.progress_message && !s.output_truncated;
      progress.textContent = [s.progress_message, s.output_truncated ? tr("Показана часть вывода") : ''].filter(Boolean).join(' · ');
      if (filled) {
        const followOutput = result.scrollHeight - result.scrollTop - result.clientHeight < 24;
        result.textContent = typeof s.text === 'string' ? s.text : '';
        if (followOutput) result.scrollTop = result.scrollHeight;
        result.hidden = !result.textContent;
        const serial = JSON.stringify(s.error ? null : s.changes || null);
        if (serial !== changeSerial) {
          changeSerial = serial;
          changeNode?.remove();
          changeNode = !s.error ? changeView(s.changes) : null;
          if (changeNode) result.before(changeNode);
        }
        inputNode.hidden = !!changeNode || !inputNode.textContent;
      }
    }
    stepPaint.set(details, paint);
    details.addEventListener('toggle', () => {
      nav.paint();
      if (!details.open || filled) return;
      filled = true;
      result = el('pre', { class: 'code-step-result', tabindex: '0', 'aria-label': tr("Вывод инструмента") });
      inputNode = el('pre', { class: 'code-step-input', tabindex: '0', 'aria-label': tr("Ввод инструмента") });
      paintInput();
      details.append(inputNode, result, progress);
      paint();
    });
    details.open = nav.expanded();
    paint();
    return details;
  }

  function textSegment(value, block = null, phase = null) {
    const node = el('div', { class: 'md code-timeline-text', ...(phase ? { 'data-phase': phase } : {}) });
    return { node, text: value, block, phase, dirty: false, finalized: true };
  }

  function renderTimeline(body, m) {
    const textValue = typeof m.text === 'string' ? m.text : '';
    const items = Array.isArray(m.steps) ? m.steps : [];
    const byId = new Map(items.map((step) => [step.id, step]));
    let position = 0;
    const seen = new Set();
    const valid = Array.isArray(m.timeline) && m.timeline.length <= 2000 && m.timeline.every((part) => {
      if (part?.kind === 'step' && byId.has(part.id) && !seen.has(part.id)) { seen.add(part.id); return true; }
      if (part?.kind !== 'text' || !Number.isInteger(part.start) || !Number.isInteger(part.end)
        || part.start !== position || part.end < part.start || part.end > textValue.length) return false;
      position = part.end;
      return true;
    }) && position === textValue.length && seen.size === byId.size;
    const parts = withFollowups(valid ? m.timeline : [...items.map((step) => ({ kind: 'step', id: step.id })),
      { kind: 'text', start: 0, end: textValue.length }], m.followups, textValue.length, items.length);
    const segments = [];
    const nodes = new Map();
    const textPaints = [];
    for (const part of parts) {
      if (part.kind !== 'text') continue;
      const segment = textSegment(textValue.slice(part.start, part.end), part.block, part.phase);
      segments.push(segment);
      nodes.set(part, segment);
    }
    const make = (part) => {
      if (part.kind === 'step') return stepNode(byId.get(part.id));
      if (part.kind === 'followup') return followupNode(part.data);
      const segment = nodes.get(part);
      // Начинаем Markdown при добавлении сегмента: очередь списка ещё не прикрепила остальные узлы.
      if (segment.text) textPaints.push(renderMarkdownInto(segment.node, segment.text,
        { valid: () => alive && feed.contains(segment.node), fileLinks }));
      return segment.node;
    };
    // Снимок активного хода строится сразу: следующая дельта должна найти все его шаги.
    let built;
    if (m.live || parts.length <= 8) {
      body.replaceChildren(...parts.map(make));
      built = Promise.resolve();
    } else {
      built = renderNodesInto(body, parts, make, { valid: () => alive && feed.contains(body) });
    }
    const paint = built.then(() => Promise.all(textPaints));
    pendingPaints.add(paint);
    paint.then(() => pendingPaints.delete(paint));
    return { segments, active: parts.at(-1)?.kind === 'text' ? segments.at(-1) : null };
  }

  /** The latest preview of the same file wins within one answer. Bytes use the history-image budget. */
  function paintResultImages(view, steps) {
    if (!['claude', 'studio'].includes(engine) || !agent?.history_images) return;
    const previews = new Map();
    for (const step of Array.isArray(steps) ? steps : []) {
      if (step?.error || !Array.isArray(step?.images)) continue;
      const path = step.tool === 'Read' && step.images.length === 1 && step.input?.file_path;
      for (const picture of step.images) {
        if (typeof picture?.message_id !== 'string' || !Number.isInteger(picture.index) || picture.index < 0) continue;
        previews.set(typeof path === 'string' && path || `${picture.message_id}/${picture.index}`, picture);
      }
    }
    const next = new Map();
    for (const picture of [...previews.values()].slice(-32)) {
      const key = `${picture.message_id}/${picture.index}`;
      next.set(key, view.previewNodes.get(key) || pictures.node(picture.message_id, picture, { expand: true }));
    }
    if (next.size === view.previewNodes.size && [...next.keys()].every(key => view.previewNodes.has(key))) return;
    view.previewNodes = next;
    view.previews.replaceChildren(...next.values());
    view.previews.hidden = !next.size;
  }

  function messageNode(m) {
    if (m.role === 'user') {
      if (['claude', 'studio'].includes(engine) && !m.images?.length) {
        const notice = taskNotice(m.text);
        if (notice) return notice;
      }
      const skill = skills.label(m.text);     // начато текстом навыка, отправленного отсюда: «Навык: имя» и уточнение
      const text = typeof m.text === 'string' ? m.text : '';
      const source = { images: Array.isArray(m.images) ? m.images : [], id: m.id,
        url: agent?.history_images ? endpoint('/image') : null };
      const png = source.images.find(i => i.mime === 'image/png' && i.data);
      const copy = requestCopyButton('code', text, source.images, source, png ?
        () => new Blob([Uint8Array.from(atob(png.data), c => c.charCodeAt(0))], { type: 'image/png' }) : null);
      const available = canRevertPrompt && m.editable === true;
      const unavailable = !canRevertPrompt ? tr("Изменение истории требует поддерживаемой сессии Codex")
        : tr("Действие доступно для последнего отдельного задания");
      const actions = userMessageActions(copy, {
        time: m.time,
        edit: readonly ? null : () => promptEditor(node, m, source, false),
        remove: readonly ? null : () => promptEditor(node, m, source, true),
        disabled: !available || promptActionsDisabled() || foreign || external, reason: available ? '' : unavailable,
      });
      actions.classList.add('code-msg-actions');
      const node = el('div', { class: 'code-msg user' },
      ...(skill ? [el('span', { class: 'code-user-skill' }, tr("Навык: {0}", skill.name))] : []),
      ...source.images.map((i) => IMAGE_TYPES.has(i.mime)
        ? pictures.inline(i)
        : agent?.history_images && typeof m.id === 'string' && Number.isInteger(i.index) && i.index >= 0
          ? pictures.node(m.id, i) : el('span', { class: 'code-sent-file' }, i.name)),
      m.missing?.length ? el('span', { class: 'code-sent-file' }, tr("Приложите исходные файлы заново"), ': ', m.missing.join(', ')) : null,
      el('span', { class: 'code-user-text' }, skill ? skill.rest : text),
      actions);
      if (!readonly) prompts.set(node, { message: m, source });
      return node;
    }
    const body = el('div', { class: 'code-steps code-timeline' });
    const progress = progressView({ onChanges: paintChangedFiles,
      openChild: children ? (row) => children.open(row) : null });
    progress.update(m.progress || {}, m.steps || []);
    const previews = el('div', { class: 'code-result-images', hidden: true });
    const view = { body, progress, previews, models: m.steps || [], previewNodes: new Map(), ...renderTimeline(body, m) };
    const node = el('div', { class: 'code-msg assistant' }, progress.root, body, previews);
    paintResultImages(view, m.steps || []);
    messageViews.set(node, view);
    // Во время хода перед скрытым рядом вставляются вопросы и статус.
    if (m.live) node.append(el('div', { class: 'msg-answer-footer', hidden: true }));
    else {
      const completed = completedAnswers.get(`${historyKey}/${m.id}`);
      answerTools(node, { text: m.text, model: displayModel(m.model) || completed?.model, time: completed?.time ?? m.time });
    }
    return node;
  }

  function messages({ items, start }) {
    return (Array.isArray(items) ? items : []).flatMap((m, n) => m && (m.role === 'user' || m.role === 'assistant')
      ? [messageNode({ ...historyPrompt(historyKey, start + n, m), position: start + n })] : []);
  }

  /** Ответ идущего хода — в конце ленты (первое событие хода его заводит). */
  function current() {
    if (!turn) {
      const node = messageNode({ role: 'assistant', text: '', steps: [], live: true });
      const view = messageViews.get(node);
      turn = { node, model: displayModel(effectiveModel), steps: view.body, view,
        asks: el('div', { class: 'code-asks' }), models: view.models };
      node.querySelector(':scope > .msg-answer-footer').before(turn.asks);
      grow(() => { feed.append(node); paintChangedFiles(); });
    }
    return turn;
  }

  function paintText(final = false) {
    clearTimeout(paintTimer);
    paintTimer = null;
    if (!turn) return;
    for (const segment of turn.view.segments) {
      if (!segment.dirty && !(final && !segment.finalized)) continue;
      segment.dirty = false;
      segment.finalized = final;
      const target = segment.node;
      if (final) {
        const paint = renderMarkdownInto(target, segment.text, { valid: () => alive && feed.contains(target), update: grow, fileLinks });
        pendingPaints.add(paint);
        paint.then(() => pendingPaints.delete(paint));
      } else if (segment.text.length < 2000) grow(() => target.replaceChildren(renderMarkdown(segment.text, { highlight: false, fileLinks })));
      else grow(() => target.replaceChildren(el('pre', { class: 'code-stream-text' }, segment.text)));
    }
  }

  function setRunning(value) {
    running = value;
    if (!value) metrics.pause();
    stop.hidden = !value;
    pause.hidden = !phone || !value || !phoneTurn;
    host.dataset.running = value ? '1' : '0';
    updateControls();
  }

  function updateControls() {
    sources.button.disabled = historyLoading;
    send.disabled = copying || sending || composing || adding || resolving || historyLoading || !settingsReady || foreign || external || queue.paused() || (running && !agent?.chat_control);
    stop.disabled = foreign || external || stopping;
    deliveryPick.hidden = !running || !agent?.queue_edit || queueOnly;
    delivery.disabled = foreign || sending;
    queue.ownership(foreign || external);
    if (forkChat) forkChat.disabled = promptActionsDisabled();
    for (const action of feed.querySelectorAll('.msg-edit, .msg-delete-turn')) {
      const message = prompts.get(action.closest('.code-msg'))?.message;
      action.disabled = !canRevertPrompt || !message?.editable || promptActionsDisabled() || foreign || external;
    }
    paintQuickActions();
    model.disabled = effort.disabled = access.disabled = resolving || historyLoading || running;
    model.disabled ||= engine === 'studio';
    access.disabled ||= accessFixed;
    openCode.busy(resolving || historyLoading || running);
    paintPicks();
    const label = running ? (queueOnly ? tr("Отправить после ответа") : tr("Отправить уточнение")) : tr("Отправить");
    send.title = !running && othersRunning() ? tr("В проекте уже выполняются другие задания") : label;
    send.setAttribute('aria-label', label);
    send.querySelector('.go-label').textContent = label;
    paintCopy();
    text.placeholder = running ? tr("Уточнение…") : tr("Задание…");
    for (const card of feed.querySelectorAll('.code-ask')) updateAskButtons(card);
    paintSessionNotice();
  }

  function canCopy() {
    return !send.disabled && !running && !images.length && !!(text.value.trim() || quote.value() || skills.selected());
  }

  function paintCopy() {
    if (busyCopy) busyCopy.disabled = !canCopy();
  }

  /** Плашка чужого окна. Ход, ждущий ответа на карточку, сам не завершится: «Дождаться» тогда не предлагается. */
  function paintSessionNotice() {
    sessionNotice.hidden = !foreign && !external;
    const asking = foreign && !!feed.querySelector('.code-ask');
    waitSession.hidden = asking;
    if (external) {
      sessionText.textContent = waitingForRelease
        ? tr("Жду освобождения сессии в Codex Desktop или другом приложении. Текст и вложения сохранены.")
        : tr("Сессия занята в Codex Desktop или другом приложении. Дождитесь её освобождения или продолжите копию с той же историей. Копия и исходная сессия смогут работать независимо.");
      takeSession.textContent = tr("Продолжить копией");
      waitSession.textContent = tr("Дождаться освобождения");
    } else if (foreign) {
      sessionText.textContent = asking ? (agent?.answer_takeover
        ? tr("Задание ждёт вашего ответа, а управление — в другом окне или браузере. Ответьте здесь: если то окно сейчас закрыто, управление перейдёт сюда.")
        : tr("Задание ждёт вашего ответа, а управление — в другом окне или браузере. Перенесите управление сюда, чтобы ответить."))
        : waitingForRelease ? tr("Жду завершения задания в другом окне. Результат появится здесь.")
        : tr("Задание выполняется в другом окне или браузере. Можно дождаться результата или перенести управление сюда.");
      takeSession.textContent = tr("Продолжить здесь");
      waitSession.textContent = tr("Дождаться завершения");
    }
    waitSession.disabled = waitingForRelease || claiming;
    takeSession.disabled = claiming;
  }

  function paintQuickActions() {
    quickActions.hidden = !historyEmpty || running || sending || !!feed.querySelector('.code-msg')
      || quickActions.children.length <= 1;
    for (const button of quickActions.querySelectorAll('button')) button.disabled = send.disabled;
  }

  function acknowledgeInput() {
    const pending = pendingInputs.get(draftKey);
    if (!pending) return;
    historyEmpty = false;
    if (pending.edit) {
      pendingInputs.delete(draftKey);
      rememberPrompt(historyKey, pending.beforeTotal, pending.value, pending.images, pending.time);
      historyCache.delete(historyKey);
      const original = pending.edit.source;
      if (original.isConnected) grow(() => {
        const answer = original.nextElementSibling;
        if (answer?.matches('.code-msg.assistant') && answer !== turn?.node) answer.remove();
        original.replaceWith(pending.mine);
      });
      pending.edit.accepted();
      return;
    }
    if (pending.quick) { pendingInputs.delete(draftKey); return; }
    rememberPrompt(historyKey, pending.beforeTotal, pending.value, pending.images, pending.time);
    if (sendIds.get(draftKey)?.value === pending.value) sendIds.delete(draftKey);
    if (drafts.get(draftKey) === pending.typed) drafts.delete(draftKey);
    pendingInputs.delete(draftKey);
    if (text.value === pending.typed) { text.value = ''; autosize(); }
    images = (imageDrafts.get(draftKey) || []).filter((i) => !pending.images.includes(i));
    keepImages();
  }

  function restoreInput(error) {
    const pending = pendingInputs.get(draftKey);
    if (!pending) return;
    pendingInputs.delete(draftKey);
    pending.mine?.remove();
    if (pending.edit) {
      pending.edit.failed(error || new Error(tr("Не удалось подтвердить отправку исправленного сообщения")));
      return;
    }
    if (pending.quick) return;
    text.value = text.value && text.value !== pending.typed
      ? [pending.typed, text.value].filter(Boolean).join('\n\n') : pending.typed;
    if (pending.lead) skills.preset(pending.lead);   // навык — снова чипом, его текст в поле не попадает
    if (text.value) drafts.set(draftKey, text.value);
    images = [...pending.images, ...images.filter((i) => !pending.images.includes(i))];
    keepImages();
    autosize();
  }

  /** request_id отправки: тот же текст и те же картинки, что ушли без ответа, — прежний, иначе новый. */
  function sendId(value, sent) {
    const known = sendIds.get(draftKey);
    if (known && known.value === value && known.images.length === sent.length
        && known.images.every((image, n) => image === sent[n])) return known.id;
    const id = crypto.randomUUID().replaceAll('-', '');
    sendIds.set(draftKey, { id, value, images: sent });
    if (drafts.has(draftKey)) drafts.set(draftKey, drafts.get(draftKey));
    return id;
  }

  /** Обрыв связи на «Отправить», когда ход, может быть, уже принят: история скажет, принят ли. Нет — ввод
   * возвращается в поле с той же квитанцией (повтор без правки второй ход не запустит); live покажет ход,
   * если он всё же идёт. */
  async function checkSent() {
    showStatus(tr("Связь прервалась — проверяю, принято ли задание…"), false);
    await loadHistory(false, true);
    if (!alive) return;
    if (pendingInputs.has(draftKey)) {
      restoreInput();
      showStatus(tr("Связь прервалась. Задание возвращено в поле — повторная отправка не запустит его второй раз"));
    } else if (status.textContent.startsWith(tr("Связь прервалась"))) showStatus('');
    openLive();
  }

  function followupNode(data) {
    if (data.sent) { sentFollowups.add(data.id); discardQueued(data.id); }
    if (agent?.queue_edit && data.mode === 'queue' && !data.sent && !sentFollowups.has(data.id)) queue.add(data);
    if (followups.has(data.id)) return followups.get(data.id);
    const node = messageNode({ role: 'user', text: data.text, images: data.images,
      time: data.time, id: data.image_message_id, forkable: false });
    node.dataset.followup = data.id;
    followups.set(data.id, node);
    return node;
  }

  function showFollowup(data) {
    if (typeof data.id !== 'string') return;
    const node = followupNode(data);
    if (node.isConnected) return;
    const t = current();
    paintText(true);
    t.view.active = null;
    grow(() => t.steps.append(node));
    nav.paint();
  }

  async function forkAt(message, source) {
    if (readonly || promptActionsDisabled()) return;
    sending = true;
    updateControls();
    try {
      let messageId = message?.id || null;
      if (message?.live) {
        // Идентификатора CLI в потоке нет. Сверяем позицию до отправки, в том числе у одинаковых запросов.
        const page = await api('GET', historyEndpoint(message.position + 1));
        if (!alive) return;
        const item = page.items[message.position - page.start];
        if (item?.role !== 'user' || !item.id || item.forkable === false ||
            historyPrompt(historyKey, message.position, item).text !== message.text) {
          throw new Error(tr("Не удалось найти это задание в истории. Выберите «Вернуть в поле» в меню сообщения."));
        }
        messageId = item.id;
      }
      const files = source ? await promptFiles(source, api, added => validateFiles([], added)) : [];
      if (!alive) return;
      const data = await api('POST', endpoint('/fork'), { message_id: messageId });
      if (!alive) return;
      const draft = message?.text ?? data.draft;
      if (draft) drafts.set(`${aid}/${data.chat}`, draft);
      if (files.length) imageDrafts.set(`${aid}/${data.chat}`, files);
      forked?.(data);
    } catch (err) {
      if (alive) {
        if (err.code === 'closed') closed();
        else showStatus(words(err));
      }
    } finally {
      sending = false;
      if (alive) updateControls();
    }
  }

  async function claimSession(fork = false) {
    if (!alive || claiming || document.visibilityState === 'hidden') return;
    claiming = true;
    updateControls();
    try {
      const result = await api('POST', endpoint('/claim'), { fork });
      if (!alive) return;
      if (result.available === false) {
        external = true;
        if (waitingForRelease) claimTimer = setTimeout(() => claimSession(), RETRY_MS);
      } else {
        const wasExternal = external;
        foreign = external = waitingForRelease = false;
        clearTimeout(claimTimer);
        if (wasExternal) {
          showStatus(result.forked ? tr("Открыта копия с историей сессии. Задание можно отправить.")
            : tr("Сессия свободна. Задание можно отправить."), false);
          await loadHistory(true);
        }
      }
    } catch (err) {
      if (!alive) return;
      if (err.code === 'closed') closed();
      else showStatus(words(err));
      waitingForRelease = false;
    } finally {
      claiming = false;
      if (alive) updateControls();
    }
  }

  async function markRead() {
    if (!attention || markingRead || !alive || historyLoading || !stuck()
        || document.visibilityState !== 'visible' || document.documentElement.classList.contains('shrouded')) return;
    const value = attention;
    markingRead = true;
    try {
      await api('POST', endpoint('/seen'), { attention: value });
      document.dispatchEvent(new CustomEvent('studio-code-seen', { detail: { aid: Number(aid), chat, attention: value } }));
      if (attention === value) attention = null;
    } catch {
      // Сбой сети оставляет результат непрочитанным до следующего просмотра.
    } finally {
      markingRead = false;
      if (attention && attention !== value) markRead();
    }
  }

  function paintActivity(state, tool, completed = null) {
    const labels = { idle: tr("Нет активной задачи"), thinking: tr("Думает…"), responding: tr("Пишет ответ…"),
      waiting: tr("Ждёт вашего ответа"), done: tr("Задача завершена"), stopped: tr("Ход остановлен"),
      error: tr("Ошибка выполнения"), offline: tr("Нет связи с компьютером") };
    const text = state === 'tool' ? tr("Выполняет: {0}", tool ? message(String(tool)) : tr("действие")) : labels[state];
    if (!text) return;
    activity.dataset.state = state;
    activityText.textContent = text;
    activity.title = text;
    // После возврата idle означает лишь конец потока. Метку непрочитанного несёт снимок сервера.
    if (state === 'idle' && (turn || reconnecting)) return;
    const running = ['thinking', 'responding', 'tool', 'waiting'].includes(state);
    publishActivity({ running, asking: state === 'waiting', ...(!running ? { queue_paused: false } : {}),
      ...(completed ? { attention: completed, unread: true } : {}) });
  }

  function publishActivity(detail) {
    document.dispatchEvent(new CustomEvent('studio-code-activity', { detail: { aid: Number(aid), pid, chat,
      engine, model: turn?.model || '', ...(title ? { title } : {}), ...detail } }));
  }

  function publishQueue(paused, count, remaining) {
    publishActivity({ running: true, queue_paused: paused, queue_count: count,
      ...(Number.isFinite(remaining) ? { queue_until: Date.now() + remaining * 1000 } : {}) });
  }

  function continueActivity() {
    if (turn?.asks.querySelector('.code-ask')) paintActivity('waiting');
    else if (activeTools.size) paintActivity('tool', [...activeTools.values()].at(-1));
    else paintActivity('thinking');
  }

  /** Компьютер закрыт для сессии — к PIN (code.js запомнит этот чат); с чата уже ушли — никуда. */
  function closed() {
    sharing.set(null);
    historyCache.clear();
    if (alive) toPin();
  }

  /* ---- карточки ----------------------------------------------------------------- */

  function updateAskButtons(card) {
    // Мост 0.47.0 примет ответ из этого окна, если окно-владельца хода никто не смотрит (иначе — `owned` словами).
    const disabled = card.hasAttribute('aria-busy') || (foreign && !agent?.answer_takeover);
    for (const button of card.querySelectorAll('button')) button.disabled = disabled;
  }

  function askNode(a) {
    const card = el('div', { class: 'code-ask', 'data-request': String(a.request_id ?? '') });
    const error = el('p', { class: 'error code-ask-error', 'aria-live': 'polite' });
    // Запрос субагента хода (Codex, OpenCode): ответ уходит ему же; без поля — запрос самого хода
    if (typeof a.subtask === 'string' && a.subtask) {
      card.append(el('p', { class: 'code-ask-subtask muted small' }, tr("Подзадача · {0}", a.subtask)));
    }

    async function reply(body) {
      if (card.hasAttribute('aria-busy')) return;
      acted = Date.now();
      card.setAttribute('aria-busy', 'true');
      updateAskButtons(card);
      error.textContent = '';
      try {
        await api('POST', endpoint('/answer'), { request_id: a.request_id, ...body });
      } catch (err) {
        if (err.code === 'gone') card.remove();             // запроса уже нет: ответили в другой вкладке
        else if (err.code === 'closed') closed();
        else {
          card.removeAttribute('aria-busy');
          updateAskButtons(card);
          error.textContent = words(err);
        }
      }
    }

    function action(cls, label, body, accent = false) {
      const b = el('button', { type: 'button', class: `btn ${accent ? 'btn-accent ' : ''}${cls}` }, label);
      b.addEventListener('click', () => reply(body()));
      return b;
    }

    if (a.kind === 'question') {
      const groups = (Array.isArray(a.questions) ? a.questions : []).map((q, i) => {
        const type = q.multi ? 'checkbox' : 'radio';
        const name = `code-ask-${a.request_id}-${i}`;
        const offered = Array.isArray(q.options) ? q.options : [];
        const identities = offered.length > 0 && offered.every((o) => typeof o.id === 'string' && o.id);
        const options = offered.map((o) => el('label', { class: 'code-ask-option' },
          el('input', { type, name, value: String(identities ? o.id : o.label ?? '') }), el('span', {}, String(o.label ?? '')),
          o.description ? el('span', { class: 'muted small' }, String(o.description)) : null));
        // «Свой ответ» (в Claude Code — «Other»): написан — уходит вместо отмеченного
        const own = q.editor ? el('textarea', { class: 'input code-ask-own', rows: '4', maxlength: String(OWN_MAX),
          'aria-label': OWN }, String(q.prefill || ''))
          : el('input', { type: 'text', class: 'input code-ask-own', maxlength: String(OWN_MAX),
            placeholder: OWN, 'aria-label': OWN, autocomplete: 'off' });
        return { q, own, identities, box: el('fieldset', { class: 'code-ask-question' },
          q.header ? el('legend', {}, String(q.header)) : null, el('p', {}, String(q.question ?? '')), ...options,
          own) };
      });
      const go = el('button', { type: 'button', class: 'btn btn-accent code-ask-answer' }, tr("Ответить"));
      go.addEventListener('click', () => {
        const answers = Object.create(null);
        for (const { q, own, identities, box } of groups) {
          const typed = q.editor ? own.value : own.value.trim();
          const inputs = [...box.querySelectorAll('input:not(.code-ask-own)')];
          const picked = inputs.filter((i) => i.checked).map((i) => i.value);
          if (!q.editor && !typed && !picked.length) {
            (inputs[0] || own).focus();
            return;
          }
          answers[String(q.id || q.question || '')] = q.editor ? typed : typed || (identities ? picked : picked.join(', '));
        }
        reply({ decision: 'allow', answers });
      });
      card.append(...groups.map((g) => g.box), el('div', { class: 'code-ask-actions' }, go,
        engine === 'pi' ? action('code-ask-cancel', tr("Отмена"), () => ({ decision: 'deny' })) : null), error);
      return card;
    }

    const instead = el('textarea', { class: 'input code-ask-instead', rows: '2', maxlength: '2000',
      placeholder: INSTEAD, 'aria-label': INSTEAD });
    card.append(el('p', { class: 'code-ask-title' }, phone && a.local
      ? tr("Ожидает подтверждения на телефоне · {0}", agent.name) : tr("{0} просит разрешения", assistant)),
      el('b', { class: 'code-ask-tool' }, message(String(a.tool ?? ''))),
      el('pre', { class: 'code-ask-input' }, JSON.stringify(a.input && typeof a.input === 'object' ? a.input : {}, null, 2)),
      el('div', { class: 'code-ask-actions' },
        phone && a.local ? null : action('code-ask-yes', tr("Да"), () => ({ decision: 'allow' }), true),
        a.always ? action('code-ask-always', engine === 'codex' ? tr("Да, для этой сессии") : tr("Да, больше не спрашивать"), () => ({ decision: 'always' })) : null,
        action('code-ask-no', tr("Нет"), () => ({ decision: 'deny', message: instead.value.trim() || null }))),
      instead, error);
    return card;
  }

  function dropAsk(id) {
    for (const card of feed.querySelectorAll('.code-ask')) {
      if (card.dataset.request === String(id)) card.remove();
    }
  }

  /* ---- события хода ------------------------------------------------------------- */

  const recovery = el('div', { class: 'code-recovery' });
  form.before(recovery);
  function discardQueued(id) {
    const saved = queuedInputs.get(draftKey);
    saved?.delete(id);
    if (!saved?.size) queuedInputs.delete(draftKey);
  }

  function reconcileQueued(items) {
    const saved = queuedInputs.get(draftKey);
    if (!saved) return;
    const pending = new Map(items.map(item => [item.id, item]));
    for (const [id, input] of saved) {
      if (pending.has(id)) input.value = pending.get(id).input_text ?? input.value;
      else if (!unsentFollowups.has(id)) saved.delete(id);
    }
    if (!saved.size) queuedInputs.delete(draftKey);
  }

  function recoverUnsent(data) {
    const items = Array.isArray(data.unsent) ? data.unsent : [];
    if (!items.length || !alive) return;
    for (const item of items) {
      if (unsentFollowups.has(item.id)) continue;
      unsentFollowups.add(item.id);
      const queued = queuedInputs.get(draftKey)?.get(item.id);
      const value = item.input_text ?? item.text ?? queued?.value;
      const suffix = typeof item.input_text === 'string' && item.text.startsWith(item.input_text)
        ? item.text.slice(item.input_text.length) : '';
      const count = item.attachments || [...suffix.matchAll(/\n\[(?:Images|Attachments): (\d+)\]/g)]
        .reduce((sum, match) => sum + Number(match[1]), 0);
      const missing = count > (queued?.images.length || 0);
      const restore = el('button', { type: 'button', class: 'btn btn-sm' },
        item.uncertain ? tr("Доставка не подтверждена. Проверить текст") : tr("Вернуть в поле"));
      const row = el('div', { class: 'code-queue-item' }, el('span', { class: 'code-queue-preview' },
        item.text.slice(0, 120), missing ? el('span', {}, tr("Приложите исходные файлы заново")) : null), restore);
      const recover = () => {
        if (sending || text.value || (!missing && images.length)) {
          showStatus(tr("Сначала освободите поле сообщения"), false);
          return;
        }
        if (missing && images.length < count) {
          showStatus(tr("Приложите исходные файлы заново"), false);
          return;
        }
        text.value = value;
        drafts.set(draftKey, value);
        if (!missing) images = queued?.images || [];
        keepImages();
        autosize();
        row.remove();
        discardQueued(item.id);
        if (agent?.unsent_recovery) api('POST', endpoint('/queue/recovered'), { items: [item.id],
          ...(item.version ? { versions: { [item.id]: item.version } } : {}) }).catch(() => {});
      };
      restore.addEventListener('click', recover);
      recovery.append(row);
      if (items.length === 1 && !item.uncertain && !missing && !text.value && !images.length && !sending) recover();
    }
    showStatus(tr("Очередь не выполнена. Проверьте восстановленные сообщения"), false);
  }

  function finish(data) {
    completedTurns += 1;
    historyCache.delete(historyKey);
    context.turnDone(data);
    metrics.report({ ...turnUsage(data), elapsed: data.turn_ms ?? data.token_elapsed_ms, final: true });
    recoverUnsent(data);
    reconcileQueued([]);
    if (data.not_started || pendingInputs.get(draftKey)?.edit) {
      restoreInput(data.message ? new Error(message(data.message)) : undefined);
    }
    else acknowledgeInput();
    if (data.code === 'writer_active' && engine === 'deepseek') {
      writerActive(typeof data.message === 'string' && data.message ? message(data.message) : '');
    } else if (data.code === 'writer_active') external = true;
    foreign = false;
    if (!external) waitingForRelease = false;
    paintText(true);
    if (turn) {
      for (const step of turn.steps.querySelectorAll('.code-step')) {
        const model = stepData.get(step);
        if (model?.status === 'running') {
          model.status = data.status === 'stopped' ? 'stopped' : 'unknown';
          stepPaint.get(step)?.();
        }
      }
      turn.view.progress.update({}, turn.models);
      sources.update();
      attention = data.attention || null;
      for (const card of turn.asks.querySelectorAll('.code-ask')) card.remove();
      let end = null;
      if (data.status === 'stopped') end = STOPPED;
      // DeepSeek Harness: чат открыт в DSH — слова уже в плашке writer_active, второй строкой в ленте не повторяем
      else if (data.status === 'error' && !(data.code === 'writer_active' && engine === 'deepseek')) {
        end = typeof data.message === 'string' && data.message ? tr("Ошибка: {0}", message(data.message)) : tr("Ошибка");
      }
      if (end) {
        const note = el('p', { class: `code-turn-end${data.status === 'error' ? ' error' : ' muted'}` }, end);
        grow(() => turn.node.querySelector(':scope > .msg-answer-footer').before(note));
      }
      const node = turn.node;
      const answer = turn.view.segments.map((segment) => segment.text).join('');
      const answerModel = data.not_started ? '' : displayModel(data.model) || turn.model;
      const time = Number.isFinite(data.finished_at) && data.finished_at > 0 && data.finished_at <= 8_640_000_000_000
        ? data.finished_at : Date.now() / 1000;
      if (engine === 'codex') {
        const items = [...turn.view.segments.map(segment => segment.block), ...turn.models.map(step => step.id)];
        for (const id of items) {
          if (typeof id === 'string' && id) {
            const key = `${historyKey}/${id}`;
            completedAnswers.delete(key);
            completedAnswers.set(key, { model: answerModel, time });
          }
        }
        while (completedAnswers.size > 256) completedAnswers.delete(completedAnswers.keys().next().value);
      }
      grow(() => answerTools(node, { text: answer, model: answerModel, time }));
    } else {
      loadHistory(false);        // ход кончился раньше снимка: его ответ — уже в истории
    }
    const repaintEditable = !!turn && canRevertPrompt;
    turn = null;
    activeTools.clear();
    paintActivity(data.status === 'error' ? 'error' : data.status === 'stopped' ? 'stopped' : 'done', null, data.attention);
    Promise.all([...pendingPaints]).then(markRead);
    setRunning(false);
    if (repaintEditable) loadHistory(false, true, true);
    taskDone?.();
    usage.refresh();
    queue.clear();
    updateControls();
    idlePoll();
  }

  function turnUsage(data) {
    return { tokens: data.turn_tokens, sessionTokens: context.sessionTokens(),
      output: data.turn_output_tokens, elapsed: data.token_elapsed_ms };
  }

  /** Событие потока; true — поток кончился. */
  function handle(event, data) {
    if (phone && (event === 'turn' || event === 'snapshot' || event === 'activity')) {
      if (event !== 'activity') phoneTurn = data.turn;
      if (event !== 'activity' || 'paused' in data) paused = !!data.paused;
      pause.textContent = paused ? tr("Продолжить") : tr("Пауза");
      pause.hidden = !phoneTurn;
    }
    if (['turn', 'snapshot', 'done'].includes(event)) children?.refresh();
    if (['turn', 'snapshot', 'step', 'step_update', 'result', 'idle', 'done'].includes(event)) {
      queueMicrotask(() => { if (alive) commands.update(running ? turn?.models : []); });
    }
    switch (event) {
      case 'turn':
        foreign = false;
        writerNotice.hidden = true;
        metrics.start('', turnUsage(data));
        setRunning(true);
        activeTools.clear();
        paintActivity('thinking');
        current();
        context.turnStarted();
        return false;
      case 'idle':
        reconcileQueued([]);
        foreign = false;
        queue.clear();
        setRunning(false);
        context.turnLost();
        // Повторное idle не должно вытеснять запрошенный снимок активности.
        if (!['idle', 'done', 'stopped', 'error'].includes(activity.dataset.state)) paintActivity('idle');
        if (turn || reconnecting) { // ход мог кончиться, пока вкладка не получала события
          turn = null;
          syncHistory();
        }
        idlePoll();
        return true;
      case 'snapshot': {
        if (reconnecting) syncHistory();
        foreign = !!data.owner && data.owner !== WINDOW;
        if (data.owner === WINDOW && data.accepted) acknowledgeInput();
        setRunning(true);
        activeTools.clear();
        context.turnLost();
        const t = current();
        if (data.settings) {
          acceptSettings(data.settings);
          t.model = displayModel(effectiveModel);
        }
        paintContext(data.context);
        metrics.start(data.text, turnUsage(data));
        openCode.progress(data.progress?.opencode);
        children?.update(data.progress?.agents, true);
        clearTimeout(paintTimer);
        paintTimer = null;
        t.view.models = t.models = Array.isArray(data.steps) ? data.steps : [];
        for (const step of t.models) if (step.status === 'running') activeTools.set(String(step.id), step.tool);
        grow(() => {
          Object.assign(t.view, renderTimeline(t.steps, { ...data, live: true }));
          reconcileLiveHistory(t);
          t.view.progress.update(data.progress || {}, t.models, true);
          paintResultImages(t.view, t.models);
          // Карточка того же запроса остаётся прежней: набранный ответ, «вместо этого» и отметки снимок не стирает.
          const shownAsks = new Map([...feed.querySelectorAll('.code-ask')].map((card) => [card.dataset.request, card]));
          t.asks.replaceChildren(...(Array.isArray(data.asks) ? data.asks : []).map((a) => {
            const id = String(a.request_id ?? '');
            return (id && shownAsks.get(id)) || askNode(a);
          }));
        });
        if (data.activity) paintActivity(data.activity.state, data.activity.tool);
        else continueActivity();
        sources.update();
        for (const item of Array.isArray(data.followups) ? data.followups : []) showFollowup(item);
        if (agent?.queue_edit) {
          reconcileQueued(data.queue || []);
          queue.update(data.queue || [], data.queue_paused === true, data.remaining);
          publishQueue(data.queue_paused === true && !!data.queue?.length, data.queue?.length, data.remaining);
        }
        updateControls();
        return false;
      }
      case 'input_accepted':
        acknowledgeInput();
        return false;
      case 'followup':
        showFollowup({ ...data, time: data.time ?? Date.now() / 1000 });
        return false;
      case 'followup_sent':
        sentFollowups.add(data.id);
        discardQueued(data.id);
        queue.remove(data.id);
        return false;
      case 'followup_removed':
        followups.get(data.id)?.remove();
        followups.delete(data.id);
        discardQueued(data.id);
        queue.remove(data.id);
        return false;
      case 'queue':
        queue.update(data.items, data.paused === true, data.remaining);
        publishQueue(data.paused === true && !!data.items?.length, data.items?.length, data.remaining);
        updateControls();
        for (const item of data.items || []) {
          const node = followups.get(item.id);
          if (node && typeof item.text === 'string') node.querySelector('.code-user-text').textContent = item.text;
          const saved = queuedInputs.get(draftKey)?.get(item.id);
          const value = typeof item.input_text === 'string' ? item.input_text : item.text;
          if (saved && typeof value === 'string') saved.value = value;
        }
        return false;
      case 'ownership':
        foreign = !!data.owner && data.owner !== WINDOW;
        waitingForRelease = false;
        updateControls();
        return false;
      case 'activity':
        if (turn?.asks.querySelector('.code-ask')) paintActivity('waiting');
        else paintActivity(data.state, data.tool);
        return false;
      case 'settings':
        acceptSettings(data);
        if (turn) {
          turn.model = displayModel(effectiveModel);
          publishActivity({});
        }
        return false;
      case 'context':
        paintContext(data);
        metrics.report(turnUsage(data));
        return false;
      case 'text': {
        paintActivity(turn?.asks.querySelector('.code-ask') ? 'waiting' : 'responding');
        const t = current();
        const delta = typeof data.text === 'string' ? data.text : '';
        metrics.append(delta);
        if (!t.view.active || (data.block && t.view.active.block && t.view.active.block !== data.block)) {
          paintText(true);
          const segment = textSegment('', data.block, data.phase);
          t.view.segments.push(segment);
          t.view.active = segment;
          grow(() => t.steps.append(segment.node));
        }
        t.view.active.block ||= data.block;
        t.view.active.text += delta;
        t.view.active.dirty = true;
        t.view.active.finalized = false;
        if (!paintTimer) paintTimer = setTimeout(paintText, PAINT_MS);
        return false;
      }
      case 'step': {
        const t = current();
        paintText(true);
        t.view.active = null;
        const model = { ...data, text: '', error: false, status: data.status || 'running' };
        t.models.push(model);
        if (model.status === 'running') activeTools.set(String(data.id), data.tool);
        continueActivity();
        grow(() => {
          t.steps.append(stepNode(model));
          t.view.progress.update({}, t.models);
        });
        if (model.status === 'completed') sources.update();
        nav.paint();
        return false;
      }
      case 'progress':
        openCode.progress(data.opencode);
        children?.update(data.agents, true);
        grow(() => current().view.progress.update(data, current().models));
        return false;
      case 'step_update':
      case 'result': {
        const completed = event === 'result';
        if (completed) activeTools.delete(String(data.id));
        for (const step of (turn ? turn.steps : feed).querySelectorAll('details.code-step')) {
          if (step.dataset.id !== String(data.id)) continue;
          const model = stepData.get(step);
          Object.assign(model, completed ? { progress_message: '', output_truncated: false } : {}, data,
            completed ? { status: data.status || (data.error ? 'failed' : 'completed') } : {});
          grow(() => stepPaint.get(step)?.());
        }
        if (turn) grow(() => {
          turn.view.progress.update({}, turn.models);
          if (completed) paintResultImages(turn.view, turn.models);
        });
        if (completed || data.status === 'completed') sources.update();
        continueActivity();
        return false;
      }
      case 'ask': {
        const t = current();
        dropAsk(data.request_id);
        grow(() => t.asks.append(askNode(data)));
        paintActivity('waiting');
        updateControls();
        return false;
      }
      case 'asked':
        dropAsk(data.request_id);
        continueActivity();
        return false;
      case 'done':
        finish(data);
        return true;
      case 'unsent':
        recoverUnsent(data);
        return false;
      case 'offline':
        if (data.wait === true) {     // live без компьютера: поток ждёт online, без опроса
          reconnecting = true;
          setRunning(false);
          paintActivity('offline');
          liveError = WAITING;
          showStatus(liveError);
          return false;
        }
        waitForComputer();
        return true;
      case 'online':                  // компьютер вернулся — сначала live, история после подтверждения связи
        if (opened) openLive(true);
        else reload(true);
        return true;
      case 'closed':
        closed();
        return true;
      default:
        return false;
    }
  }

  /* ---- потоки ------------------------------------------------------------------- */

  function drop() {
    if (controller) controller.abort();
    controller = null;
    metrics.pause();
  }

  function take() {
    drop();
    clearTimeout(retry);
    retry = null;
    controller = new AbortController();
    return controller;
  }

  /** Повтор по таймеру — фоновая просьба: срок PIN компьютера не продлевает. */
  function later(ms) {
    clearTimeout(retry);
    retry = alive && document.visibilityState !== 'hidden' ? setTimeout(() => openLive(true), ms) : null;
  }

  function syncHistory() {
    reconnecting = false;
    if (liveError && status.textContent === liveError) showStatus('');
    liveError = null;
    loadHistory(false, true, true);
    refreshCodeActivity();
  }

  /** Хода нет: live снова через IDLE_POLL_SEC — пока владелец недавно что-то делал в чате. */
  function idlePoll() {
    if (Date.now() - acted < IDLE_POLL_FOR_SEC * 1000) later(IDLE_POLL_SEC * 1000);
  }

  function waitForComputer() {
    reconnecting = true;
    setRunning(false);
    paintActivity('offline');
    liveError = WAITING;
    showStatus(liveError);
    later(RETRY_MS);
  }

  function reconnectAfter(message, delay) {
    reconnecting = true;
    liveError = message;
    showStatus(liveError);
    later(delay);
  }

  async function follow(response, own) {
    let ended = false;
    try {
      for await (const { event, data } of readSSE(response)) {
        if (!alive || own.signal.aborted) return;
        ended = handle(event, data && typeof data === 'object' ? data : {});
        if (ended) break;
      }
    } catch {
      // обрыв: свой (страница ушла, новый поток) или сети — ниже
    }
    if (controller === own) controller = null;
    if (!ended && alive && !own.signal.aborted) {
      metrics.pause();
      reconnectAfter(tr("Связь прервалась"), AGAIN_MS);
    }
  }

  async function openLive(passive = false) {
    if (!alive || document.visibilityState === 'hidden') return;
    const own = take();
    let response;
    try {
      response = await api('GET', endpoint('/live'), undefined,
        { signal: own.signal, ...(passive ? { headers: { 'x-studio-passive': '1' } } : {}) });
    } catch (err) {
      if (!alive || controller !== own) return;
      controller = null;
      if (err.code === 'closed') closed();
      else if (err.status === 404 && err.code === 'not_found') gone();
      else if (err.code === 'offline') waitForComputer();
      else if (transientFailure(err)) reconnectAfter(words(err), RETRY_MS);
      else {
        reconnecting = true;
        liveError = words(err);
        showStatus(liveError);
        reloadButton.hidden = false;      // само не повторится — «Повторить»
      }
      return;
    }
    if (!alive || controller !== own) return;
    reloadButton.hidden = opened && !loadError;
    await follow(response, own);
  }

  function replaceHistory(page, serial) {
    feed.replaceChildren(...messages(page));
    renderedHistory = { serial, nodes: [...feed.children], items: page.items };
    start = Number.isInteger(page.start) ? page.start : 0;
    more.hidden = start <= 0;
  }

  // CLI записывает начало ответа ещё до done. История и snapshot могут прийти в любом порядке.
  // Оставляем узел живого хода с карточками, не меняя кэш истории и номера сообщений.
  function reconcileLiveHistory(t) {
    if (!renderedHistory) return;
    const { items, nodes } = renderedHistory;
    if (!nodes.length || nodes.length !== items?.length || nodes.at(-1) !== t.node.previousElementSibling) return;
    const clarifications = [...t.steps.querySelectorAll('[data-followup] .code-user-text')];
    let first = items.length;
    while (first) {
      const m = items[first - 1];
      if (m.role === 'user') {
        if (m.forkable !== false || m.text !== clarifications.pop()?.textContent) break;
      }
      first--;
    }
    if (first === items.length) return;
    const saved = items.slice(first).filter(m => m.role === 'assistant');
    const ids = new Set([...t.models.map(s => s.id), ...t.view.segments.map(s => s.block)].filter(Boolean));
    const sameItem = saved.some(m => ids.has(m.id) || m.steps?.some(step => ids.has(step.id)));
    // У одного текстового блока нет timeline, а при чтении с диска CLI может назначить новый id.
    if (!sameItem) {
      const text = saved.map(m => m.text).join('').trim();
      if (!text || !t.view.segments.map(s => s.text).join('').trimStart().startsWith(text)) return;
    }
    for (const node of nodes.splice(first)) node.remove();
  }

  function historyEndpoint(before) {
    return `${endpoint()}${engine !== 'claude' ? '&' : '?'}before=${before}`;
  }

  /** История заново. true — сама открыла live или отправила Git-действие, false — готово без этого, undefined —
   * не загрузилась или её обогнала более новая загрузка. Первая удачная загрузка (opened) — даже если не
   * thenLive: первую обогнали (возвращение на экран) или она упала — запрашивает состояние сессии, без него
   * «Отправить» и выбор модели остаются выключенными. */
  async function loadHistory(thenLive, preserveScroll = false, passive = false) {
    clearTimeout(historyRetry);
    historyRetry = null;
    const revision = ++historyRevision;
    const completed = completedTurns;
    const first = thenLive || !opened;
    const snapshot = thenLive && historyCache.get(historyKey);
    const cached = snapshot?.page;
    if (cached) {
      replaceHistory(cached, snapshot.serial);
      sources.update({ before: start, unavailable: !!cached.notice });
      paintChangedFiles();
      if (scroller) scroller.scrollTop = scroller.scrollHeight;
      const action = interactions;
      Promise.all([...pendingPaints]).then(() => {
        if (alive && revision === historyRevision && action === interactions && historyLoading && scroller) {
          scroller.scrollTop = scroller.scrollHeight;
          nav.paint();
        }
      });
    }
    let page;
    let settings = null;
    try {
      if (thenLive && verify) await verify;
      if (!alive) return;
      if (thenLive && cached?.total > 0) settings = loadState();
      page = await api('GET', endpoint(), undefined, passive ? { headers: { 'x-studio-passive': '1' } } : {});
    } catch (err) {
      if (!alive) return;
      if (err.code === 'closed') closed();
      else if (err.status === 404 && err.code === 'not_found') gone();
      else if (revision === historyRevision) loadFailed(err);
      return;
    }
    if (!alive || revision !== historyRevision || completed !== completedTurns) return;
    const previousScroll = scroller?.scrollTop;
    const followed = !preserveScroll || stuck();
    const action = interactions;
    loadRecovered();
    const serial = JSON.stringify([page.start, page.total, page.items]);
    historyCache.delete(historyKey);
    historyCache.set(historyKey, { page, serial, bytes: serial.length * 4 });
    let cacheBytes = [...historyCache.values()].reduce((total, value) => total + value.bytes, 0);
    while (historyCache.size > 12 || cacheBytes > 8 * 1024 * 1024) {
      const key = historyCache.keys().next().value;
      cacheBytes -= historyCache.get(key).bytes;
      historyCache.delete(key);
    }
    // Историю сессии мост не прочёл (формат DeepSeek Harness новее или старее моста): заметка, продолжение работает.
    // Сессия есть, но её папка не сводится к проекту (cwd_mismatch) — свои слова, не «версия».
    const unreadable = page.notice === 'unsupported_format' || page.notice === 'cwd_mismatch';
    if (unreadable) historyNotice.textContent = page.notice === 'cwd_mismatch'
      ? tr("Папка этого чата DeepSeek Harness не совпадает с проектом — историю студия не показывает") : tr("Историю этой версии DeepSeek Harness студия пока не читает");
    historyNotice.hidden = !unreadable;
    if (first && !unreadable && !(Array.isArray(page.items) && page.items.length)) applyDefaults();    // чат без истории — новый
    // Ответ идущего хода остаётся в конце ленты до снимка live (возврат на экран): иначе его текст мигает.
    // Кончился, пока не смотрели, — live ответит idle, и он сам перечитает историю.
    const tail = turn && turn.node === feed.lastElementChild ? turn.node : null;
    const pending = pendingInputs.get(draftKey);
    const submitted = pending && page.items?.[pending.beforeTotal - page.start];
    if (submitted?.role === 'user' && (!pending.edit || submitted.id !== pending.edit.messageId)
        && historyPrompt(historyKey, pending.beforeTotal, submitted).text === pending.value) {
      acknowledgeInput();   // вернуть вложения из памяти до отрисовки истории
    }
    const offset = renderedHistory ? feed.children.length - (tail ? 1 : 0) - renderedHistory.nodes.length : -1;
    const unchanged = renderedHistory?.serial === serial && (tail || renderedHistory.nodes.length === page.items.length)
      && offset >= 0 && (offset === 0 || start < page.start)
      && renderedHistory.nodes.every((node, index) => feed.children[offset + index] === node);
    if (!unchanged) {
      replaceHistory(page, serial);
      if (tail) {
        feed.append(tail);
        reconcileLiveHistory(turn);
      }
    }
    sources.history({ before: start, unavailable: unreadable, replace: !unchanged });
    paintChangedFiles();
    historyEmpty = page.total === 0 && !unreadable;
    paintQuickActions();
    if (!tail) followups.clear();
    if (!tail) turn = null;
    const scrollAtPaint = scroller?.scrollTop;
    if (thenLive) {
      if (settings) await settings;
      if (!settings || page.total === 0) await loadState();
    } else if (first && resolving && !stateRequest) await loadState(passive);
    await Promise.all([...pendingPaints]);
    if (!alive || revision !== historyRevision || completed !== completedTurns) return;
    opened = true;
    attention = page.attention || null;
    if (historyLoading) more.disabled = false;
    historyLoading = false;
    updateControls();
    host.dataset.loaded = '1';
    onReady?.();
    // Навигация вкладок с клавиатуры сохраняет фокус в ряду вкладок.
    if (thenLive && !interactions && !document.activeElement?.matches('[role="tab"]:focus-visible')) focusDesktop(text);
    if (scroller && action === interactions && (!preserveScroll ||
        (!unchanged && Math.abs(scroller.scrollTop - scrollAtPaint) <= 2))) {
      // В коротком окне список навыков начинается с заголовка, история сообщений — с конца.
      scroller.scrollTop = followed && quickActions.hidden ? scroller.scrollHeight : previousScroll;
    }
    nav.paint();
    markRead();
    const initialScroll = scroller?.scrollTop;
    if (thenLive) requestAnimationFrame(() => {
      if (alive && revision === historyRevision && scroller && quickActions.hidden && !nav.target()
          && Math.abs(scroller.scrollTop - initialScroll) <= 2) {
        scroller.scrollTop = scroller.scrollHeight;
        nav.paint();
      }
    });
    if (first && gitAction) {
      const prompt = gitAction;
      gitAction = null;
      submit(prompt);
      return true;
    }
    if (first && startText && startSkill) {   // «Проверить другим помощником»: навык и текст в поле, отправляет человек
      text.value = startText;
      drafts.set(draftKey, startText);
      skills.preset(startSkill);
      startText = startSkill = null;
      autosize();
    } else if (first && startText) {      // чат отдельной копии: задание, перенесённое из чата исходного проекта
      text.value = startText;
      startText = null;
      autosize();
      submit();
      return true;
    }
    if (thenLive) openLive();
    return thenLive;
  }

  /** Ошибка загрузки истории: слова и «Повторить»; связь, сбой моста или шлюза — повтор сам через RETRY_MS. */
  function loadFailed(err) {
    loadError = err.code === 'offline' ? WAITING : words(err);
    showStatus(loadError);
    if (err.code === 'offline') paintActivity('offline');
    reloadButton.hidden = false;
    if ((err.code === 'offline' || transientFailure(err)) && document.visibilityState === 'visible') {
      historyRetry = setTimeout(retryHistory, RETRY_MS);
    }
  }

  function retryHistory() {
    if (opened) loadHistory(false, true, true);
    else reload(true);
  }

  function loadRecovered() {
    reloadButton.hidden = true;
    if (loadError && status.textContent === loadError) showStatus('');
    loadError = null;
  }

  /** «Повторить» (или повтор по таймеру — фоновая просьба): история, затем live, если она его не открыла. */
  async function reload(passive = false) {
    clearTimeout(retry);
    retry = null;
    if (!passive) acted = Date.now();
    reloadButton.hidden = true;
    if (await loadHistory(false, opened, passive) === false) openLive(passive);
  }

  /* ---- действия ----------------------------------------------------------------- */

  function autosize() {
    fitText(text);
  }

  /** Выбор здесь действует в этом чате; умолчания учётки меняются в настройках. */
  function remember() {
    touched = true;
    defaultsNotice.hidden = true;
    paintPicks();
    if (!settingsReady && !resolving) loadState();
  }

  /** quick — текст мимо поля (действие Git, git = true, или быстрое действие): поле и вложения не трогает. */
  async function submit(quick = null, git = !!quick, edit = null) {
    if (edit && (promptActionsDisabled() || composing || foreign || external || queue.paused() || !edit.source.isConnected)) {
      throw new Error(tr("Обновите историю и повторите действие"));
    }
    if (resolving || historyLoading || !settingsReady || composing) return;
    if (queue.paused()) { showStatus(tr("Сначала завершите редактирование очереди")); return; }
    const fromComposer = !quick && !edit;
    if (fromComposer) quote.fold();          // цитата — в начало поля: дальше обычное поле
    const typed = edit?.text ?? quick ?? text.value;
    let value = typed;
    if (quick && ((git && !hasGit) || running)) {
      showStatus(running ? tr("Дождитесь завершения задания в чате") : tr("Git недоступен — обновите статус проекта"));
      return;
    }
    if (copying || sending || adding || resolving || foreign || external) {
      if (edit) throw new Error(tr("Обновите историю и повторите действие"));
      return;
    }
    let lead = null;
    if (fromComposer) {
      const selected = skills.selected();
      composing = true;
      updateControls();
      try {
        lead = await skills.lead();
      } catch (err) {
        if (alive) {
          if (err.code === 'closed') closed();
          else showStatus(words(err));
        }
        return;
      } finally {
        composing = false;
        if (alive) updateControls();
      }
      if (!alive) return;
      if (text.value !== typed || skills.selected() !== selected || quote.value()) {
        showStatus(tr("Задание изменилось — проверьте текст и отправьте снова"));
        return;
      }
      if (lead) {
        value = [lead.text, typed].filter((s) => s.trim()).join('\n\n');
        if (value.length > 100000) {
          showStatus(tr("Навык вместе с уточнением длиннее 100 000 знаков"));
          return;
        }
      }
      if (copying || sending || adding || resolving || foreign || external) return;
    }
    if (!value.trim() && !(edit?.files || images).length) return;
    if (running) {
      if (!agent?.chat_control) {
        showStatus(tr("Обновите мост для отправки уточнений во время работы"));
        return;
      }
      const sentImages = images;
      const requestId = sendId(value, sentImages);
      sending = true;
      skills.close();
      updateControls();
      try {
        const result = await api('POST', endpoint('/steer'), { text: value, request_id: requestId,
          ...(agent?.queue_edit && delivery.value === 'queue' ? { mode: 'queue' } : {}),
          ...attachmentBody(sentImages) });
        sendIds.delete(draftKey);
        if (result.repeat === 'turn') {      // это задание уже ушло ходом (обрыв связи раньше): второй раз — нет
          if (text.value === typed) { text.value = ''; drafts.delete(draftKey); autosize(); }
          if (lead) skills.clear();
          images = images.filter((i) => !sentImages.includes(i));
          keepImages();
          if (alive) showStatus(tr("Это задание уже принято"), false);
          return;
        }
        if (unsentFollowups.has(result.id)) return;
        if (result.mode === 'queue' && !sentFollowups.has(result.id)) {
          if (!queuedInputs.has(draftKey)) queuedInputs.set(draftKey, new Map());
          queuedInputs.get(draftKey).set(result.id, { value, images: sentImages });
        }
        if (text.value === typed) { text.value = ''; drafts.delete(draftKey); autosize(); }
        if (lead) skills.clear();
        images = images.filter((i) => !sentImages.includes(i));
        keepImages();
        if (alive) showStatus(result.mode === 'queue' ? tr("Уточнение принято — будет выполнено после текущего ответа")
          : tr("Уточнение отправлено в текущее задание"), false);
      } catch (err) {
        if (!unknownOutcome(err)) sendIds.delete(draftKey);
        if (alive) {
          if (err.code === 'closed') closed();
          else {
            if (err.code === 'owned') foreign = true;
            showStatus(words(err));
            if (err.code === 'idle' || err.code === 'conflict') openLive();
          }
        }
      } finally {
        sending = false;
        if (alive) updateControls();
      }
      return;
    }
    const sentImages = edit?.files ?? (quick ? [] : images);
    const requestId = edit ? crypto.randomUUID().replaceAll('-', '') : git ? null : sendId(value, sentImages);
    acted = Date.now();
    sending = true;
    updateControls();
    attach.disabled = true;
    paintImages();
    send.disabled = true;
    showStatus('');
    const prompt = { role: 'user', text: value, images: sentImages, live: true, time: acted / 1000 };
    const mine = messageNode(prompt);
    pendingInputs.set(draftKey, { value, typed, lead: lead?.item || null, images: sentImages, time: prompt.time,
      mine, quick: !fromComposer, edit });
    if (!edit) grow(() => feed.append(mine));
    if (fromComposer) { text.value = ''; skills.clear(); }
    skills.close();              // меню «/» само не закрывается после отправки
    autosize();
    const own = take();          // уход с экрана или с чата этот запрос не обрывает: ход, может, уже принят
    let response;
    let posted = false;
    try {
      // Старое сообщение с таким же текстом не подтверждает принятие нового задания.
      const before = await api('GET', endpoint(), undefined, { signal: own.signal });
      prompt.position = edit ? edit.position : before.total;
      const pending = pendingInputs.get(draftKey);
      if (pending) pending.beforeTotal = prompt.position;
      posted = true;
      response = await api('POST', endpoint('/turn'), { text: value, model: model.value || null,
        effort: effort.value || null,
        ...openCode.options(),
        ...(edit ? { replace_message_id: edit.messageId } : {}),
        ...(access.value ? { [phone ? 'android_mode' : 'access']: access.value } : {}),
        ...(requestId ? { request_id: requestId } : {}),
        ...attachmentBody(sentImages) }, { signal: own.signal });
    } catch (err) {
      if (own.signal.aborted) return;
      if (!alive) {
        const pending = pendingInputs.get(draftKey);
        if (!pending || pending.mine !== mine) return;
        pending.mine = null;
        if (posted && requestId && unknownOutcome(err)) return;
        pendingInputs.delete(draftKey);
        if (sendIds.get(draftKey)?.id === requestId) sendIds.delete(draftKey);
        if (!pending.quick && !isSectionLocked('code')) {
          const next = drafts.get(draftKey);
          drafts.set(draftKey, next && next !== typed ? [typed, next].filter(Boolean).join('\n\n') : typed);
          const retained = [...new Set([...sentImages, ...(imageDrafts.get(draftKey) || [])])];
          if (retained.length) imageDrafts.set(draftKey, retained);
        }
        return;
      }
      if (controller === own) controller = null;
      // ответа нет, а ход мост, может быть, уже принял: не возвращать ввод вслепую — сверить с историей
      if (posted && requestId && unknownOutcome(err)) {
        await checkSent();
        return;
      }
      if (requestId && !edit) sendIds.delete(draftKey);
      restoreInput(err);
      if (err.code === 'closed') closed();
      else if (err.status === 404 && err.code === 'not_found') gone();
      else if (err.code === 'offline') waitForComputer();
      else if (err.code === 'writer_active') writerActive(words(err));
      else {
        showStatus(words(err));
        // ход уже идёт (другая вкладка, VS Code) или, может быть, начат (компьютер не ответил вовремя) — смотреть его
        if (err.code === 'running' || err.code === 'timeout') openLive();
      }
      return;
    } finally {
      sending = false;
      updateControls();
      attach.disabled = adding || (!agent?.images && !agent?.attachments);
      paintImages();
    }
    if (requestId && !edit) sendIds.delete(draftKey);
    if (!(response instanceof Response)) {   // повтор отправки, которую мост уже принял (`repeat`): хода второй раз нет
      acknowledgeInput();
      if (controller === own) controller = null;
      if (!alive) return;
      showStatus(tr("Это задание уже принято"), false);
      if (!(await loadHistory(false, true))) openLive();
      return;
    }
    // ход принят (ответ — поток, первое его событие — turn); набранное после — остаётся
    if (!agent?.chat_control) acknowledgeInput();
    images = images.filter((i) => !sentImages.includes(i));
    paintImages();
    if (!alive || document.visibilityState === 'hidden') {     // ушли, пока ход принимали: поток не читать
      own.abort();
      if (controller === own) controller = null;
      return;                    // вернулись на экран — live (onVisibility), в чат — его новая страница
    }
    await follow(response, own);
  }

  let loadingEarlier = null;
  function loadEarlier(options) {
    if (!loadingEarlier) {
      loadingEarlier = fetchEarlier(options).finally(() => { loadingEarlier = null; });
    }
    return loadingEarlier;
  }

  async function fetchEarlier({ showStart = false } = {}) {
    if (historyLoading || start <= 0) return false;
    more.disabled = true;
    const revision = historyRevision;
    nav.paint();
    try {
      const page = await api('GET', historyEndpoint(start));
      if (!alive || revision !== historyRevision) return false;
      const anchor = feed.firstElementChild;
      const top = anchor?.getBoundingClientRect().top;
      feed.prepend(...messages(page));
      await Promise.all([...pendingPaints]);
      if (!alive || revision !== historyRevision) return false;
      const oldStart = start;
      start = Number.isInteger(page.start) ? page.start : 0;
      more.hidden = start <= 0;
      sources.update({ before: start });
      if (showStart) {
        nav.drop();
        followTail = false;
        scroller.scrollTop = 0;
      } else if (anchor?.isConnected) {
        nav.scrollBy(anchor.getBoundingClientRect().top - top);
      }
      if (nav.target() && scroller) nav.pin();
      return start < oldStart;
    } catch (err) {
      if (err.code === 'closed') closed();
      else showStatus(words(err));
      return false;
    } finally {
      more.disabled = false;
      nav.paint();
    }
  }

  more.addEventListener('click', () => loadEarlier({ showStart: true }));
  scroller.addEventListener('scroll', trackScroll, { passive: true });
  const feedObserver = new MutationObserver(() => { nav.paint(); paintQuickActions(); });
  feedObserver.observe(feed, { childList: true });

  async function stopTurn() {
    if (!running || stop.disabled) return;
    stopping = true;
    updateControls();
    try {
      await api('POST', endpoint('/stop'));
    } catch (err) {
      if (err.code === 'closed') closed();
      else if (err.code !== 'idle') showStatus(words(err));     // idle — ход уже кончился
    } finally {
      stopping = false;
      if (alive) updateControls();
    }
  }
  stop.addEventListener('click', stopTurn);

  waitSession.addEventListener('click', () => {
    waitingForRelease = true;
    updateControls();
    if (external) claimSession();
  });
  takeSession.addEventListener('click', () => claimSession(external));

  model.addEventListener('change', () => { updateEfforts(); remember(); });
  if (USAGE_BY_MODEL.has(engine)) model.addEventListener('change', () => usage.refresh());
  effort.addEventListener('change', remember);
  access.addEventListener('change', remember);
  text.addEventListener('input', () => {
    acted = Date.now();
    autosize();
    if (text.value) drafts.set(draftKey, text.value);
    else drafts.delete(draftKey);
    paintCopy();
  });
  enterSends(text, () => form.requestSubmit());
  form.addEventListener('submit', (event) => {
    event.preventDefault();
    submit();
  });

  /* Ушли с экрана — поток долой: пока его нет, сервер шлёт push. Вернулись — live, снимок догонит. */
  async function onVisibility() {
    if (document.visibilityState === 'hidden') {
      clearTimeout(claimTimer);
      clearTimeout(retry);
      retry = null;
      clearTimeout(historyRetry);
      historyRetry = null;
      clearTimeout(stateRetry);
      stateRetry = null;
      if (!sending) drop();      // идущий «Отправить» обрывает сам, узнав, принят ли ход
    } else if (!sending) {
      acted = Date.now();
      if (external && waitingForRelease) claimSession();
      if (stateError && !stateRequest) loadState(true);
      if (opened) {
        reconnecting = true;
        openLive();
      } else if (!(await loadHistory(false, true))) openLive();
    }
  }
  function onOnline() {
    if (document.visibilityState !== 'visible' || sending) return;
    if (stateRetry) loadState(true);
    if (opened) {
      reconnecting = true;
      openLive(true);
    } else if (historyRetry) retryHistory();
  }
  function onOffline() {
    if (!opened || sending || document.visibilityState !== 'visible') return;
    drop();
    reconnectAfter(tr("Нет связи с сервером"), RETRY_MS);
  }
  document.addEventListener('visibilitychange', onVisibility);
  window.addEventListener('online', onOnline);
  window.addEventListener('offline', onOffline);
  scroller?.addEventListener('scroll', markRead, { passive: true });

  setRunning(false);
  nav.paint();
  loadHistory(true);

  return {
    focus() { if (alive) focusDesktop(text); },
    refreshBlocked() { return adding || sending || (pendingInputs.get(draftKey)?.images.length > 0); },
    unmount() {
      alive = false;
      askObserver.disconnect();
      sharing.unmount();
      selQuote?.unmount();
      msgMenu.unmount();
      sessionPopup?.unmount();
      branchPopup?.unmount();
      pictures.unmount();
      statusControls.unmount();
      find.unmount();
      for (const view of picks.values()) view.unmount();
      visualizations.unmount();
      unsubscribeGit?.();
      context.unmount();
      usage.unmount();
      changedFiles.unmount();
      sources.unmount();
      hints?.unmount();
      skills.unmount();
      queue.unmount();
      subtaskControl.unmount();
      commands.unmount();
      stateRequest?.abort();
      document.removeEventListener('visibilitychange', onVisibility);
      window.removeEventListener('online', onOnline);
      window.removeEventListener('offline', onOffline);
      nav.unmount();
      scroller.removeEventListener('scroll', trackScroll);
      tailObserver.disconnect();
      if (followFrame !== null) cancelAnimationFrame(followFrame);
      scroller?.removeEventListener('scroll', markRead);
      for (const event of ['pointerdown', 'wheel', 'keydown']) workspace?.removeEventListener(event, interacted);
      feedObserver.disconnect();
      if (!sending) drop();      // «Отправить» оборвёт поток сам, сняв черновик принятого хода
      else metrics.pause();
      clearTimeout(retry);
      clearTimeout(historyRetry);
      clearTimeout(stateRetry);
      clearTimeout(paintTimer);
      clearTimeout(claimTimer);
    },
  };
}
