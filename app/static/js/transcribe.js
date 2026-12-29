import { language, message as serverMessage, tr } from './i18n.js';
import { minutesKind } from './minutes.js';
/* Раздел «Звук» (#/transcribe) — раскладка Б спеки 2026-10-20 (раздел 6.3).
 *
 * Слева — записи по дням (имя, длительность, состояние), справа — выбранная:
 * длительность, число собеседников, время, «Копировать», «Скачать ▾» (txt, docx, srt), «Удалить»,
 * плеер исходной записи и реплики «Собеседник N · мм:сс». Идущая — состояние словами и «Отменить».
 * Внизу — выбор источника, язык, параметры, загрузка и запись. На телефоне список выезжает по кнопке в шапке.
 *
 * Загрузка — XMLHttpRequest (ход в процентах над кнопкой загрузки, `.tr-sending`, и «Отменить загрузку» — xhr.abort()):
 * тело — сама запись, имя — заголовком X-Studio-Name
 * (encodeURIComponent; строка запроса попала бы в журнал Apache); 423 запертой студии (XHR идёт
 * мимо api.js) ждёт отпирания и шлёт ту же запись заново. Состояние загрузки — модуля (transfer): уход из
 * раздела её не обрывает, новый экран показывает ход и отмену. Несколько файлов — по одному (sendAll), пока
 * очередь принимает; «Переименовать» — PATCH `name` (расширение сохраняет сервер). Идущие записи опрашиваются
 * раз в POLL_MS. Список — страницами по PAGE (курсор — created и id последней, feed.js), старше —
 * «Показать ещё»; опрос обновляет первую страницу, подгруженные остаются. Выбор — по номеру:
 * запоздалый ответ прежнего выбора вид не занимает (всё это — createPicker, feed.js). Раздел без
 * модели (ctx.hint): записи читаются, скачиваются и удаляются, вместо «Загрузить запись» — подсказка.
 *
 * Правка (спека 2026-10-21-studio-transcript-edit-chat-design, раздел 9): «Править» делает тексты
 * реплик полями, «Сохранить» шлёт PATCH только изменённых номеров (ошибка — словами, черновик цел);
 * черновик `editing` переживает перерисовку того же id (опрос, повторный выбор); ответ, пришедший,
 * когда выбрана уже другая запись, вид не занимает. Пока идёт правка, «Копировать», «Скачать» и
 * «В чат» спрятаны (взяли бы сохранённый текст, «В чат» увёл бы от черновика). «Имена» — окно меток,
 * «Сбросить правки» — DELETE …/edits. Вне правки нажатие по реплике (если не выделен текст), а в правке и вне
 * её — по её времени (кнопка — и с клавиатуры) ставит плеер на её начало, играющая — aria-current по
 * timeupdate. Плеер играет исходник как есть: не играет (событие error — формат браузера, файла нет) —
 * слова `.tr-unplayable` под ним, нажатие по реплике их повторяет. «В чат ▾» → #/chat?transcript=<id>&ask=…; #/transcribe?id=<id> («Открыть» в «В работе»,
 * ссылка «к записи» из чата) выбирает запись после загрузки списка, если её не выбрали сами (нет её —
 * список как обычно), ?id из адреса уходит; принятая запись зовёт jobs.kick(). Текст сервера — только
 * textContent.
 *
 * Язык распознавания (спека 2026-11-21-studio-source-capabilities-design, п. 26): выбор «Авто / Русский / English»
 * в ряду над видом (picker.js, `#tr-language`) — заголовком X-Studio-Language загрузки («Авто» — без него) и полем
 * окна «Расшифровать ещё раз»; у инструмента MCP язык — его поле. Проверка до загрузки (п. 36): длительность записи —
 * `loadedmetadata` по blob URL, пределы — GET /api/transcripts/limits (у инструмента MCP — размер одной части
 * по `studio/limits` и общий предел записи, как для API);
 * длиннее записи целиком — «не подходит» словами и не отправляется, длиннее одного запроса — «будет расшифрована
 * N частями» (`#transcribe-check`). Длительность не прочиталась или пределов нет — решает сервер.
 *
 * «Записать» (п. 38, recorder.js): запись встречи с микрофона рядом с «Загрузить запись» — время, «Пауза» /
 * «Продолжить», «Стоп и расшифровать» (Blob записи уходит тем же путём, что файл, с той же проверкой пределов; её
 * длительность известна сама), «Отменить» (окно: запись стирается). Запись — модуля recorder.js: уход из раздела её не
 * прерывает, новый экран подхватывает её по событию `studio-meeting`. За MEETING_MARGIN до TOTAL_MAX запись встаёт на
 * паузу; проверка до загрузки — с допуском сервера `total_slack`. Записи, оставшиеся в IndexedDB (перезагрузка,
 * закрытая вкладка, отказ загрузки), — «Восстановить запись (мм:сс)», «Скачать запись» (файл с устройства) и
 * «Удалить»; куски стираются, только когда сервер запись принял. На iPhone — строка, что запись встаёт, когда экран
 * гаснет. */
import { api, hooks, me, toLogin } from './api.js';
import { dropFiles } from './chat-drop.js';
import { holdRefresh } from './refresh.js';
import { icon } from './icons.js';
import { actionMenu } from './menu.js';
import { NAMES } from './sections-meta.js';
import { dateTime } from './time.js';
import { busyBlock, createPicker, keep, pickerList } from './feed.js';
import { kick } from './jobs.js';
import { shareDialog } from './chat-share.js';
import { protectedSourceTag, schemaLimits, sectionMcp } from './mcp-sections.js';
import { modelChoiceOptions, modelLabel, sourceOptions } from './models.js';
import { picker } from './picker.js';
import { SPEECH_LANGUAGES, recordingName } from './mic.js';
import { SCREEN_STOPS, discard, meeting, pendingRecordings, restore, startMeeting } from './recorder.js';
import { button, el, field, openDialog, renameDialog, withCard, words } from './ui.js';
import { groupHeader } from './section-tabs.js';

const POLL_MS = 3000;
const PAGE = 60;
const UPLOAD_MAX = 1024 ** 3;           // transcripts.UPLOAD_MAX
const ACCEPT = 'audio/*,video/*,.m4a,.mp3,.wav,.ogg,.opus,.webm,.flac,.aac';
const RUNNING = new Set(['queued', 'working', 'cancelling']);
const CANCELLED = tr("Загрузка отменена.");
const FORMATS = [['txt', tr("Текст .txt")], ['docx', 'Word .docx'], ['srt', tr("Субтитры .srt")]];
const METADATA_MS = 5000;
const ASKS = [['discuss', tr("Обсудить в чате")], ['summary', tr("Составить итоги")], ['tasks', tr("Выделить решения и задачи")]];

let screen = null;
let shownState = null;     // метка записи истории раздела ({ entry: n } — роутер app.js): сюда возвращает hold()
const HOME = '#/transcribe';
/* Загрузка записей — состояние модуля, а не экрана: уход из раздела XHR не обрывает, новый экран раздела
 * подхватывает ход, «Отменить загрузку» и итог. busy — идёт пачка, text — ход словами, abort — отменить идущий
 * файл (null — отменять нечего), note — отказ, случившийся без экрана раздела: его покажет следующий. */
const transfer = { busy: false, checking: false, text: '', abort: null, note: '' };
const TOTAL_MAX = 4 * 3600;     // как transcripts.TOTAL_MAX: длиннее запись целиком не примут
const TOTAL_SLACK = 30;
/* запись встречи встаёт на паузу за MEETING_MARGIN с до TOTAL_MAX: время приходит раз в 250 мс, а длительность,
 * измеренная сервером, чуть расходится со временем страницы (сверх предела — допуск transcripts.TOTAL_SLACK) */
const MEETING_MARGIN = 10;
/* Запись встречи (recorder.js) — модуля: note — слова о ней (пауза на пределе), sending — id записей, что уходят
 * сейчас («Восстановить» их не предлагает). */
const recording = { note: '', sending: new Set() };

/** Время записи встречи: у TOTAL_MAX — пауза и слова (длиннее не примут, записанное цело). */
function meetingTick(seconds, paused) {
  if (paused || seconds < TOTAL_MAX - MEETING_MARGIN) return;
  recording.note = tr("Запись достигла {0} — остановите её и расшифруйте", span(TOTAL_MAX));
  meeting()?.pause();
}

/** Имя записи встречи по её началу: «Запись 2026-11-21 14-05» (без «:» — имя файла выгрузки). */
function meetingName(started) {
  const d = new Date(started);
  const two = (x) => String(x).padStart(2, '0');
  return tr("Запись {0}", `${d.getFullYear()}-${two(d.getMonth() + 1)}-${two(d.getDate())} ${two(d.getHours())}-${two(d.getMinutes())}`);
}
// перезагрузка стёрла бы несохранённую правку или оборвала пачку загрузок (между файлами holdRefresh не держит) —
// автоматическую (refresh.js) они запрещают
document.addEventListener('studio-before-auto-refresh', (event) => {
  if (screen?.dirty() || screen?.saving()) {
    event.detail?.add('transcribe', tr("Изменения расшифровки"));
    event.preventDefault();
  }
  if (transfer.busy || transfer.checking) {
    event.detail?.add('transcribe', tr("Идёт передача файлов"));
    event.preventDefault();
  }
});

function clock(sec) {
  const s = Math.max(0, Math.floor(sec || 0));
  const h = Math.floor(s / 3600);
  const mm = String(Math.floor((s % 3600) / 60)).padStart(2, '0');
  const ss = String(s % 60).padStart(2, '0');
  return h ? `${h}:${mm}:${ss}` : `${mm}:${ss}`;
}

/** Предел словами: целые часы — «4 ч», иначе минуты. */
function span(sec) {
  return sec % 3600 === 0 ? tr("{0} ч", sec / 3600) : tr("{0} мин", Math.round(sec / 60));
}

/** Длительность файла по его метаданным в браузере, с; не прочиталась (формат, webm без длительности) — null. */
function durationOf(file) {
  return new Promise((resolve) => {
    const url = URL.createObjectURL(file);
    const probe = el('audio', { preload: 'metadata' });
    let timer = null;
    const done = (value) => {
      clearTimeout(timer);
      probe.removeAttribute('src');
      URL.revokeObjectURL(url);
      resolve(Number.isFinite(value) && value > 0 ? value : null);
    };
    probe.addEventListener('loadedmetadata', () => done(probe.duration), { once: true });
    probe.addEventListener('error', () => done(null), { once: true });
    timer = setTimeout(() => done(null), METADATA_MS);
    probe.src = url;
  });
}

const languageOptions = (value) => SPEECH_LANGUAGES.map(([id, label]) => el('option', { value: id, selected: id === value }, label));

function languageCode(value) {
  const key = value.toLowerCase();
  if (!key || key === 'automatic' || key === 'авто') return 'auto';
  if (key === 'russian' || key === 'русский' || /^ru[-_]/.test(key)) return 'ru';
  if (key === 'english' || key === 'английский' || /^en[-_]/.test(key)) return 'en';
  return key;
}

/** Страница подписывает язык, инструмент получает ровно объявленное им значение. */
function toolLanguages(prop, required) {
  const fallback = () => el('option', { value: 'auto', 'data-omit': true }, tr("По умолчанию"));
  if (!prop) return [fallback()];
  const declared = typeof prop.const === 'string' ? [prop.const]
    : Array.isArray(prop.enum) ? prop.enum.filter((value) => typeof value === 'string') : null;
  if (declared?.length) {
    const choices = declared.map((value) => {
      const code = languageCode(value);
      const label = SPEECH_LANGUAGES.find(([id]) => id === code)?.[1] || value;
      const distinct = declared.some((other) => other !== value && languageCode(other) === code);
      return el('option', { value }, distinct ? `${label} · ${value}` : label);
    });
    if (!required && !declared.some((value) => languageCode(value) === 'auto')) choices.unshift(fallback());
    return choices;
  }
  const choices = languageOptions('auto');
  if (!required) choices[0].dataset.omit = '';
  if (prop.type === 'string') choices.push(el('option', { value: 'custom', 'data-custom': true }, tr("Другой язык")));
  return choices;
}

function nativeModels(section) {
  return section.links.filter(link => link.connection.proxied).flatMap(({ connection, models, model_labels, russian_only, diarize_models }) =>
    models.map(model => ({ connection, connection_id: connection.id, model, label: model_labels?.[model] || modelLabel(model),
      language: russian_only?.includes(model) ? 'ru' : null, diarization: diarize_models?.includes(model) })));
}

function modelOptions(prop, model) {
  const declared = prop?.['x-studio-asr'];
  const key = model || prop?.default;
  if (!declared || !Object.hasOwn(declared, key)) return {};
  const options = declared[key];
  return { language: ['ru', 'en'].includes(options?.language) ? options.language : null,
    diarization: options?.diarization,
    max_seconds: Number.isSafeInteger(options?.max_seconds) && options.max_seconds > 0 ? options.max_seconds : null };
}

const mcpModels = prop => schemaLimits(prop)?.enum?.filter(value => typeof value === 'string' && value) || [];

function when(ts) {
  return dateTime(ts, { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' });
}

/** Собеседник реплики: имя пользователя — как есть, метка сервера «Собеседник N» — на языке интерфейса. */
function speakerName(s) {
  return s.speaker && s.speaker === s.label ? serverMessage(s.label) : s.speaker;
}

const turnText = s => s.system ? serverMessage(s.text) : s.text;
const speakerLabels = segments => [...new Set(segments.map(s => s.original_label || s.label).filter(Boolean))];

/** Текст расшифровки — как выгрузка .txt. */
export function asText(segments) {
  return segments.map((s) => `${s.speaker ? `${speakerName(s)} · ` : ''}${clock(s.start)}\n${turnText(s)}\n`).join('\n');
}

function findTurns(segments, turns, audio) {
  const prompt = tr("Найти в расшифровке");
  const text = el('input', { class: 'input', id: 'tr-find', type: 'search', autocomplete: 'off', maxlength: 200,
    placeholder: prompt, 'aria-label': prompt });
  const speakers = new Map();
  for (const s of segments) {
    if (!s.label) continue;
    if (!speakers.has(s.label)) speakers.set(s.label, { name: speakerName(s), count: 0 });
    speakers.get(s.label).count++;
  }
  const who = el('select', { class: 'input', id: 'tr-find-who', 'aria-label': tr("По собеседнику") },
    el('option', { value: '' }, tr("Все собеседники")), ...[...speakers].map(([label, row]) =>
      el('option', { value: label }, `${row.name} · ${row.count}`)));
  const changed = el('input', { type: 'checkbox', id: 'tr-find-edited' });
  const status = el('span', { class: 'muted small', role: 'status' });
  const prev = button(tr("Предыдущая"), { class: 'btn btn-sm' }, () => move(-1));
  const next = button(tr("Следующая"), { class: 'btn btn-sm' }, () => move(1));
  const reset = button(tr("Сбросить фильтры"), { class: 'btn-link' }, () => {
    text.value = who.value = '';
    changed.checked = false;
    update();
  });
  const controls = el('div', { class: 'tr-find' }, text, speakers.size ? who : null,
    segments.some(s => s.edited || s.original_label)
      ? el('label', { class: 'check' }, changed, tr("Только изменённые")) : null,
    el('div', { class: 'tr-moves' }, prev, next, status, reset));
  const rows = [...turns.children];
  let matches = rows, at = -1;
  function move(step) {
    if (!matches.length) return;
    matches[at]?.classList.remove('tr-found');
    at = ((at < 0 && step < 0 ? 0 : at) + step + matches.length) % matches.length;
    const node = matches[at];
    node.classList.add('tr-found');
    (node.querySelector('mark') || node).scrollIntoView({ block: 'center' });
    status.textContent = tr("Реплика {0} из {1}", at + 1, matches.length);
  }
  function update() {
    const term = text.value.trim();
    const pattern = term && new RegExp(term.replace(/[.*+?^${}()|[\]\\]/g, '\\$&').replace(/[ёе]/gi, '[её]'), 'iu');
    matches[at]?.classList.remove('tr-found');
    at = -1;
    matches = [];
    rows.forEach((node, i) => {
      const s = segments[i];
      const line = node.querySelector('.tr-text');
      const value = turnText(s);
      const hit = pattern && pattern.exec(value);
      node.hidden = !!((term && !hit) || (who.value && s.label !== who.value)
        || (changed.checked && !(s.edited || s.original_label)));
      if (line.firstElementChild) line.textContent = value;
      if (node.hidden) return;
      matches.push(node);
      if (hit) line.replaceChildren(value.slice(0, hit.index), el('mark', {}, hit[0]), value.slice(hit.index + hit[0].length));
    });
    status.textContent = matches.length ? tr("Реплик: {0}", matches.length) : tr("Совпадений нет");
    prev.disabled = next.disabled = !matches.length;
    reset.hidden = !text.value && !who.value && !changed.checked;
  }
  text.oninput = who.onchange = changed.onchange = update;
  text.onkeydown = event => {
    if (event.key === 'Enter' && !event.isComposing) {
      event.preventDefault();
      move(event.shiftKey ? -1 : 1);
    }
  };
  if (audio) {
    const follow = el('input', { type: 'checkbox', id: 'tr-follow' });
    controls.append(el('label', { class: 'check' }, follow, tr("Следить за речью")));
  }
  update();
  return controls;
}

function build(view, ctx) {
  let editing = null;         // черновики текста и назначений собеседников выбранной записи
  const drafts = new Map();
  let audio = null;            // плеер выбранной записи: перерисовка того же id его не пересоздаёт
  let unplayable = null;       // слова под плеером: браузер запись не играет (событие error)
  let busy = null;             // блок «идёт» выбранной записи (feed.busyBlock): опрос меняет в нём только текст
  let picked = false;          // запись выбрали сами (список, загрузка): ?id из адреса её не перебивает
  // records.current — выбранная запись (с segments, если готова); records.done — старше подгруженных нет
  const records = createPicker({ url: '/api/transcripts', size: PAGE, pollMs: POLL_MS,
    running: (i) => RUNNING.has(i.state), paint: paintList,
    show() {
      error.textContent = '';
      editing = drafts.get(records.current.id) || null;
      paintList();
      paintView();
    },
    fail(err) { error.textContent = words(err); } });
  const { select, refresh } = records;

  const input = el('input', { type: 'file', id: 'transcribe-file', class: 'sr', accept: ACCEPT, multiple: true });
  const add = el('div', { id: 'transcribe-add', hidden: true }, input);
  // Ход загрузки и отмена рядом с кнопкой загрузки, внизу раздела.
  const progress = el('p', { id: 'transcribe-progress', class: 'muted small', 'aria-live': 'polite' });
  const stop = el('button', { type: 'button', class: 'btn btn-sm', id: 'transcribe-cancel' }, tr("Отменить загрузку"));
  stop.addEventListener('click', () => transfer.abort?.());
  const sending = el('div', { class: 'tr-sending', hidden: true }, progress, stop);
  const list = el('nav', { class: 'tr-list', 'aria-label': tr("История записей") });
  // без модели — не загрузить: вместо кнопки подсказка над видом записи (на телефоне список спрятан)
  const aside = el('aside', { class: 'split-aside', id: 'tr-aside' }, list);
  const backdrop = el('div', { class: 'split-backdrop', hidden: true });
  const toggle = el('button', { type: 'button', class: 'btn btn-sm split-toggle', 'aria-label': tr("История записей"),
    'aria-controls': 'tr-aside', 'aria-expanded': 'false' }, icon('list'), el('span', {}, tr("История")));
  const upload = el('button', { type: 'button', class: 'ctl-primary', id: 'transcribe-upload', hidden: !!ctx.hint,
    'aria-label': tr("Загрузить запись"), title: tr("Загрузить запись") }, icon('plus'),
    el('span', { class: 'upload-wide' }, tr("Загрузить запись")), el('span', { class: 'upload-short' }, tr("Загрузить")));
  upload.addEventListener('click', () => input.click());
  const record = el('button', { type: 'button', class: 'ctl-chip', id: 'transcribe-record', hidden: !!ctx.hint }, icon('mic'), tr("Записать"));
  let starting = false;        // запись встречи ждёт разрешения на микрофон
  const mcp = sectionMcp('transcribe', { native: !ctx.hint, fields: ['language'], fileRequired: 'artifact_id',
    sourceLabel: tr("Движок распознавания"), history: false, onChange: paintMcp, onBusy: paintBusy });
  const optionsToggle = el('button', { class: 'ctl-chip', type: 'button', id: 'tr-options-toggle',
    'aria-expanded': 'false', 'aria-controls': 'tr-options', hidden: true }, tr("Параметры запроса"));
  const minutes = minutesKind(true);
  if (ctx.query.get('action') === 'minutes' && [...minutes.options].some(o => o.value === ctx.query.get('form'))) {
    minutes.value = ctx.query.get('form');
  }
  const options = el('div', { class: 'block row', id: 'tr-options', hidden: true }, mcp.fields, minutes);
  optionsToggle.addEventListener('click', () => showOptions(options.hidden));
  const toolbar = el('div', { class: 'composer-opts', id: 'tr-control-row', hidden: !!ctx.hint }, mcp.control, upload, record, add);
  const title = el('h2', { class: 'recognition-title', hidden: true });
  const head = groupHeader(NAMES.transcribe, 'recognition-head', toggle);
  const error = el('p', { class: 'error tr-error', 'aria-live': 'polite' });
  const checked = el('p', { class: 'muted small', id: 'transcribe-check', 'aria-live': 'polite' });
  const body = el('div', { class: 'tr-view' });
  // запись встречи: время, «Пауза», «Стоп и расшифровать», «Отменить»; оставшиеся записи — «Восстановить»
  const recTime = el('span', { class: 'rec-time', id: 'rec-time', role: 'timer' });
  const recPause = el('button', { type: 'button', class: 'btn btn-sm', id: 'rec-pause' });
  const recStop = el('button', { type: 'button', class: 'btn btn-sm btn-accent', id: 'rec-stop' }, icon('stop'), tr("Стоп и расшифровать"));
  const recCancel = el('button', { type: 'button', class: 'btn btn-sm', id: 'rec-cancel' }, tr("Отменить"));
  const recNote = el('p', { class: 'muted small', id: 'rec-note', 'aria-live': 'polite' });
  const recPanel = el('div', { class: 'tr-rec', id: 'rec-panel', hidden: true }, recTime, recPause, recStop, recCancel, recNote);
  const restoreBar = el('div', { class: 'tr-rec', id: 'rec-restore-bar', hidden: true });
  const nativeHint = ctx.hint?.('hint-bar');
  const content = el('div', { class: 'tr-content' }, nativeHint, restoreBar, title, body);
  const composer = el('footer', { class: 'composer tr-composer', id: 'tr-composer' }, recPanel, sending, options, toolbar);
  const main = el('section', { class: 'split-main' }, content, error, checked, mcp.output, composer);
  const root = el('div', { class: 'split transcribe' }, aside, backdrop, main);
  view.append(head, root);
  // Язык загрузки и записи остаётся на одном месте при смене источника.
  const langSelect = el('select', { id: 'tr-language' }, ...languageOptions('auto'));
  const languagePick = picker(root, tr("Язык"), langSelect);
  const customLang = el('input', { id: 'tr-custom-language', autocomplete: 'off', spellcheck: 'false', maxlength: '32' });
  customLang.style.width = '7ch';
  const customLanguage = el('label', { class: 'chip ctl-chip chip-num mcp-field-text', for: customLang.id, hidden: true },
    tr("Код языка"), customLang);
  let preferredLanguage = 'auto';
  langSelect.addEventListener('change', () => {
    paintCustomLanguage();
    if (!customLanguage.hidden) customLang.focus();
    else preferredLanguage = langSelect.value;
  });
  customLang.addEventListener('change', () => {
    if (customLang.value.trim()) preferredLanguage = customLang.value.trim();
  });
  languagePick.wrap.hidden = !!ctx.hint;
  const modelSelect = el('select', { id: 'tr-model', hidden: true });
  mcp.bindMcpModel(modelSelect);
  let native = [], nativeOptions = [], nativeDefault = null, nativeSelected = null;
  let quickAction = ctx.query.get('action');
  const nativeSection = ctx.hint ? Promise.resolve(null) : api('GET', '/api/sections').then(({ sections }) =>
    sections.find(section => section.id === 'transcribe'), () => null);
  nativeSection.then(section => {
    if (!section || !root.isConnected) return;
    native = nativeModels(section);
    nativeOptions = modelChoiceOptions(native);
    nativeDefault = native.findIndex(item => item.connection_id === section.default?.connection_id
      && item.model === section.default?.model);
    mcp.bindApiModels(nativeOptions, () => nativeSelected ?? String(Math.max(0, nativeDefault)), value => {
      nativeSelected = value;
      paintMcp();
    });
    if (quickAction === 'speakers') selectDiarization();
    else if (!mcp.tool) paintMcp();
  });
  mcp.control.after(mcp.operations, modelSelect, languagePick.wrap, customLanguage, optionsToggle);
  modelSelect.addEventListener('change', () => {
    if (!mcp.tool) nativeSelected = modelSelect.value;
    paintModelOptions();
  });

  function panel(open) {
    root.classList.toggle('panel-open', open);
    backdrop.hidden = !open;
    toggle.setAttribute('aria-expanded', String(open));
  }

  /* список */
  const paintRows = pickerList(list, { cls: '', moreId: 'tr-more', empty: tr("Здесь появятся ваши записи"),
    name: (item) => item.name,
    state: (item) => (item.state === 'done' ? clock(item.duration)
      : RUNNING.has(item.state) ? withCard(serverMessage(item.detail), item.card) : item.state === 'cancelled' ? tr("отменено") : tr("ошибка")),
    pick(id) {
      leave(() => {
        panel(false);
        picked = true;
        select(id);
      }, id);
    } });

  function paintList() {
    paintRows(records);
  }

  /* выбранная */
  function download(format) {
    const interfaceLanguage = language();  // Подписи документа, язык распознавания не меняется.
    el('a', { href: `/api/transcripts/${records.current.id}/export?format=${format}&lang=${interfaceLanguage}`, download: '' }).click();
  }

  function confirmDelete(item) {
    const fail = el('p', { class: 'error' });
    const yes = el('button', { type: 'button', class: 'btn btn-danger solid', id: 'tr-delete-confirm' }, tr("Удалить"));
    const dialog = openDialog(root, { id: 'tr-delete-dialog', title: tr("Удалить расшифровку?"), actions: [yes],
      body: [el('p', {}, tr("Расшифровка уйдёт в корзину на 14 дней — оттуда её можно вернуть.")), fail] });
    yes.addEventListener('click', async () => {
      yes.disabled = true;
      try {
        await api('DELETE', `/api/transcripts/${item.id}`);
        dialog.close();
        records.forget(item.id);
        paintView();
        await records.load();
      } catch (err) {
        fail.textContent = words(err);
        yes.disabled = false;
      }
    });
  }

  async function retryDialog(item) {
    if (root.querySelector('#tr-retry-dialog')) return;
    const model = el('select', { class: 'input', id: 'tr-retry-model', disabled: true });
    const lang = el('select', { class: 'input', id: 'tr-retry-language' }, ...languageOptions(item.language || 'auto'));
    const fail = el('p', { class: 'error', 'aria-live': 'polite' });
    const go = el('button', { type: 'button', class: 'btn btn-accent', id: 'tr-retry-confirm', disabled: true }, tr("Расшифровать запись"));
    const dialog = openDialog(root, { id: 'tr-retry-dialog', title: tr("Расшифровать ещё раз"), actions: [go],
      body: [field(tr("Модель"), model, 'model'), field(tr("Язык"), lang, 'language'), fail] });
    let choices;
    try {
      const { sections } = await api('GET', '/api/sections');
      if (!dialog.open || !dialog.isConnected) return;
      const section = sections.find(s => s.id === 'transcribe');
      choices = [...nativeModels(section), ...mcp.sources().flatMap(choice => {
        const prop = choice.tool.schema.properties?.model;
        const sameTool = item.mcp?.server_id === choice.server_id && item.mcp?.tool === choice.tool.name;
        const old = sameTool ? item.mcp.arguments || {} : {};
        const oldModel = prop?.['x-studio-asr'] && (old.engine === 'dictation' || ['dictation', 'gigaam-v3'].includes(old.model))
          ? 'gigaam' : old.model ?? prop?.default;
        const models = mcpModels(prop);
        return (models.length ? models : [null]).map(id => {
          const current = sameTool && (!id || id === oldModel);
          const args = current ? { ...old } : {};
          if (id) args.model = id;
          if (prop?.['x-studio-asr']) delete args.engine;
          return { ...choice, model: id, current, language: modelOptions(prop, id).language,
            label: id ? modelLabel(id) : choice.tool.title || tr("По умолчанию"),
            mcp: { server_id: choice.server_id, tool: choice.tool.name, arguments: args } };
        });
      })];
      if (!choices.length) {
        fail.textContent = tr("Выберите модель в настройках раздела «Звук».");
        return;
      }
      model.append(...modelChoiceOptions(choices));
      const selected = item.mcp ? choices.findIndex(choice => choice.current)
        : choices.findIndex(choice => choice.connection_id === item.connection_id && choice.model === item.model);
      const defaultIndex = choices.findIndex(choice => choice.connection_id === section.default?.connection_id
        && choice.model === section.default?.model);
      model.selectedIndex = selected >= 0 ? selected : Math.max(0, defaultIndex);
      const paintRetryLanguage = () => {
        const choice = choices[model.selectedIndex];
        const tool = choice?.tool;
        const options = choice?.language ? languageOptions(choice.language).filter(option => option.value === choice.language)
          : tool ? toolLanguages(tool.schema.properties?.language, tool.schema.required?.includes('language'))
          .filter(option => !option.hasAttribute('data-custom')) : languageOptions(item.language || 'auto');
        if (tool?.schema.properties?.language?.type === 'string' && item.language
          && !options.some(option => option.value === item.language) && !tool.schema.properties.language.enum
          && !tool.schema.properties.language.const) options.push(el('option', { value: item.language }, item.language));
        const preferred = lang.value || item.language;
        lang.replaceChildren(...options);
        if (options.some(option => option.value === preferred)) lang.value = preferred;
      };
      model.addEventListener('change', paintRetryLanguage);
      paintRetryLanguage();
      model.disabled = go.disabled = false;
    } catch (err) {
      fail.textContent = words(err);
      return;
    }
    go.addEventListener('click', async () => {
      const { connection_id, model: chosen, mcp: source } = choices[model.selectedIndex];
      go.disabled = model.disabled = true;
      fail.textContent = '';
      try {
        const answer = await api('POST', `/api/transcripts/${item.id}/retry`,
          { ...(source ? { mcp: source } : { connection_id, model: chosen }),
            language: lang.selectedOptions[0]?.hasAttribute('data-omit') || (!source && lang.value === 'auto') ? null : lang.value });
        kick();
        if (!dialog.open || !dialog.isConnected) return;
        dialog.close();
        picked = true;
        await records.load();
        await select(answer.id);
      } catch (err) {
        fail.textContent = words(err);
        go.disabled = model.disabled = false;
      }
    });
  }

  /* правка */
  function adopt(got) {                              // ответ PATCH и DELETE — как GET
    if (!records.current || records.current.id !== got.id) return;   // пока сохраняли, выбрали другую
    records.current = got;
    paintView();
  }

  function rename(item) {
    renameDialog(root, { id: 'tr-rename-dialog', name: item.name, async save(name) {
      const got = await api('PATCH', `/api/transcripts/${item.id}`, { name });
      for (const x of records.items) if (x.id === got.id) x.name = got.name;
      paintList();
      adopt(got);
    } });
  }

  function confirmReset(item) {
    const fail = el('p', { class: 'error' });
    const yes = el('button', { type: 'button', class: 'btn btn-danger solid', id: 'tr-reset-confirm' }, tr("Сбросить"));
    const dialog = openDialog(root, { id: 'tr-reset-dialog', title: tr("Сбросить правки?"), actions: [yes],
      body: [el('p', {}, tr("Тексты реплик и имена вернутся к исходному распознаванию.")), fail] });
    yes.addEventListener('click', async () => {
      yes.disabled = true;
      try {
        const got = await api('DELETE', `/api/transcripts/${item.id}/edits`);
        dialog.close();
        drafts.delete(item.id);
        editing = null;
        adopt(got);
      } catch (err) {
        fail.textContent = words(err);
        yes.disabled = false;
      }
    });
  }

  function confirmDropSource(item) {
    const fail = el('p', { class: 'error' });
    const yes = el('button', { type: 'button', class: 'btn btn-danger solid', id: 'tr-source-confirm' },
      tr("Удалить исходник"));
    const dialog = openDialog(root, { id: 'tr-source-dialog', title: tr("Удалить исходник?"), actions: [yes],
      body: [el('p', {}, tr("Расшифровка и MP3-копия останутся. Вернуть исходный файл будет нельзя.")), fail] });
    yes.addEventListener('click', async () => {
      yes.disabled = true;
      try {
        await api('DELETE', `/api/transcripts/${item.id}/source`);
        const got = await api('GET', `/api/transcripts/${item.id}`);
        dialog.close();
        adopt(got);
      } catch (err) {
        fail.textContent = words(err);
        yes.disabled = false;
      }
    });
  }

  function namesDialog(item) {
    const labels = speakerLabels(item.segments);
    const suggestions = el('datalist', { id: 'tr-speaker-name-options' });
    const inputs = labels.map((label) => el('input', { class: 'input', 'data-label': label, maxlength: '60',
      list: suggestions.id, placeholder: serverMessage(label), 'aria-label': tr("Имя: {0}", serverMessage(label)),
      value: item.names[label] || '' }));
    const fail = el('p', { class: 'error' });
    const same = el('p', { class: 'muted small', role: 'status' });
    function checkNames() {
      const names = inputs.map(input => input.value.trim().toLowerCase()).filter(Boolean);
      same.textContent = names.length !== new Set(names).size
        ? tr("Одно имя у нескольких голосов. Проверьте примеры, если это разные люди.") : '';
    }
    inputs.forEach(input => { input.oninput = checkNames; });
    checkNames();
    const voices = new Map(labels.map(label => [label, []]));
    for (const segment of item.segments) {
      const clips = voices.get(segment.label);
      if (clips?.length < 3 && !segment.system) clips.push(segment);
    }
    let preview = null;
    function listen(segment) {
      const player = audio;
      preview?.();
      const stopAt = Math.min(segment.start + 12, segment.end > segment.start ? segment.end : Infinity);
      const progress = () => { if (player.currentTime >= stopAt) stop(); };
      const stop = () => {
        player.removeEventListener('timeupdate', progress);
        player.pause();
        preview = null;
        pause.hidden = true;
      };
      preview = stop;
      pause.hidden = false;
      player.addEventListener('timeupdate', progress);
      seek(segment.start, true);
    }
    const pause = button(tr("Пауза"), { class: 'btn btn-sm', hidden: true }, () => preview?.());
    const samples = label => {
      const examples = voices.get(label);
      if (!examples.length) return null;
      return el('details', { class: 'tr-example' }, el('summary', {}, tr("Примеры реплик")),
        ...examples.map(s => el('p', {}, audio
          ? button(clock(s.start), { class: 'btn btn-sm', 'aria-label': tr("Слушать с {0}", clock(s.start)) },
            () => listen(s)) : clock(s.start), ' ', s.text.length > 180 ? s.text.slice(0, 180) + '…' : s.text)));
    };
    const save = el('button', { type: 'button', class: 'btn btn-accent', id: 'tr-names-save' }, tr("Сохранить"));
    const dialog = openDialog(root, { id: 'tr-names-dialog', lockSection: 'transcribe', title: tr("Имена собеседников"), actions: [pause, save],
      body: [...labels.flatMap((label, i) => [
        el('label', { class: 'tr-name-row' }, el('span', {}, `${serverMessage(label)} →`), inputs[i]), samples(label)]),
        suggestions, same, fail] });
    dialog.addEventListener('close', () => preview?.());
    api('GET', '/api/transcripts/speaker-names').then(({ items }) => {
      if (dialog.open) suggestions.replaceChildren(...items.map((value) => el('option', { value })));
    }).catch(() => {});
    save.addEventListener('click', async () => {
      save.disabled = true;
      const names = Object.fromEntries(inputs.map((input) => [input.dataset.label, input.value.trim() || null]));
      try {
        const got = await api('PATCH', `/api/transcripts/${item.id}`, { names });
        dialog.close();
        adopt(got);
      } catch (err) {
        fail.textContent = words(err);
        save.disabled = false;
      }
    });
  }

  /** Правка выбранной записи изменила хоть одну реплику и не сохранена. */
  function dirty() {
    const item = records.current;
    return !!editing && !!item && editing.id === item.id && !!item.segments
      && ([...editing.drafts].some(([i, text]) => text !== (editing.sent?.texts[i] ?? item.segments[i].text))
        || [...editing.speakers].some(([i, label]) => label !== (editing.sent?.speakers[i] ?? item.segments[i].label)));
  }

  /** Уйти от несохранённой правки (другая запись `to`, другой адрес): «Сохранить» (ушла — уйти), «Не сохранять»
   * (правка отброшена) или «Остаться». Нет правки или та же запись — сразу. */
  function leave(go, to = null) {
    if (!dirty() || (to !== null && to === records.current.id)) {
      go();
      return;
    }
    const item = records.current;
    const fail = el('p', { class: 'error', 'aria-live': 'polite' });
    const keep = el('button', { type: 'button', class: 'btn btn-accent', id: 'tr-unsaved-save' }, tr("Сохранить"));
    const drop = el('button', { type: 'button', class: 'btn btn-danger', id: 'tr-unsaved-drop' }, tr("Не сохранять"));
    const dialog = openDialog(root, { id: 'tr-unsaved', title: tr("Изменения не сохранены"), body: [fail],
      actions: [drop, keep], cancelText: tr("Остаться") });
    keep.addEventListener('click', async () => {
      drop.disabled = true;
      if (editing?.pending) await editing.pending.catch(() => {});
      const saved = !editing || await saveEdits(records.current, keep);
      drop.disabled = false;
      if (!saved) {
        fail.textContent = error.textContent;
        return;
      }
      dialog.close();
      go();
    });
    drop.addEventListener('click', () => {
      dialog.close();
      drafts.delete(item.id);
      editing = null;
      paintView();
      go();
    });
  }

  /** true — правка сохранена (или нечего сохранять); отказ — словами, черновик цел. */
  async function saveEdits(item, save) {
    const own = editing;
    if (own.pending) return false;
    const texts = {};
    const speakers = {};
    for (const [i, text] of editing.drafts) if (text !== item.segments[i].text) texts[i] = text;
    for (const [i, label] of editing.speakers) if (label !== item.segments[i].label) speakers[i] = label;
    if (!Object.keys(texts).length && !Object.keys(speakers).length) {
      drafts.delete(item.id);
      editing = null;
      paintView();
      return true;
    }
    save.disabled = true;
    error.textContent = '';
    own.sent = { texts, speakers };
    own.pending = api('PATCH', `/api/transcripts/${item.id}`, own.sent);
    try {
      const got = await own.pending;
      own.pending = own.sent = null;
      if (drafts.get(item.id) === own) {
        for (const [i, text] of own.drafts) if (texts[i] === text || got.segments[i]?.text === text) own.drafts.delete(i);
        for (const [i, label] of own.speakers) if (speakers[i] === label || got.segments[i]?.label === label) own.speakers.delete(i);
        if (!own.drafts.size && !own.speakers.size) {
          drafts.delete(item.id);
          if (editing === own) editing = null;
        }
      }
      adopt(got);
      return true;
    } catch (err) {
      own.pending = own.sent = null;
      if (records.current?.id === item.id) {
        error.textContent = words(err);
        const currentSave = root.querySelector('#tr-save');
        if (currentSave) currentSave.disabled = false;
      }
      save.disabled = false;
      return false;
    }
  }

  function grow(area) {
    area.style.height = 'auto';
    area.style.height = `${area.scrollHeight}px`;
  }

  function turnNode(s, i, labels, names) {
    const speaker = s.speaker ? `${speakerName(s)} · ` : '';
    const original = s.edited ? s.original : s.text;
    // время реплики — кнопка: перемотка и с клавиатуры, не только нажатием по реплике; в правке — тоже
    const stamp = clock(s.start);
    const time = audio ? el('button', { type: 'button', class: 'tr-seek', 'aria-label': tr("Слушать с {0}", stamp) }, stamp) : null;
    time?.addEventListener('click', (event) => {
      event.stopPropagation();
      seek(s.start, true);
    });
    const changed = s.edited || !!s.original_label;
    const who = el('p', { class: 'tr-who' }, speaker, time || stamp);
    if (!editing) {
      const node = el('div', { class: 'tr-turn', 'data-index': String(i) }, who,
        el('p', { class: 'tr-text' }, turnText(s)), changed ? el('p', { class: 'tr-mark' }, tr("изменено")) : null);
      if (audio) node.addEventListener('click', () => seek(s.start));
      return node;
    }
    const area = el('textarea', { class: 'tr-edit-text', rows: '1', 'aria-label': tr("Реплика {0}", i + 1) });
    area.value = editing.drafts.has(i) ? editing.drafts.get(i) : s.text;
    const revert = el('button', { type: 'button', class: 'btn btn-sm tr-revert' }, tr("вернуть"));
    const mark = el('p', { class: 'tr-mark' }, tr("изменено"), revert);
    const select = s.label && labels.length > 1 ? el('select', { class: 'input tr-turn-speaker',
      'aria-label': tr("Собеседник реплики {0}", i + 1) },
    ...labels.map(label => el('option', { value: label }, names[label] || serverMessage(label)))) : null;
    const originalLabel = s.original_label || s.label;
    if (select) {
      select.value = editing.speakers.get(i) || s.label;
      who.replaceChildren(select, time || stamp);
      select.addEventListener('change', () => {
        editing.speakers.set(i, select.value);
        paintMark();
      });
    }
    const paintMark = () => { mark.hidden = area.value === original && (!select || select.value === originalLabel); };
    area.addEventListener('input', () => {
      editing.drafts.set(i, area.value);
      grow(area);
      paintMark();
    });
    revert.addEventListener('click', () => {
      area.value = original;
      area.dispatchEvent(new Event('input'));
      if (select) {
        select.value = originalLabel;
        select.dispatchEvent(new Event('change'));
      }
    });
    paintMark();
    return el('div', { class: 'tr-turn editing', 'data-index': String(i) }, who, area, mark);
  }

  /* плеер */
  /** Плеер на начало реплики; `button` — нажата кнопка времени (выделение текста не мешает). */
  function seek(start, button = false) {
    if (!button && String(getSelection() || '')) return;      // выделяют текст — не перематывать
    if (audio.error) {                             // запись не играет (формат браузера, файла нет) — сказать снова
      unplayable.hidden = false;
      return;
    }
    audio.currentTime = start;
    audio.play().catch(() => {});                  // запрет браузера — только перемотка
  }

  function playing() {
    const segments = (records.current && records.current.segments) || [];
    let at = -1;
    if (audio && (audio.currentTime > 0 || !audio.paused)) {
      segments.forEach((s, i) => { if (s.start <= audio.currentTime) at = i; });
    }
    for (const node of body.querySelectorAll('.tr-turn')) {
      if (Number(node.dataset.index) !== at) node.removeAttribute('aria-current');
      else if (!node.hasAttribute('aria-current')) {
        node.setAttribute('aria-current', 'true');
        if (!node.hidden && body.querySelector('#tr-follow:checked')) node.scrollIntoView({ block: 'center' });
      }
    }
  }

  /** Готовая MP3-копия или исходник старой записи. При недоступности копии — один переход на исходник. */
  function playerOf(item) {
    const preferred = item.listen_media_id || item.source_media_id;
    if (!preferred) {
      audio?.pause();
      audio = unplayable = null;
      return [];
    }
    if (!audio || audio.dataset.id !== item.id || audio.dataset.preferred !== preferred) {
      audio = el('audio', { class: 'tr-audio', controls: true, preload: 'metadata', 'data-id': item.id,
        'data-preferred': preferred, src: `/api/media/${encodeURIComponent(preferred)}` });
      audio.addEventListener('timeupdate', playing);
      unplayable = el('p', { class: 'muted small tr-unplayable', 'aria-live': 'polite', hidden: true },
        tr("Браузер не воспроизводит эту запись — слушать её и перематывать по репликам здесь нельзя. Текст расшифровки доступен."));
      let triedOriginal = false;
      audio.addEventListener('error', (event) => {
        if (event.currentTarget !== audio) return;
        const original = records.current?.source_media_id;
        if (!triedOriginal && original && original !== preferred) {
          triedOriginal = true;
          audio.src = `/api/media/${encodeURIComponent(original)}`;
        } else unplayable.hidden = false;
      });
    }
    return [audio, unplayable];
  }

  function chatMenu(item) {
    const entries = ASKS.map(([ask, label]) => [label,
      { 'data-ask': ask }, () => ctx.navigate(`chat?transcript=${encodeURIComponent(item.id)}&ask=${ask}`)]);
    entries.push([tr("Подготовить протокол в проекте"), { 'data-ask': 'minutes' }, () => minutesProject(item)]);
    return actionMenu(tr("В чат ▾"), { id: 'tr-chat', cls: 'tr-chat-menu', entries });
  }

  async function minutesProject(item) {
    const select = el('select', { class: 'input', disabled: true });
    const note = el('p', { class: 'muted small', role: 'status' }, tr("Загружаю…"));
    const go = el('button', { type: 'button', class: 'btn btn-accent', disabled: true }, tr("Открыть чат"));
    const dialog = openDialog(root, { id: 'tr-minutes-project', title: tr("Подготовить протокол в проекте"),
      body: [el('label', {}, tr("Проект"), select), note], actions: [go] });
    go.onclick = () => {
      if (!select.value) return;
      dialog.close();
      ctx.navigate(`chat?p=${encodeURIComponent(select.value)}&new=1&transcript=${encodeURIComponent(item.id)}&ask=minutes`);
    };
    try {
      const { items } = await api('GET', '/api/chat-projects');
      if (!dialog.open) return;
      select.replaceChildren(...items.filter((p) => !p.inbox && p.role !== 'viewer')
        .map((p) => el('option', { value: p.id }, p.name)));
      select.disabled = go.disabled = !select.options.length;
      note.textContent = select.options.length ? '' : tr("Сначала создайте проект или получите право записи");
    } catch (error) {
      note.textContent = words(error);
    }
  }

  function paintView() {
    const item = records.current;
    title.textContent = item?.name || '';
    title.hidden = !item;
    if (!item) {
      editing = null;
      busy = null;
      body.replaceChildren(el('p', { class: 'muted tr-empty' }, ctx.hint ? tr("Выберите запись в списке.")
        : tr("Загрузите запись разговора — студия расшифрует её по собеседникам.")));
      return;
    }
    const nodes = [];
    busy = RUNNING.has(item.state) ? busyBlock(busy, item, { id: 'tr-cancel', url: '/api/transcripts',
      fail: (err) => { error.textContent = words(err); }, after: refresh }) : null;
    if (busy) {
      nodes.push(busy.box);
    } else if (item.state !== 'done') {
      nodes.push(el('p', { class: item.state === 'error' ? 'error' : 'muted' }, serverMessage(item.detail)));
    }
    const speakers = item.speakers ? tr("собеседников: {0}", item.speakers) : tr("собеседники не разделены");
    nodes.push(el('p', { class: 'tr-meta muted small' },
      [item.model ? modelLabel(item.model) : '', item.duration ? tr("длительность {0}", clock(item.duration)) : '',
        item.state === 'done' ? speakers : '', when(item.created)]
        .filter(Boolean).join(' · ')));
    if (item.mcp?.protected) nodes.push(protectedSourceTag(tr("Ссылки, добавление в проект и выгрузка истории недоступны")));
    const acts = el('div', { class: 'tr-acts' });
    if (item.state === 'done') {
      const copy = el('button', { type: 'button', class: 'btn btn-sm', id: 'tr-copy' }, tr("Копировать"));
      copy.addEventListener('click', async () => {
        try {
          await navigator.clipboard.writeText(asText(item.segments));
          copy.textContent = tr("Скопировано");
        } catch {
          error.textContent = tr("Буфер обмена недоступен — выделите текст вручную");
        }
      });
      const formats = actionMenu(tr("Скачать ▾"), { id: 'tr-download', entries: FORMATS.map(([format, label]) => [label,
        { 'data-format': format }, () => download(format)]) });
      // во время правки «Копировать», «Скачать» и «В чат» взяли бы сохранённый текст, а не черновик,
      // и «В чат» молча увёл бы от него — их нет до «Сохранить» или «Отмена»
      if (!editing) acts.append(copy, formats);
      if (item.segments && !editing) {
        const edit = el('button', { type: 'button', class: 'btn btn-sm', id: 'tr-edit' }, tr("Править"));
        edit.addEventListener('click', () => {
          editing = { id: item.id, drafts: new Map(), speakers: new Map() };
          drafts.set(item.id, editing);
          paintView();
        });
        acts.append(edit);
      }
      if (item.segments && item.segments.some((s) => s.label)) {
        const names = el('button', { type: 'button', class: 'btn btn-sm', id: 'tr-names' }, tr("Имена"));
        names.addEventListener('click', () => namesDialog(item));
        acts.append(names);
      }
      if (item.edited) {
        const reset = el('button', { type: 'button', class: 'btn btn-sm', id: 'tr-reset' }, tr("Сбросить правки"));
        reset.addEventListener('click', () => confirmReset(item));
        acts.append(reset);
      }
      if (!editing && !item.mcp?.protected) {
        acts.append(chatMenu(item));
        if (quickAction === 'minutes') {
          const minutes = el('button', { type: 'button', class: 'btn btn-sm btn-accent', id: 'tr-quick-minutes' },
            tr("Подготовить протокол в проекте"));
          minutes.addEventListener('click', () => minutesProject(item));
          acts.prepend(minutes);
        }
        // ссылка «Поделиться» на расшифровку (chat_shares.ITEMS): собеседники и время, запись разговора — по выбору
        const share = el('button', { type: 'button', class: 'btn btn-sm', id: 'tr-share' }, tr("Поделиться"));
        share.addEventListener('click', () => shareDialog(root, `/api/transcripts/${encodeURIComponent(item.id)}/share`,
          item.name, api, { kind: 'transcripts', source: !!(item.listen_media_id || item.source_media_id) }));
        acts.append(share);
      }
      if (!editing && item.source_media_id && item.listen_media_id && item.listen_media_id !== item.source_media_id) {
        const drop = el('button', { type: 'button', class: 'btn btn-sm btn-danger', id: 'tr-source-delete' },
          tr("Удалить исходник"));
        drop.addEventListener('click', () => confirmDropSource(item));
        acts.append(drop);
      }
    }
    if (!editing) {
      const ren = el('button', { type: 'button', class: 'btn btn-sm', id: 'tr-rename' }, tr("Переименовать"));
      ren.addEventListener('click', () => rename(item));
      acts.append(ren);
    }
    if (!RUNNING.has(item.state)) {
      if (!editing && item.source_media_id) {
        const repeat = item.state === 'error' || item.state === 'cancelled';
        const retry = el('button', { type: 'button', class: 'btn btn-sm', id: 'tr-retry' },
          repeat ? tr("Повторить") : tr("Расшифровать ещё раз"));
        retry.addEventListener('click', async () => {
          if (!repeat) {
            await retryDialog(item);
            return;
          }
          retry.disabled = true;
          error.textContent = '';
          try {
            const got = await api('POST', `/api/transcripts/${item.id}/retry`,
              item.mcp ? { language: item.language }
                : { connection_id: item.connection_id, model: item.model, language: item.language });
            kick();
            adopt(got);
            await records.load();
          } catch (err) {
            error.textContent = words(err);
          } finally {
            retry.disabled = false;
          }
        });
        acts.append(retry);
      }
      const del = el('button', { type: 'button', class: 'btn btn-sm btn-danger', id: 'tr-delete' }, tr("Удалить"));
      del.addEventListener('click', () => confirmDelete(item));
      acts.append(del);
    }
    nodes.push(acts);
    nodes.push(...playerOf(item));
    if (item.segments) {
      const labels = speakerLabels(item.segments);
      const turns = el('div', { class: 'tr-turns' }, ...item.segments.map((s, i) => turnNode(s, i, labels, item.names)));
      if (!editing && item.segments.length) nodes.push(findTurns(item.segments, turns, audio));
      nodes.push(turns);
      if (item.files?.length) nodes.push(el('div', { class: 'mcp-files' }, ...item.files.map(file =>
        el('a', { href: `/api/media/${encodeURIComponent(file.id)}?download=1`, download: file.name }, file.name))));
      if (editing) {
        const save = el('button', { type: 'button', class: 'btn btn-accent btn-sm', id: 'tr-save' }, tr("Сохранить"));
        const cancel = el('button', { type: 'button', class: 'btn btn-sm', id: 'tr-edit-cancel' }, tr("Отмена"));
        save.disabled = !!editing.pending;
        save.addEventListener('click', () => saveEdits(item, save));
        cancel.addEventListener('click', () => {
          drafts.delete(item.id);
          editing = null;
          paintView();
        });
        nodes.push(el('div', { class: 'tr-edit-bar' }, save, cancel));
      }
    }
    keep(body, nodes);
    for (const area of body.querySelectorAll('.tr-edit-text')) grow(area);
    playing();
  }

  /* загрузка */
  function showOptions(open) {
    options.hidden = !open;
    optionsToggle.setAttribute('aria-expanded', String(open));
  }

  function paintCustomLanguage() {
    customLanguage.hidden = languagePick.wrap.hidden || !langSelect.selectedOptions[0]?.hasAttribute('data-custom');
  }

  function paintLanguage() {
    const schema = mcp.argument('language');
    const language = mcp.tool ? modelOptions(mcp.argument('model'), modelSelect.value).language : native[modelSelect.value]?.language;
    const choices = language ? languageOptions(language).filter(option => option.value === language)
      : mcp.tool ? toolLanguages(schema, mcp.requires('language')) : languageOptions('auto');
    const preferred = choices.find((option) => option.value === preferredLanguage)
      || choices.find((option) => !option.hasAttribute('data-custom')
        && languageCode(option.value) === languageCode(preferredLanguage));
    const custom = choices.find((option) => option.hasAttribute('data-custom'));
    if (!preferred && custom && preferredLanguage !== 'auto') customLang.value = preferredLanguage;
    const selected = preferred || (preferredLanguage !== 'auto' && custom)
      || choices.find((option) => option.value === schema?.default) || choices[0];
    const max = schema?.maxLength;
    customLang.maxLength = Number.isInteger(max) && max > 0 ? Math.min(max, 200) : 32;
    langSelect.replaceChildren(...choices);
    langSelect.value = selected.value;
    languagePick.wrap.hidden = !!ctx.hint && !mcp.tool;
    paintCustomLanguage();
    paintBusy();
  }

  function paintModelOptions() {
    const diarization = modelOptions(mcp.argument('model'), modelSelect.value).diarization !== false;
    for (const key of ['diarization', 'num_speakers']) {
      const control = mcp.fields.querySelector(`[data-field="${key}"]`);
      if (control) (control.closest('label') || control).hidden = !diarization;
    }
    minutes.hidden = !!mcp.tool;
    optionsToggle.hidden = !!mcp.tool && ![...mcp.fields.querySelectorAll('[data-field]')].some(control => {
      const hidden = control.closest('[hidden]');
      return !hidden || hidden === options;
    });
    if (optionsToggle.hidden) showOptions(false);
    paintLanguage();
  }

  function paintMcp() {
    toolbar.hidden = upload.hidden = record.hidden = !!ctx.hint && !mcp.tool;
    if (nativeHint) nativeHint.hidden = !!mcp.tool;
    const previous = modelSelect.value;
    const prop = mcp.argument('model');
    const models = mcp.models();
    const options = mcp.tool ? (models.length ? [sourceOptions('MCP', mcp.source,
      models.map(id => el('option', { value: id }, modelLabel(id))))] : []) : nativeOptions;
    modelSelect.replaceChildren(...options);
    const choices = [...modelSelect.options].map(option => option.value);
    const wanted = mcp.tool ? previous : nativeSelected ?? String(nativeDefault);
    if (choices.includes(wanted)) modelSelect.value = wanted;
    else if (choices.includes(prop?.const ?? prop?.default)) modelSelect.value = prop.const ?? prop.default;
    showOptions(false);
    paintModelOptions();
  }

  function paintBusy() {
    input.disabled = upload.disabled = transfer.busy || mcp.busy || transfer.checking;
    record.disabled = !!meeting() || starting;
    optionsToggle.disabled = customLang.disabled = upload.disabled;
    langSelect.disabled = upload.disabled || langSelect.options.length < 2;
    modelSelect.disabled = upload.disabled;
    mcp.syncModels();
    languagePick.sync();
  }

  /** Проверка до загрузки: записи, которые можно отправить; «не подходит» — в `error`, «частями» — в `checked`.
   * `seconds` — длительность, известная заранее (запись встречи: webm браузера её не называет). */
  async function fit(files, seconds, source, selected) {
    transfer.checking = true;
    paintBusy();
    try {
      const query = selected ? `?${new URLSearchParams({ connection_id: selected.connection_id, model: selected.model })}` : '';
      const modelLimit = source && modelOptions(mcp.argument('model'), source.arguments.model).max_seconds;
      const limits = source ? { max_seconds: Math.min(mcp.maxSeconds || TOTAL_MAX, modelLimit || TOTAL_MAX),
        total_max: TOTAL_MAX, total_slack: TOTAL_SLACK } : await api('GET', `/api/transcripts/limits${query}`).catch(() => null);
      if (!limits) return files;
      const ok = [], refused = [], parts = [];
      for (const file of files) {
        const sec = seconds ?? await durationOf(file);
        if (sec !== null && sec > limits.total_max + (limits.total_slack || 0)) {   // допуск — как на сервере
          refused.push(tr("«{0}» не подходит: длиннее {1}", file.name, span(limits.total_max)));
          continue;
        }
        ok.push(file);
        const count = sec === null ? 1 : Math.ceil(sec / limits.max_seconds);
        if (count > 1) parts.push(tr("«{0}» будет расшифрована {1} частями", file.name, count));
      }
      error.textContent = refused.join(' ');
      checked.textContent = parts.join(' ');
      return ok;
    } finally {
      transfer.checking = false;
      paintBusy();
      screen?.paintUpload();
    }
  }

  /** Ход загрузки модуля (transfer) — в вид: строка хода, «Отменить загрузку», занятая кнопка; отказ без экрана. */
  function paintUpload() {
    sending.hidden = !transfer.busy;
    progress.textContent = transfer.text;
    stop.hidden = !transfer.abort;
    paintBusy();
    if (transfer.note) {
      error.textContent = transfer.note;
      transfer.note = '';
    }
  }

  /** Проверка и загрузка подходящих (файлы и запись встречи); true — приняты все. */
  async function deliver(files, seconds = null, accepted = null) {
    if (transfer.checking || transfer.busy || mcp.busy) return false;
    error.textContent = checked.textContent = '';
    const tool = mcp.tool, server = mcp.serverId;
    const model = mcp.argument('model');
    const noDiarization = modelOptions(model, modelSelect.value).diarization === false;
    let source;
    try { source = mcp.selection(noDiarization ? ['diarization', 'num_speakers'] : []); }
    catch (err) { error.textContent = words(err); return false; }
    const selected = source ? null : native[modelSelect.value];
    if (source && mcp.models().length && modelSelect.value) source.arguments.model = modelSelect.value;
    const option = langSelect.selectedOptions[0];
    let chosen = option?.hasAttribute('data-omit') ? undefined : langSelect.value;
    if (!customLanguage.hidden) {
      chosen = customLang.value.trim();
      if (!chosen) {
        error.textContent = tr("Укажите код языка.");
        customLang.focus();
        return false;
      }
    }
    const ok = await fit(files, seconds, source, selected);
    if (!ok.length || tool !== mcp.tool || server !== mcp.serverId) return false;
    const sent = await sendAll(ok, !source && chosen === 'auto' ? '' : chosen, source, selected, accepted,
      source ? '' : minutes.value);
    return sent && ok.length === files.length;
  }

  input.acceptSharedFiles = (files, accepted) => !input.disabled && deliver(files, null, accepted);
  input.addEventListener('change', () => {
    const files = [...input.files];
    input.value = '';
    if (files.length && !input.disabled) deliver(files);
  });
  dropFiles(main, (files) => deliver(files), () => !upload.hidden && !input.disabled);

  /* запись встречи */
  function paintMeeting() {
    const rec = meeting();
    recPanel.hidden = !rec;
    paintBusy();
    if (!rec) return;
    recPanel.dataset.state = rec.paused ? 'paused' : 'recording';
    recTime.textContent = `${rec.paused ? tr("Пауза") : tr("Идёт запись")} · ${clock(rec.seconds)}`;
    if (recPause.dataset.paused !== String(rec.paused)) {
      recPause.dataset.paused = String(rec.paused);
      recPause.replaceChildren(icon(rec.paused ? 'mic' : 'pause'), rec.paused ? tr("Продолжить") : tr("Пауза"));
    }
    recNote.textContent = [recording.note, rec.safe ? '' : tr("Запись не сохраняется на устройстве — перезагрузка её сотрёт."),
      SCREEN_STOPS ? tr("Когда экран гаснет, запись встаёт: держите его включённым.") : ''].filter(Boolean).join(' ');
  }

  /** «Скачать запись» с устройства: её можно сохранить, даже если расшифровать её не выйдет (предел инструмента). */
  async function saveRecording(item) {
    let blob;
    try {
      blob = await restore(item.id, item.partial);
    } catch (err) {
      error.textContent = words(err);
      return;
    }
    const url = URL.createObjectURL(blob);
    el('a', { href: url, download: recordingName(blob, meetingName(item.started)) }).click();
    setTimeout(() => URL.revokeObjectURL(url), 60000);   // сразу — Safari не успевает начать загрузку
  }

  /** Записи, оставшиеся в IndexedDB: «Восстановить запись (мм:сс)», «Скачать запись» и «Удалить». */
  async function paintRestore() {
    const items = await pendingRecordings({ inactiveOnly: true });
    const rec = meeting();
    const left = items.filter((item) => item.id !== rec?.id && !recording.sending.has(item.id));
    restoreBar.hidden = !left.length;
    restoreBar.replaceChildren(...left.map((item) => {
      const back = el('button', { type: 'button', class: 'btn btn-sm btn-accent rec-restore', 'data-id': item.id },
        tr("Восстановить запись ({0})", clock(item.seconds)));
      back.addEventListener('click', () => recover(item));
      const save = el('button', { type: 'button', class: 'btn btn-sm rec-save', 'data-id': item.id }, tr("Скачать запись"));
      save.addEventListener('click', () => saveRecording(item));
      const drop = el('button', { type: 'button', class: 'btn btn-sm btn-danger rec-discard', 'data-id': item.id }, tr("Удалить"));
      drop.addEventListener('click', () => confirmDrop(async () => {
        await discard(item.id);
        await paintRestore();
      }));
      return el('div', { class: 'tr-rec-item' }, el('span', { class: 'muted small' }, tr("Незаконченная запись · {0}", when(item.started))),
        item.partial ? el('strong', {}, tr("В записи отсутствуют фрагменты")) : back, save, drop);
    }));
  }

  /** «Отменить» запись и «Удалить» оставшуюся — окном: звук стирается с устройства. */
  function confirmDrop(go) {
    const fail = el('p', { class: 'error' });
    const yes = el('button', { type: 'button', class: 'btn btn-danger solid', id: 'rec-drop-confirm' }, tr("Удалить запись"));
    const dialog = openDialog(root, { id: 'rec-drop-dialog', title: tr("Удалить запись?"), actions: [yes],
      body: [el('p', {}, tr("Записанный звук сотрётся с этого устройства — вернуть его нельзя.")), fail] });
    yes.addEventListener('click', async () => {
      yes.disabled = true;
      try {
        await go();
        dialog.close();
      } catch (err) {
        fail.textContent = words(err);
        yes.disabled = false;
      }
    });
  }

  /** Запись встречи — тем же путём, что файл; куски на устройстве стираются, только когда сервер её принял. */
  async function sendMeeting(id, blob, started, seconds) {
    recording.sending.add(id);
    try {
      const file = new File([blob], recordingName(blob, meetingName(started)), { type: blob.type });
      if (await deliver([file], seconds)) await discard(id).catch(() => {});
    } finally {
      recording.sending.delete(id);
      screen?.paintRestore();
    }
  }

  async function recover(item) {
    if (recording.sending.has(item.id)) return;
    let blob;
    try {
      blob = await restore(item.id);
    } catch (err) {
      error.textContent = words(err);
      return;
    }
    await sendMeeting(item.id, blob, item.started, item.seconds);
  }

  record.addEventListener('click', async () => {
    if (meeting() || starting) return;
    error.textContent = '';
    recording.note = '';
    starting = true;
    paintBusy();
    try {
      await startMeeting({ onTick: meetingTick });
    } catch (err) {
      error.textContent = words(err);
    } finally {
      starting = false;
      paintMeeting();
    }
  });
  recPause.addEventListener('click', () => {
    const rec = meeting();
    if (!rec) return;
    if (rec.paused) {
      recording.note = '';
      rec.resume();
    } else {
      rec.pause();
    }
    paintMeeting();
  });
  recStop.addEventListener('click', async () => {
    const rec = meeting();
    if (!rec || recording.sending.has(rec.id)) return;   // уже останавливается
    const seconds = rec.seconds;
    recording.sending.add(rec.id);            // конец записи перерисует «Восстановить» — её там нет
    recording.note = '';
    let blob;
    try {
      blob = await rec.stop();
    } catch (err) {                            // IndexedDB не прочиталась: запись — в «Восстановить» и «Скачать»
      error.textContent = words(err);
      recording.sending.delete(rec.id);
      screen?.paintRestore();
      return;
    }
    await sendMeeting(rec.id, blob, rec.started, seconds);
  });
  recCancel.addEventListener('click', () => {
    const rec = meeting();
    if (rec && !recording.sending.has(rec.id)) confirmDrop(() => rec.cancel());
  });
  /** Время и пауза — каждые 250 мс; конец записи (stop, cancel, сама встала) — и оставшиеся записи. */
  function onMeeting(event) {
    paintMeeting();
    if (!event.detail) paintRestore();
  }
  document.addEventListener('studio-meeting', onMeeting);
  window.addEventListener('focus', paintRestore);
  toggle.addEventListener('click', () => panel(!root.classList.contains('panel-open')));
  backdrop.addEventListener('click', () => panel(false));
  /** ?id адреса («Открыть» в «В работе», «к записи» из чата) — при сборке и при переходе внутри раздела
   * (update): черновик правки той же записи цел (show его не трогает). */
  function follow(wanted) {
    if (wanted) {
      history.replaceState(history.state, '', '#/transcribe');
      picked = false;
    }
    // пока шёл список, запись могли выбрать сами (загрузка, список другого чтения) — её не перебивать
    records.load().then(() => { if (wanted && !picked) select(wanted, true); });
  }
  function selectDiarization() {
    const current = Number(nativeSelected ?? nativeDefault);
    const index = native[current]?.diarization ? current : native.findIndex(item => item.diarization);
    if (index >= 0) {
      nativeSelected = String(index);
      mcp.useNative();
    } else {
      if (!mcp.tool) paintMcp();
      error.textContent = tr("Нет модели с разделением по говорящим.");
    }
  }
  function shortcut(action) {
    if (action === quickAction) return;
    quickAction = action;
    if (action === 'speakers' && native.length) selectDiarization();
    paintView();
  }
  paintView();
  paintUpload();
  paintMeeting();
  paintRestore();
  follow(ctx.query && ctx.query.get('id'));
  if (ctx.file) {
    const start = el('button', { type: 'button', class: 'btn btn-accent', id: 'transcribe-attached' }, tr("Расшифровать"));
    const pending = el('div', { class: 'row' }, el('span', {}, ctx.file.name), start);
    composer.prepend(pending);
    start.onclick = async () => {
      if (input.disabled) return;
      start.disabled = true;
      try { if (await deliver([ctx.file])) pending.remove(); }
      finally { start.disabled = false; }
    };
  }

  /** Закрытие вкладки и ручная перезагрузка с несохранённой правкой — вопрос браузера. */
  function unload(event) {
    if (!dirty()) return;
    event.preventDefault();
    event.returnValue = '';
  }
  window.addEventListener('beforeunload', unload);

  return {
    follow,
    shortcut,
    dirty,
    saving: () => [...drafts.values()].some(draft => draft.pending),
    leave,
    paintUpload,
    paintRestore,
    say(text) { error.textContent = text; },
    /** Запись принята: список, и она выбрана, если несохранённая правка не держит открытую. */
    async accepted(id) {
      picked = true;
      await records.load();
      if (!dirty()) await select(id);
    },
    load: () => records.load(),
    destroy() {
      window.removeEventListener('beforeunload', unload);
      window.removeEventListener('focus', paintRestore);
      document.removeEventListener('studio-meeting', onMeeting);
      mcp.destroy();
      records.stop();
    },
  };
}

/** Отказ загрузки — словами в виде раздела; раздел закрыт — его покажет следующий экран. */
function say(text) {
  if (screen) screen.say(text);
  else transfer.note = text;
}

/** Одна запись; null — принята, строка — отказ словами («Отменить загрузку» — тоже). `label` — «N из M» пачки,
 * `language` — язык распознавания (пусто — «Авто»). */
function send(file, label, language, source, selected, minutesKind) {
  if (file.size > UPLOAD_MAX) return Promise.resolve(tr("Запись больше 1 ГиБ"));
  return new Promise((resolve) => {
    const xhr = new XMLHttpRequest();
    let settled = false;
    const show = (percent) => {
      transfer.text = label ? tr("Загружаю запись {0} · {1}%", label, percent) : tr("Загружаю запись · {0}%", percent);
      screen?.paintUpload();
    };
    const finish = (fail) => {
      if (settled) return;
      settled = true;
      transfer.abort = null;
      screen?.paintUpload();
      resolve(fail);
    };
    xhr.open('POST', '/api/transcripts');
    holdRefresh(xhr);              // автоматическая перезагрузка загрузку не оборвёт (refresh.js)
    xhr.setRequestHeader('Content-Type', file.type || 'application/octet-stream');
    xhr.setRequestHeader('X-Studio-Name', encodeURIComponent(file.name));
    xhr.setRequestHeader('x-studio-csrf', me.csrf);
    if (minutesKind) xhr.setRequestHeader('X-Studio-Minutes', minutesKind);
    if (language) xhr.setRequestHeader('X-Studio-Language', encodeURIComponent(language));
    if (source) xhr.setRequestHeader('X-Studio-MCP', encodeURIComponent(JSON.stringify(source)));
    if (selected) {
      xhr.setRequestHeader('X-Studio-Connection', selected.connection_id);
      xhr.setRequestHeader('X-Studio-Model-Encoded', encodeURIComponent(selected.model));
    }
    xhr.upload.addEventListener('progress', (event) => {
      if (event.lengthComputable) show(Math.round(event.loaded * 100 / event.total));
    });
    xhr.addEventListener('loadend', async () => {
      if (settled) return;           // отменили: ответ уже дан
      transfer.abort = null;
      screen?.paintUpload();
      let answer = null;
      try {
        answer = JSON.parse(xhr.responseText);
      } catch {
        // не JSON — ниже словами по коду
      }
      if (xhr.status === 202 && answer) {
        kick();
        await screen?.accepted(answer.id);
        finish(null);
        return;
      }
      if (xhr.status === 401) toLogin();
      const detail = answer && answer.detail;
      if (xhr.status === 423 && detail && detail.code === 'screen_locked' && hooks.locked) {
        transfer.abort = () => finish(CANCELLED);
        screen?.paintUpload();
        try {
          await hooks.locked();
        } catch (err) {
          finish(words(err));
          return;
        }
        if (!settled) {
          settled = true;
          resolve(send(file, label, language, source, selected, minutesKind));
        }
        return;
      }
      finish(words((detail && detail.message) || (xhr.status ? tr("Ошибка сервера ({0})", xhr.status) : tr("Нет связи с сервером"))));
    });
    transfer.abort = () => {
      finish(CANCELLED);           // до abort(): его loadend (синхронный) видит, что ответ уже дан
      xhr.abort();
    };
    show(0);
    xhr.send(file);
  });
}

/** Несколько записей — по одной, пока сервер принимает (очередь transcripts.QUEUE_MAX); первая неудача или
 * «Отменить загрузку» останавливает пачку, не отправленные называются словами. true — приняты все. */
async function sendAll(files, language, source, selected, accepted, minutesKind) {
  transfer.busy = true;
  transfer.note = '';
  let all = true;
  for (const [i, file] of files.entries()) {
    const fail = await send(file, files.length > 1 ? tr("{0} из {1}", i + 1, files.length) : '', language, source, selected, minutesKind);
    if (fail === null) {
      if (accepted) await accepted(file).catch(() => {});
      continue;
    }
    all = false;
    const left = files.slice(i).map((f) => f.name);
    say(files.length > 1 ? `${fail} ${tr("Не отправлены: {0}", left.join(', '))}` : fail);
    if (fail === CANCELLED) screen?.load();        // сервер мог успеть принять запись целиком — список покажет её
    break;
  }
  transfer.busy = false;
  transfer.text = '';
  screen?.paintUpload();
  return all;
}

export function mount(view, ctx) {
  shownState = history.state;
  screen = build(view, ctx);
}

/** Роутер app.js перед любой сменой адреса (раздел, «Открыть» из «В работе», push, «Назад»): правка не сохранена —
 * адрес назад, вопрос окном; уйти — снова на новый адрес. Как code.js: переход по истории (запись с меткой) не
 * трогает запись, куда ушли, — адрес раздела новой записью, «уйти» — назад на неё. Под блокировкой app.js проверяет
 * раздел, как у «Агентов». true — переход задержан. */
export function hold() {
  if (!screen || !screen.dirty() || location.hash === HOME) return false;
  const target = location.hash;
  if (history.state && history.state.entry) {
    history.pushState(shownState, '', HOME);
    screen.leave(() => history.back());
  } else {
    history.replaceState(shownState, '', HOME);
    screen.leave(() => location.replace(target));
  }
  return true;
}

/** Переход внутри открытого раздела (#/transcribe?id=…): только ?id — правка и прочее состояние целы. */
export function update(ctx) {
  const wanted = ctx.query && ctx.query.get('id');
  screen?.shortcut(ctx.query?.get('action'));
  if (screen && wanted) screen.follow(wanted);
}

export function unmount() {
  if (screen) screen.destroy();
  screen = null;
}
