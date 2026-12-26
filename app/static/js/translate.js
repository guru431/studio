import { language, locale, message as serverMessage, tr } from './i18n.js';
/* Раздел «Перевод» (#/translate) — спека 2026-10-28-studio-translator-design, 6.1–6.4.
 *
 * Шапка — «Перевод» и «Новый перевод» #tl-new (на телефоне — значок с подсказкой). Выборы — picker.js поверх
 * select, как у «Агентов»: модель #tl-model («подключение · модель» из отмеченных раздела, GET /api/sections;
 * нелокальная по `local_models` — « · облако») — в ряду под полем; выбор живёт в памяти экрана, по умолчанию —
 * умолчание раздела, и уходит в каждый запрос (`connection_id`, `model`). Языки — компактный ряд над полем
 * (#tl-source с «Определить язык» первым, ⇄ #tl-swap, #tl-target) в нижнем composer; над ним прокручиваются
 * результат и история. Программная смена значения или опций выбора — затем sync() его кнопки (paintLangs, paintMcp).
 *
 * Нижний composer — поле fieldBox (#tl-input, колонка «очистить», скрепка, микрофон) или плашка #tl-chip: файл/снимок
 * (имя, крестик #tl-chip-x — назад к полю) либо исходник открытой записи-файла (имя — ссылка на файл
 * /api/media/<id>, под ней текст). Скрепка открывает «Файл» (#tl-file-input) / «Фото» (#tl-photo-input); под полем счётчик
 * #tl-count и «Перевести» #tl-go. Правое окно #tl-output — перевод (только чтение), над ним состояние
 * #tl-status, «Остановить» #tl-stop и «Продолжить» #tl-continue, под ним «Копировать» #tl-copy и «Скачать ▾»
 * #tl-export (.txt, .docx, двуязычный .docx; у скана и файла .md — ещё .md), «Прочитать» #tl-read (speech-read.js: проигрыватель — в #tl-read-box,
 * другая запись его убирает), «Абзац к абзацу» #tl-pairs (aria-pressed): вместо #tl-output — таблица #tl-pairs-view, кусок
 * исходника и его перевод строкой; наведение (касание — класс .on) подсвечивает пару. Готовый перевод скана — Markdown распознавания
 * разметкой (renderMarkdown html, как «Сканы»), прочее и идущий — текстом. «Готово, но не всё» (`notice` записи: нераспознанные страницы скана) — #tl-status и
 * строка истории цветом предупреждения, у записи скана рядом — ссылка #tl-scan «Открыть в „Сканах“».
 *
 * «Перевести»: выбран файл — XMLHttpRequest с FormData на /api/translate/files, языки и модель — заголовками
 * X-Studio-* (имя файла — в части формы, не в адресе), 423 запертой студии ждёт отпирания и шлёт тот же файл
 * заново; открыта запись-файл или снимок — POST /<id>/repeat (новая запись из сохранённого исходника); иначе —
 * текст поля POST /api/translate. Принятая запись открывается, зовётся jobs.kick(). Открытая идущая запись
 * опрашивается раз в POLL_MS: GET /<id>?from=k, k — число готовых кусков подряд (сервер шлёт только куски
 * после них), справа — готовые куски с разделителями и `live` идущего. Опрос той же записи перерисовывает только
 * перемены: перевод дописывается в конец, плашка, строки истории и «Показать ещё» — те же узлы, пока их данные те
 * же; aria-live — только у состояния, не у перевода. «Перевести» закрыта, пока принятая запись не открыта.
 *
 * Языки при входе — пара последней записи истории, без истории — «Определить язык» → умолчание сервера.
 * Открытая запись ставит свои: исходник и цель — выбранные; ушёл перевод на другой язык (`result_lang`: исходник
 * уже на языке цели) — это говорит #tl-status, а правый выбор остаётся выбором человека (иначе следующий текст
 * ушёл бы туда же); определённый язык виден в «Определить язык · английский». ⇄ при «Определить язык» берёт определённый
 * язык показанной записи (нет — кнопка закрыта); у готовой текстовой записи окна меняются текстом (запись
 * отпущена), следующий ⇄ меняет тексты обратно вместе с языками. × и ⇄ сильнее перечитывания в пути (deselect).
 *
 * История — createPicker (feed.js) под окнами: по дням, «EN → RU», время, вид, начала исходника и перевода,
 * состояние идущих; нажатие — запись в окнах, крестик — удаление с подтверждением. #/translate?id=<id>
 * («В работе», уведомление, «Поиск») открывает запись после загрузки истории, если её не выбрали сами; ?id из
 * адреса уходит. Раздел без модели (ctx.hint): история читается, скачивается и удаляется, вместо «Перевести»
 * — подсказка. Текст сервера — только textContent.
 *
 * Запись-снимок (translate-photo.js) — над правым окном переключатель «Поверх снимка» (по умолчанию: снимок с
 * переводом блоков вместо #tl-output, слева — только плашка) / «Текстом» (слева распознанный текст, справа
 * перевод). Режим живёт в памяти экрана; оба вида — из одной записи, без нового распознавания. */
import { api, hooks, me, toLogin } from './api.js';
import { dropFiles } from './chat-drop.js';
import { holdRefresh } from './refresh.js';
import { icon } from './icons.js';
import { actionMenu, menuItem, popupMenu } from './menu.js';
import { timeOnly } from './time.js';
import { createPicker, dayTitle, recordSelection } from './feed.js';
import { composerAction, fieldBox } from './field.js';
import { guardFiles, sectionDraft } from './drafts.js';
import { kick } from './jobs.js';
import { shareDialog } from './chat-share.js';
import { mcpHeaders, protectedSourceTag, sectionMcp } from './mcp-sections.js';
import { photoView, RTL } from './translate-photo.js';
import { picker } from './picker.js';
import { apiModelOptions, modelLabel } from './models.js';
import { renderMarkdown } from './markdown.js';
import { DOCUMENT_PHOTO_SIDE, resizePhoto } from './resize-photo.js';
import { clearRead, readAloud } from './speech-read.js';
import { el, openDialog, withCard, words } from './ui.js';

const POLL_MS = 1000;                    // опрос открытой идущей записи
const LIST_POLL_MS = 3000;               // опрос истории, пока в ней что-то идёт
const PAGE = 30;
const TEXT_MAX = 300000;                 // translate_text.TEXT_MAX
const UPLOAD_MAX = 20 * 1024 * 1024;     // documents.DOC_MAX
const AUTO = 'auto';
const LANGUAGE_NAMES = language() === 'en' ? new Intl.DisplayNames([locale()], { type: 'language' }) : null;
const RUNNING = new Set(['queued', 'working', 'cancelling']);
const FILE_ACCEPT = '.pdf,.docx,.doc,.rtf,.odt,.xlsx,.xlsm,.pptx,.vtt,.epub,.fb2,.srt,.eml,.msg,.txt,.md,.csv,.tsv,.json,.jsonl,.xml,.yaml,.yml,.toml,.ini,.log,.py,.js,.ts,.html,.css,.sql,.sh,.ps1';
const PHOTO_ACCEPT = 'image/png,image/jpeg,image/webp';
const FORMATS = [['txt', tr("Текст .txt")], ['md', 'Markdown .md'], ['docx', 'Word .docx'],
  ['bilingual', tr("Двуязычный .docx")], ['layout', tr("В исходном формате")],
  ['bilingual_srt', tr("Двуязычные субтитры .srt")]];
const FILE_KINDS = { pdf: 'PDF', docx: 'Word', xlsx: 'Excel', pptx: 'PowerPoint', srt: 'SRT', txt: 'TXT', md: 'MD' };

let screen = null;

/** 300000 → «300 000». */
function grouped(n) {
  return String(n).replace(/\B(?=(\d{3})+(?!\d))/g, ' ');
}

function capital(text) {
  return text.charAt(0).toUpperCase() + text.slice(1);
}

function timeOf(ts) {
  return timeOnly(ts);
}

function kindLabel(item) {
  if (item.kind === 'text') return tr("текст");
  if (item.kind === 'photo') return tr("фото");
  const ext = String(item.name || '').split('.').pop().toLowerCase();
  return FILE_KINDS[ext] || tr("файл");
}

/** «EN → RU»: исходник — определённый или выбранный («auto» без определённого — «?»), справа — куда переведено. */
function pair(item) {
  const from = item.detected_lang || item.source_lang;
  return `${from === AUTO ? '?' : from.toUpperCase()} → ${(item.result_lang || item.target_lang).toUpperCase()}`;
}

/** Готовые куски подряд с начала (по ним — `?from=`). */
function doneHead(parts) {
  let k = 0;
  for (const p of parts) {
    if (p.n !== k + 1 || p.state !== 'done') break;
    k += 1;
  }
  return k;
}

/** Перевод записи: готовые куски подряд с разделителями, у идущей — ещё перевод идущего куска. */
function translation(rec) {
  const out = [];
  for (const p of rec.parts) {
    if (p.state !== 'done') break;
    out.push(p.text || '', p.sep || '');
  }
  return rec.live ? out.join('') + rec.live : out.slice(0, -1).join('');
}

function build(view, ctx) {
  let alive = true;
  let languages = [];          // [{ code, name }] сервера
  let links = [];              // подключения раздела с отмеченными моделями
  let pending = null;          // выбранный и ещё не отправленный файл или снимок: { file, photo }
  let rec = null;              // открытая запись целиком (GET …/<id>): куски — массивом по порядку
  let loose = '';              // текст справа без записи (⇄ поменял окна местами)
  let touched = false;         // языки выбрал человек: пара из истории их не перебьёт
  let picked = false;          // запись выбрали сами: ?id из адреса её не перебьёт
  let sending = false;
  let choosing = 0;
  let preparing = false;
  let sentText = null;         // текст поля, ушедший «Перевести»: пока его не правили — не черновик
  let timer = null;
  let photo = null;            // вид открытой записи-снимка: { id, node, setMode, update, destroy }
  let photoMode = 'overlay';   // 'overlay' | 'text'
  let listed = false;          // первая страница истории пришла (до неё — не «Здесь появятся ваши переводы»)
  let pollWords = '';          // слова неудачного опроса записи: удачный опрос их уберёт
  let chipKey = '';            // что показывает плашка: та же — не пересобирается
  let mdKey = '';              // какой перевод скана показан разметкой: тот же — не пересобирается
  let pairsOn = false;         // «Абзац к абзацу»: живёт в памяти экрана, как режим снимка
  let pairsKey = '';           // какие пары показаны: те же — не пересобираются
  let statusKey = '';          // что показывает #tl-status: то же — не перерисовывается (aria-live — только перемены)
  let rows = new Map();        // id → { sig, node } строк истории: строка с теми же данными — тот же узел
  const dayNodes = new Map();  // подпись дня → узел
  const selection = recordSelection('translate', me.id);

  const docs = createPicker({ url: '/api/translate', size: PAGE, pollMs: LIST_POLL_MS, polled: true,
    running: (i) => RUNNING.has(i.state),
    paint() {
      listed = true;
      paintHistory();
    },
    show() { open(docs.current); },
    fail(err) { error.textContent = words(err); } });

  /* шапка и языки */
  const model = el('select', { id: 'tl-model' });
  const fresh = el('button', { type: 'button', id: 'tl-new', class: 'ctl-primary', hidden: !!ctx.hint,
    title: tr("Новый перевод"), 'aria-label': tr("Новый перевод") },
  icon('plus'), el('span', { class: 'tl-new-label' }, tr("Новый перевод")));
  const head = el('header', { class: 'head tl-head' }, el('h1', {}, tr("Перевод")), el('span', { class: 'grow' }), fresh);
  const source = el('select', { id: 'tl-source' });
  const target = el('select', { id: 'tl-target' });
  const swap = el('button', { type: 'button', id: 'tl-swap', class: 'icon-btn', 'aria-label': tr("Поменять языки местами"),
    title: tr("Поменять языки местами"), disabled: true }, icon('swap'));
  const langRow = el('div', { class: 'tl-langs' }, source, swap, target);

  /* левое окно */
  // dir="auto": арабский, иврит, персидский — справа налево по первому сильному знаку
  const input = el('textarea', { id: 'tl-input', rows: '1', dir: 'auto', 'aria-label': tr("Текст для перевода"),
    placeholder: tr("Введите или вставьте текст") });
  const chip = el('div', { id: 'tl-chip', class: 'att-chip tl-chip', hidden: true });
  const sourceText = el('div', { class: 'tl-source-text', dir: 'auto', hidden: true });
  const quick = ctx.query?.get('action');
  const fileMode = quick === 'document' || quick === 'subtitles';
  const fileInput = el('input', { type: 'file', id: 'tl-file-input', class: 'sr', accept: FILE_ACCEPT });
  const { button: quickFile } = composerAction('tl-quick-file',
    quick === 'subtitles' ? tr("Выбрать субтитры SRT") : tr("Выбрать документ"), 'clip',
    { type: 'button', class: 'btn btn-sm', hidden: true });
  quickFile.onclick = () => {
    fileInput.accept = quick === 'subtitles' ? '.srt,.vtt' : FILE_ACCEPT;
    fileInput.click();
  };
  const photoInput = el('input', { type: 'file', id: 'tl-photo-input', class: 'sr', accept: PHOTO_ACCEPT });
  const attach = el('button', { type: 'button', class: 'icon-btn attach', id: 'tl-attach',
    'aria-label': tr("Прикрепить файл или фото"), title: tr("Прикрепить файл или фото"), hidden: !!ctx.hint }, icon('clip'));
  const attachMenu = el('div', { class: 'tr-formats', id: 'tl-attach-menu', role: 'menu', 'aria-label': tr("Прикрепить") });
  const attachPopup = popupMenu(attach, attachMenu, { side: 'above' });
  attachMenu.append(menuItem(tr("Файл"), { onSelect: () => { attachPopup.close(true); fileInput.accept = FILE_ACCEPT; fileInput.click(); } }),
    menuItem(tr("Фото"), { onSelect: () => { attachPopup.close(true); photoInput.click(); } }));
  const textBox = fieldBox(input, { attach, fit: true });
  const preserve = el('input', { type: 'checkbox', id: 'tl-preserve', checked: true });
  const preserveField = el('label', { class: 'check small', hidden: true }, preserve, tr("Сохранить макет документа"));
  const sourceContent = el('div', { class: 'tl-source-content', hidden: true }, chip, preserveField, sourceText);
  textBox.box.prepend(sourceContent);
  const count = el('span', { id: 'tl-count', class: 'muted small tl-count composer-count' });
  const { button: goBtn } = composerAction('tl-go', tr("Перевести"), 'translate', { type: 'button', hidden: !!ctx.hint });
  const mcp = sectionMcp('translate', { native: !ctx.hint, fields: ['text', 'source_lang', 'target_lang', 'source_language', 'target_language'],
    onChange: paintMcp, onBusy: paintGo, onText(value) { loose = value; paintRight(); },
    async onHistory(item) {
      const tid = item.result?.translation_id;
      if (!tid || !alive) return;
      const mine = choosing;
      await docs.load();
      if (alive && mine === choosing && !rec && !pending) {
        picked = true;
        await docs.select(tid);
      }
    } });
  const bar = el('div', { class: 'composer-bar composer-compact' },
    el('div', { class: 'composer-opts' }, mcp.control, mcp.fields, quickFile, count), ctx.hint ? null : goBtn);
  const left = el('div', { class: 'composer tl-left', id: 'tl-composer' }, langRow, textBox.box, textBox.error, bar,
    fileInput, photoInput, attachMenu);

  /* правое окно */
  const status = el('p', { id: 'tl-status', class: 'tl-status small', 'aria-live': 'polite' });
  const stop = el('button', { type: 'button', id: 'tl-stop', class: 'btn btn-sm', hidden: true }, tr("Остановить"));
  const cont = el('button', { type: 'button', id: 'tl-continue', class: 'btn btn-sm', hidden: true }, tr("Продолжить"));
  const scanLink = el('a', { id: 'tl-scan', class: 'small', hidden: true }, tr("Открыть в «Сканах»"));
  const outText = document.createTextNode('');   // перевод одним текстовым узлом: растёт — дописывается
  const output = el('div', { id: 'tl-output', class: 'tl-output', dir: 'auto', 'data-placeholder': tr("Перевод") }, outText);
  const copy = el('button', { type: 'button', id: 'tl-copy', class: 'btn btn-sm' }, tr("Копировать"));
  const formats = actionMenu(tr("Скачать ▾"), { id: 'tl-export', cls: 'tl-formats', entries: FORMATS.map(([key, label]) => [label,
    { 'data-format': key }, () => download(key)]) });
  const readBtn = el('button', { type: 'button', id: 'tl-read', class: 'btn btn-sm' }, tr("Прочитать"));
  const readBox = el('div', { id: 'tl-read-box', class: 'read-box' });
  // ссылка «Поделиться» на перевод (chat_shares.ITEMS): исходный текст и перевод, исходный файл — по выбору
  const shareBtn = el('button', { type: 'button', id: 'tl-share', class: 'btn btn-sm' }, tr("Поделиться"));
  shareBtn.addEventListener('click', () => {
    if (rec) shareDialog(root, `/api/translate/${encodeURIComponent(rec.id)}/share`, rec.name, api,
      { kind: 'translations', source: rec.kind !== 'text' });
  });
  // «Абзац к абзацу»: кусок исходника и его перевод строкой таблицы вместо #tl-output (куски — пары API)
  const pairsBtn = el('button', { type: 'button', id: 'tl-pairs', class: 'btn btn-sm', 'aria-pressed': 'false' }, tr("Абзац к абзацу"));
  const pairsBody = el('tbody');
  const pairsView = el('div', { id: 'tl-pairs-view', class: 'tl-pairs-wrap', hidden: true },
    el('table', { class: 'tl-pairs' }, el('thead', {}, el('tr', {}, el('th', {}, tr("Исходник")), el('th', {}, tr("Перевод")))),
      pairsBody));
  pairsBtn.addEventListener('click', () => {
    pairsOn = !pairsOn;
    pairsBtn.setAttribute('aria-pressed', String(pairsOn));
    paintRight();
  });
  // касание отмечает пару (наведения на телефоне нет); на компьютере пару подсвечивает и наведение
  pairsBody.addEventListener('click', (e) => {
    const row = e.target.closest('.tl-pairs > tbody > tr');      // не строка таблицы скана внутри ячейки
    if (!row || e.target.closest('a')) return;
    for (const other of pairsBody.querySelectorAll(':scope > tr.on')) if (other !== row) other.classList.remove('on');
    row.classList.toggle('on');
  });
  const acts = el('div', { class: 'tr-acts tl-acts', hidden: true }, copy, readBtn, pairsBtn, formats, shareBtn);
  const exportBtn = formats.querySelector('#tl-export');
  const protectedTag = protectedSourceTag(tr("Ссылки, добавление в проект и выгрузка истории недоступны"));
  protectedTag.hidden = true;
  const right = el('div', { class: 'tl-pane tl-right' }, el('div', { class: 'tl-state' }, status, protectedTag, scanLink, stop, cont), mcp.output, output,
    pairsView, acts, readBox);

  const error = el('p', { class: 'error tl-error', 'aria-live': 'polite' });
  const list = el('div', { id: 'tl-history', class: 'tl-history' });
  const empty = el('p', { class: 'muted tl-empty' }, tr("Здесь появятся ваши переводы"));
  const more = el('button', { type: 'button', class: 'btn btn-sm tr-more', id: 'tl-more' }, tr("Показать ещё"));
  more.addEventListener('click', () => docs.more());
  const nativeHint = ctx.hint?.('hint-bar');
  const body = el('div', { class: 'tl-view' }, nativeHint, right, error,
    el('section', { class: 'tl-past', 'aria-label': tr("История переводов") }, el('h2', {}, tr("История")), list));
  const root = el('div', { class: 'translate' }, head, body, left);
  view.append(root);
  // выборы «как у Агентов»: языки — по краям ⇄, модель — в ряду под полем после выбора инструмента MCP
  const sourcePick = picker(root, tr("Язык исходника"), source);
  const targetPick = picker(root, tr("Язык перевода"), target);
  langRow.prepend(sourcePick.wrap);
  langRow.append(targetPick.wrap);
  model.hidden = true;
  mcp.control.after(mcp.operations, model);
  // запись по ?id — позже, её исходник встанет вместо черновика; исходник открытой записи — не набранный текст
  const draft = sectionDraft('translate', input, () => !rec || input.value !== (rec.source || ''));
  const releaseFiles = guardFiles('translate', () => pending || preparing);

  /* модель и языки */
  function chosen() {
    if (!model.value) return {};
    const [id, ...rest] = model.value.split(':');
    return { connection_id: Number(id), model: rest.join(':') };
  }

  async function loadModels() {
    try {
      const { sections } = await api('GET', '/api/sections');
      const section = sections.find((s) => s.id === 'translate');
      links = section ? section.links : [];
      model.replaceChildren(...apiModelOptions(links, ({ connection: c, model_labels, local_models: local }, m) =>
        el('option', { value: `${c.id}:${m}` }, `${model_labels?.[m] || modelLabel(m)}${(local || []).includes(m) ? '' : tr(" · облако")}`)));
      if (section && section.default) model.value = `${section.default.connection_id}:${section.default.model}`;
      mcp.bindApiSelect(model);
      paintMcp();
    } catch (err) {
      error.textContent = words(err);
    }
  }

  function langName(code) {
    if (LANGUAGE_NAMES) return LANGUAGE_NAMES.of(code);
    const found = languages.find((l) => l.code === code);
    return found ? found.name : code;
  }

  async function loadLanguages() {
    let answer;
    try {
      answer = await api('GET', '/api/translate/languages');
    } catch (err) {
      error.textContent = words(err);
      return;
    }
    languages = answer.items;
    const options = () => languages.map((l) => el('option', { value: l.code }, capital(langName(l.code))));
    source.replaceChildren(el('option', { value: AUTO }, tr("Определить язык")), ...options());
    target.replaceChildren(...options());
    source.value = AUTO;
    target.value = answer.default_target;
    paintLangs();
  }

  function setLangs(from, to) {
    if ([...source.options].some((o) => o.value === from)) source.value = from;
    if ([...target.options].some((o) => o.value === to)) target.value = to;
    paintLangs();
  }

  function paintLangs() {
    sourcePick.sync();
    targetPick.sync();
  }

  /** «Определить язык · английский» — определённый язык показанной записи. */
  function paintAuto() {
    const auto = source.options[0];
    if (!auto) return;
    const found = rec && rec.source_lang === AUTO && rec.detected_lang;
    const label = found ? tr("Определить язык · {0}", langName(rec.detected_lang)) : tr("Определить язык");
    if (auto.textContent !== label) {                          // опрос раскрытый список не трогает
      auto.textContent = label;
      paintLangs();
    }
    swap.disabled = !languages.length || (source.value === AUTO && !(rec && rec.detected_lang));
  }

  /* окна */
  function paintCount() {
    const n = input.value.length;
    count.textContent = `${grouped(n)} / ${grouped(TEXT_MAX)}`;
    count.classList.toggle('error', n > TEXT_MAX);
  }

  /** Левое окно: поле, плашка выбранного файла или исходник открытой записи-файла. */
  function paintLeft() {
    const shown = !pending && rec && rec.kind !== 'text' ? rec : null;
    input.hidden = !!(pending || shown);
    sourceContent.hidden = !(pending || shown);
    preserveField.hidden = !pending || !/\.(docx|doc|rtf|odt|pdf)$/i.test(pending.file.name);
    textBox.box.querySelector('.field-clear').hidden = !!(pending || shown) || !input.value;
    textBox.box.querySelector('.mic').hidden = !!(pending || shown);
    count.hidden = !!(pending || shown);
    quickFile.hidden = !fileMode || !!ctx.hint || !!(pending || shown);
    sourceText.hidden = !shown || (shown.kind === 'photo' && photoMode === 'overlay');
    chip.hidden = !(pending || shown);
    const key = pending ? `pending:${pending.photo}:${pending.file.name}`
      : shown ? `record:${shown.id}:${shown.kind}:${shown.media_id}:${shown.name}` : '';
    if (key !== chipKey) {               // опрос той же записи плашку не пересобирает: нажатие и фокус — на месте
      chipKey = key;
      const x = el('button', { type: 'button', id: 'tl-chip-x', class: 'icon-btn', 'aria-label': tr("Убрать") }, icon('x'));
      x.addEventListener('click', clearLeft);
      if (pending) {
        chip.replaceChildren(icon(pending.photo ? 'camera' : 'doc'), el('span', { class: 'att-name' }, pending.file.name), x);
      } else if (shown) {
        const name = shown.media_id
          ? el('a', { class: 'att-name', href: `/api/media/${encodeURIComponent(shown.media_id)}`, target: '_blank',
            rel: 'noopener' }, shown.name)
          : el('span', { class: 'att-name' }, shown.name);
        chip.replaceChildren(icon(shown.kind === 'photo' ? 'camera' : 'doc'), name, x);
      }
    }
    if (shown) {
      const text = shown.source || (RUNNING.has(shown.state) ? tr("исходник ещё готовится…") : '');
      if (sourceText.textContent !== text) sourceText.textContent = text;
    }
    paintGo();
  }

  function paintGo() {
    goBtn.disabled = sending || preparing || mcp.busy || (!pending && !(rec && rec.kind !== 'text') && input.value.length > TEXT_MAX);
    fresh.disabled = sending || preparing || mcp.busy;
  }

  function paintMcp() {
    const active = !!mcp.tool;
    goBtn.hidden = fresh.hidden = !!ctx.hint && !active;
    if (active && !goBtn.parentNode) bar.append(goBtn);
    attach.hidden = !!ctx.hint && !active;
    mcp.syncModels();
    if (nativeHint) nativeHint.hidden = active;
    paintRight();
  }

  /** Вид записи-снимка над правым окном: новый — на новую запись, та же — новые переводы блоков на слой. */
  function paintPhoto() {
    const want = rec && rec.kind === 'photo' && rec.media_id ? rec : null;
    if (photo && (!want || photo.id !== want.id)) {
      photo.destroy();
      photo.node.remove();
      photo = null;
    }
    if (want && photo) {
      photo.update(want, want.parts);
    } else if (want) {
      photo = { id: want.id, ...photoView(want, want.parts, { mode: photoMode, onMode(mode) {
        photoMode = mode;
        paintLeft();
        paintRight();
      } }) };
      output.before(photo.node);
    }
    output.hidden = !!photo && photoMode === 'overlay';
  }

  /** Состояние над правым окном (kind — '', 'error', 'muted'); то же — без перерисовки: aria-live читает перемены. */
  function setStatus(kind, text, ring = false) {
    const next = `${kind}|${ring}|${text}`;
    if (next === statusKey) return;
    statusKey = next;
    status.className = `tl-status small${kind ? ` ${kind}` : ''}`;
    status.replaceChildren(...(ring ? [el('span', { class: 'ring', 'aria-hidden': 'true' })] : []), ...(text ? [text] : []));
  }

  /** Правое окно: перевод, состояние, кнопки. Перевод растёт — дописывается в конец (выделение на месте); у
   * кончившейся записи скана — Markdown распознавания разметкой (таблицы HunyuanOCR — таблицей), как в «Сканах». */
  function paintRight() {
    paintPhoto();
    const text = rec ? translation(rec) : loose;
    const running = !!rec && RUNNING.has(rec.state);
    const md = !!rec && !!rec.scan_id && !running && !!text;
    const key = md ? `${rec.id}\n${text}` : '';
    if (key !== mdKey) {
      mdKey = key;
      output.classList.toggle('md', md);
      if (md) output.replaceChildren(renderMarkdown(text, { html: true }));
      else output.replaceChildren(outText);
      copy.textContent = tr("Копировать");
    }
    const was = outText.data;
    if (!md && text !== was) {
      if (was && text.startsWith(was)) outText.appendData(text.slice(was.length));
      else outText.data = text;
      copy.textContent = tr("Копировать");
    }
    // язык перевода справа налево — окно целиком так, даже если перевод начат числом или латиницей
    const dir = rec && RTL.has(rec.result_lang || rec.target_lang) ? 'rtl' : 'auto';
    if (output.dir !== dir) output.dir = dir;
    // «Абзац к абзацу» — у кончившейся записи с переводом; у снимка — в виде «Текстом» (поверх снимка — свой вид)
    const canPairs = !!rec && !running && !!text && !(photo && photoMode === 'overlay') && rec.parts.some((p) => p.state === 'done');
    pairsBtn.hidden = !canPairs;
    pairsView.hidden = !(canPairs && pairsOn);
    if (canPairs && pairsOn) {
      paintPairs(md);
      output.hidden = true;
    }
    const formatMd = formats.querySelector('[data-format=md]');
    formats.querySelector('[data-format=layout]').hidden = !rec?.layout || rec.state !== 'done';
    formats.querySelector('[data-format=bilingual_srt]').hidden = !rec?.layout || rec.state !== 'done' || !/\.srt$/i.test(rec.name);
    formatMd.hidden = !(rec && (rec.scan_id || /\.md$/i.test(rec.name || '')));
    if (!rec) setStatus('', '');
    else if (running) setStatus('', withCard(serverMessage(rec.detail) || '', rec.card), true);
    else if (rec.state === 'error') setStatus('error', serverMessage(rec.detail) || tr("ошибка"));
    else if (rec.state === 'cancelled' || !text) setStatus('muted', serverMessage(rec.detail) || '');
    else if (rec.notice) setStatus('warn', serverMessage(rec.notice));      // «не распознано страниц: 2 из 12»
    else if (rec.result_lang && rec.result_lang !== rec.target_lang) {      // redirect: выбор справа не трогаем
      setStatus('muted', tr("Исходник уже на языке перевода — переведено на {0}", langName(rec.result_lang)));
    } else if (rec.layout && rec.parts.some(p => p.box?.cue)) {
      const cues = new Map();
      for (const p of rec.parts) {
        if (!p.box?.cue) continue;
        const c = cues.get(p.box.cue) || { limit: 0, text: '', source: '' };
        c.limit += p.box.budget;
        c.text += p.text || '';
        c.source += p.source;
        cues.set(p.box.cue, c);
      }
      const all = [...cues.values()];
      const fast = all.filter(c => c.text.length > c.limit).length;
      const same = all.filter(c => c.text.trim() === c.source.trim()).length;
      setStatus(fast || same ? 'warn' : 'muted', tr("Реплик {0}, слишком быстрых {1}, без изменений {2}", all.length, fast, same));
    } else setStatus('', '');
    const toScan = !!rec?.scan_id && (rec.scan_owned === false || (rec.state === 'done' && !!rec.notice));
    scanLink.hidden = !toScan;
    if (toScan) scanLink.href = `#/ocr?id=${encodeURIComponent(rec.scan_id)}`;
    stop.hidden = !running || rec.state === 'cancelling';
    cont.hidden = !(rec && rec.can_continue) || (!!ctx.hint && !rec.mcp);
    acts.hidden = running || !text;
    exportBtn.hidden = !rec;
    shareBtn.hidden = !rec || !!rec.mcp_share_blocked;
    protectedTag.hidden = !rec?.mcp_share_blocked;
  }

  /** Пары «исходник — перевод» готовых кусков подряд (как двуязычный .docx); перевод скана — разметкой. */
  function paintPairs(md) {
    const done = [];
    for (const p of rec.parts) {
      if (p.state !== 'done') break;
      done.push(p);
    }
    const key = `${rec.id}\n${md}\n${done.length}`;
    if (key === pairsKey) return;
    pairsKey = key;
    const dir = RTL.has(rec.result_lang || rec.target_lang) ? 'rtl' : 'auto';
    const cell = (value, side) => el('td', { dir: side, class: md ? 'md' : null },
      md ? renderMarkdown(value, { html: true }) : value);
    pairsBody.replaceChildren(...done.map((p) => el('tr', {}, cell(p.source || '', 'auto'), cell(p.text || '', dir))));
  }

  function schedulePoll() {
    clearTimeout(timer);
    if (alive && rec && RUNNING.has(rec.state)) timer = setTimeout(poll, POLL_MS);
  }

  /** Запись в окнах: новая — её языки и исходник слева; та же (опрос, перечитанная) — только перемены. */
  function open(record) {
    const same = !!rec && rec.id === record.id;
    const before = rec;
    rec = record;
    docs.current = record;
    loose = '';
    if (!same) {
      selection.save(record.id);
      choosing += 1;
      preparing = false;
      // набранный и не отправленный текст запись не сотрёт: он — в черновик, «Новый перевод» и × его вернут
      if (input.value.trim() && input.value !== sentText && !(before && input.value === (before.source || ''))) draft.stash();
      clearRead(readBox);
      pending = null;
      setLangs(record.source_lang, record.target_lang);   // выбор человека; куда переведено на деле — в состоянии
      if (record.kind === 'text') {
        input.value = record.source || '';
        paintCount();
      }
      error.textContent = '';
      pollWords = '';
      copy.textContent = tr("Копировать");
    } else {
      if (pollWords && error.textContent === pollWords) error.textContent = '';   // свежая копия — связь есть
      pollWords = '';
    }
    paintLeft();
    paintAuto();
    paintRight();
    paintHistory();
    schedulePoll();
    if (same && RUNNING.has(before.state) && !RUNNING.has(record.state)) docs.load();
  }

  async function poll() {
    if (!rec) return;
    const id = rec.id;
    const k = doneHead(rec.parts);
    let got;
    try {
      got = await api('GET', `/api/translate/${encodeURIComponent(id)}?from=${k}`);
    } catch (err) {
      if (alive && rec && rec.id === id) {
        pollWords = words(err);
        error.textContent = pollWords;
        if (err.code !== 'gone') schedulePoll();
      }
      return;
    }
    if (!alive || !rec || rec.id !== id) return;
    const kept = rec.parts.filter((p) => p.n <= k);
    const had = new Map(rec.parts.map((p) => [p.n, p.source]));   // исходник ждущих куски опроса не несут
    const fresh = got.parts.map((p) => (p.source === undefined ? { ...p, source: had.get(p.n) } : p));
    open({ ...got, source: got.source !== undefined ? got.source : rec.source, parts: [...kept, ...fresh] });
  }

  function clearLeft() {
    choosing += 1;
    preparing = false;
    if (pending) {
      pending = null;
    } else {
      const shown = !!rec;
      rec = null;
      docs.deselect();                   // перечитывание в пути запись не вернёт
      selection.save(null);
      loose = '';
      const kept = draft.take();         // набранное до открытия записи
      input.value = shown ? kept : '';
      paintCount();
      paintRight();
      paintAuto();
      paintHistory();
      clearTimeout(timer);
    }
    paintLeft();
    input.focus();
  }

  function download(format) {
    if (!rec) return;
    el('a', { href: `/api/translate/${encodeURIComponent(rec.id)}/export?format=${format}&lang=${language()}`, download: '' }).click();
  }

  /* перевод */
  async function started(answer) {
    kick();
    picked = true;
    pending = null;
    await docs.load();
    await docs.select(answer.id);
  }

  function upload(file, langs, pick, transport) {
    sending = true;
    paintGo();
    const form = new FormData();
    form.append('file', file, file.name);
    const xhr = new XMLHttpRequest();
    xhr.open('POST', '/api/translate/files');
    try {
      xhr.setRequestHeader('x-studio-csrf', me.csrf);
      xhr.setRequestHeader('x-studio-source-lang', langs.source_lang);
      xhr.setRequestHeader('x-studio-target-lang', langs.target_lang);
      if (preserve.checked && /\.(docx|doc|rtf|odt|pdf)$/i.test(file.name)) xhr.setRequestHeader('x-studio-layout', '1');
      if (pick.connection_id) xhr.setRequestHeader('x-studio-connection', String(pick.connection_id));
      if (pick.model) xhr.setRequestHeader('x-studio-model-encoded', encodeURIComponent(pick.model));
      for (const [name, value] of Object.entries(mcpHeaders(transport) || {})) xhr.setRequestHeader(name, value);
    } catch {
      sending = false;
      paintGo();
      error.textContent = tr("Имя модели нельзя передать заголовком — выберите другую");
      return;
    }
    holdRefresh(xhr);
    xhr.upload.addEventListener('progress', (event) => {
      if (event.lengthComputable) setStatus('', tr("Загружаю · {0}%", Math.round(event.loaded * 100 / event.total)));
    });
    xhr.addEventListener('loadend', async () => {
      let answer = null;
      try {
        answer = JSON.parse(xhr.responseText);
      } catch {
        // не JSON — ниже словами по коду
      }
      if (xhr.status === 202 && answer) {
        try {
          await started(answer);           // «Перевести» закрыта, пока новая запись не открыта
        } finally {
          sending = false;
          paintGo();
        }
        return;
      }
      sending = false;
      paintRight();
      paintGo();
      if (xhr.status === 401) {
        toLogin();
        return;
      }
      const detail = answer && answer.detail;
      if (xhr.status === 423 && detail && detail.code === 'screen_locked' && hooks.locked) {
        await hooks.locked();          // студия заперта (lock.js): тот же файл — после отпирания
        upload(file, langs, pick, transport);
        return;
      }
      error.textContent = words((detail && detail.message) || (xhr.status ? tr("Ошибка сервера ({0})", xhr.status) : tr("Нет связи с сервером")));
    });
    xhr.send(form);
  }

  async function send(method, path, payload, transport) {
    sending = true;
    paintGo();
    try {
      const answer = await api(method, path, payload, { headers: mcpHeaders(transport) });
      if (payload.text && input.value === payload.text) {
        sentText = payload.text;
        if (!rec) draft.take();
      }
      await started(answer);
    } catch (err) {
      error.textContent = words(err);
    } finally {
      sending = false;
      paintGo();
    }
  }

  function go() {
    if (sending || preparing || mcp.busy || goBtn.hidden) return;
    error.textContent = '';
    const langs = { source_lang: source.value, target_lang: target.value };
    const pick = chosen();
    let transport;
    try { transport = mcp.selection(); }
    catch (err) { error.textContent = words(err); return; }
    if (pending) {
      upload(pending.file, langs, pick, transport);
    } else if (rec && rec.kind !== 'text') {
      send('POST', `/api/translate/${encodeURIComponent(rec.id)}/repeat`, { ...langs, ...pick }, transport);
    } else if (!input.value.trim()) {
      error.textContent = tr("Введите текст");
      input.focus();
    } else {
      send('POST', '/api/translate', { text: input.value, ...langs, ...pick }, transport);
    }
  }

  async function choose(file, photo) {
    if (!file) return;
    const mine = ++choosing;
    preparing = photo;
    paintGo();
    try {
      if (photo) file = await resizePhoto(file, DOCUMENT_PHOTO_SIDE, true);
    } catch (err) {
      if (alive && mine === choosing) {
        preparing = false;
        paintGo();
        error.textContent = words(err);
      }
      return;
    }
    if (!alive || mine !== choosing) return;
    preparing = false;
    paintGo();
    if (file.size > UPLOAD_MAX) {
      error.textContent = tr("Файл больше 20 МиБ");
      return;
    }
    error.textContent = '';
    pending = { file, photo };
    paintLeft();
  }

  /* история */
  function confirmDelete(item) {
    const fail = el('p', { class: 'error' });
    const yes = el('button', { type: 'button', class: 'btn btn-danger solid', id: 'tl-delete-confirm' }, tr("Удалить"));
    const dialog = openDialog(body, { id: 'tl-delete-dialog', title: tr("Удалить перевод?"), actions: [yes],
      body: [el('p', {}, tr("Перевод уйдёт в корзину на 14 дней — оттуда его можно вернуть.")),
        item.scan_id ? el('p', {}, item.scan_owned === false
          ? tr("Распознанный документ останется в «Сканах».") : item.scan_shared
          ? tr("Распознанный документ останется в «Сканах»: его использует повтор этого перевода.")
          : tr("Распознанный документ уйдёт из «Сканов» в корзину вместе с переводом и вернётся вместе с ним.")) : null, fail] });
    yes.addEventListener('click', async () => {
      yes.disabled = true;
      try {
        await api('DELETE', `/api/translate/${encodeURIComponent(item.id)}`);
        dialog.close();
        const shown = rec && rec.id === item.id;
        docs.forget(item.id);
        if (shown) {
          // исходник удалённой текстовой записи — не свой текст: в поле возвращается свой черновик (или пусто)
          if (rec.kind === 'text' && input.value === (rec.source || '')) {
            input.value = draft.take();
            paintCount();
          }
          rec = null;
          selection.save(null);
          clearTimeout(timer);
          paintLeft();
          paintRight();
          paintAuto();
        }
        await docs.load();
      } catch (err) {
        fail.textContent = words(err);
        yes.disabled = false;
      }
    });
  }

  /** Строка под парой языков: время, вид, состояние словами (у идущей — «жду карту · м:сс», каждую секунду новое). */
  function metaText(item) {
    const running = RUNNING.has(item.state);
    const state = running ? withCard(serverMessage(item.detail), item.card) : item.state === 'error' ? tr("ошибка") : item.state === 'cancelled' ? tr("остановлено")
      : item.notice ? serverMessage(item.notice) : '';
    return [timeOf(item.created), kindLabel(item), state].filter(Boolean).join(' · ');
  }

  function row(item) {
    const running = RUNNING.has(item.state);
    const from = item.kind === 'file' ? item.name : item.source_head || item.name;
    const tone = item.state === 'error' ? ' error' : item.state === 'done' && item.notice ? ' warn' : '';
    const meta = el('span', { class: `tl-meta${tone}` }, metaText(item));
    const opener = el('button', { type: 'button', class: 'tl-open' },
      el('span', { class: 'tl-row-top' }, icon(item.kind === 'text' ? 'text' : item.kind === 'photo' ? 'camera' : 'doc'),
        el('b', { class: 'tl-pair' }, pair(item)), meta),
      el('span', { class: 'tl-from', dir: 'auto' }, from || ''),
      item.text_head ? el('span', { class: 'tl-to muted', dir: 'auto' }, item.text_head) : null);
    opener.addEventListener('click', () => {
      picked = true;
      langsReady.then(() => docs.select(item.id));
    });
    const node = el('div', { class: 'tl-row', 'data-id': item.id, 'data-state': item.state }, opener);   // aria-current — paintHistory
    if (!running) {
      const del = el('button', { type: 'button', class: 'icon-btn tl-delete', 'aria-label': tr("Удалить перевод"),
        title: tr("Удалить") }, icon('x'));
      del.addEventListener('click', () => confirmDelete(item));
      node.append(del);
    }
    return { node, meta };
  }

  /** История: строки с прежними данными и подписи дней — те же узлы, в списке меняется только то, что
   * сменилось (опрос раз в секунду не сбивает нажатие и фокус); слова состояния идущей — на месте, без новой
   * строки; у показанной записи — aria-current. */
  function paintHistory() {
    const { items } = docs;
    const nodes = [];
    const kept = new Map();
    let last = '';
    for (const item of items) {
      const label = dayTitle(item.created);
      if (label !== last) {
        if (!dayNodes.has(label)) dayNodes.set(label, el('p', { class: 'tr-group tl-day' }, label));
        nodes.push(dayNodes.get(label));
        last = label;
      }
      const sig = JSON.stringify({ ...item, detail: undefined, card: undefined });   // состояние и очередь обновляем на месте
      const old = rows.get(item.id);
      const r = old && old.sig === sig ? old : { sig, ...row(item) };
      const meta = metaText(item);
      if (r.meta.textContent !== meta) r.meta.textContent = meta;
      kept.set(item.id, r);
      nodes.push(r.node);
    }
    rows = kept;
    for (const [id, { node }] of rows) {
      if (rec && rec.id === id) node.setAttribute('aria-current', 'true');
      else node.removeAttribute('aria-current');
    }
    if (!items.length && listed) nodes.push(empty);
    if (items.length && !docs.done) {
      const label = docs.paging ? tr("Загружаю…") : tr("Показать ещё");
      more.disabled = docs.paging;
      if (more.textContent !== label) more.textContent = label;
      nodes.push(more);
    }
    const keep = new Set(nodes);
    for (const child of [...list.children]) if (!keep.has(child)) child.remove();
    let at = list.firstChild;
    for (const node of nodes) {
      if (node === at) at = at.nextSibling;
      else list.insertBefore(node, at);
    }
  }

  /* события */
  fresh.addEventListener('click', () => {
    if (sending || mcp.busy) return;
    mcp.clear();
    picked = true;
    touched = true;
    pending = null;
    error.textContent = '';
    clearLeft();
    input.dispatchEvent(new Event('input', { bubbles: true }));
  });
  input.addEventListener('input', () => {
    sentText = null;
    paintCount();
    paintGo();
  });
  input.addEventListener('keydown', (event) => {
    if (event.key === 'Enter' && (event.ctrlKey || event.metaKey)) {
      event.preventDefault();
      if (!goBtn.hidden && !goBtn.disabled) go();
    }
  });
  goBtn.addEventListener('click', go);
  for (const [picker, photo] of [[fileInput, false], [photoInput, true]]) picker.addEventListener('change', () => {
    const file = picker.files[0];
    picker.value = '';
    choose(file, photo);
  });
  dropFiles(root, ([file]) => choose(file, PHOTO_ACCEPT.split(',').includes(file.type) || /\.(png|jpe?g|webp)$/i.test(file.name)),
    () => !attach.hidden && !attach.disabled);
  for (const select of [source, target]) {
    select.addEventListener('change', () => {
      touched = true;
      paintAuto();
    });
  }
  swap.addEventListener('click', () => {
    const from = source.value === AUTO ? rec && rec.detected_lang : source.value;
    if (!from) return;
    // перевод ушёл не на выбранный язык, а выбор не меняли — меняются местами исходник и язык перевода на деле
    const to = rec && rec.result_lang && target.value === rec.target_lang ? rec.result_lang : target.value;
    touched = true;
    setLangs(to, from);
    if (rec && rec.kind === 'text' && rec.state === 'done') {   // окна — текстом: перевод влево, исходник вправо
      const done = translation(rec);
      loose = input.value;
      rec = null;
      docs.deselect();                   // перечитывание в пути запись не вернёт
      selection.save(null);
      clearTimeout(timer);
      input.value = done;
      paintCount();
      paintRight();
      paintHistory();
    } else if (!rec && loose) {          // окна уже поменяны текстом — обратно вместе с языками
      [input.value, loose] = [loose, input.value];
      paintCount();
      paintRight();
    }
    paintAuto();
    paintGo();
  });
  stop.addEventListener('click', async () => {
    if (!rec) return;
    stop.disabled = true;
    try {
      await api('POST', `/api/translate/${encodeURIComponent(rec.id)}/cancel`);
    } catch (err) {
      error.textContent = words(err);
    }
    stop.disabled = false;
    poll();
  });
  cont.addEventListener('click', async () => {
    if (!rec) return;
    const id = rec.id;
    cont.disabled = true;
    try {
      await api('POST', `/api/translate/${encodeURIComponent(id)}/continue`);
      kick();
      await docs.select(id);
      docs.load();
    } catch (err) {
      setStatus('error', words(err));
    }
    cont.disabled = false;
  });
  copy.addEventListener('click', async () => {
    try {
      await navigator.clipboard.writeText(rec ? translation(rec) : loose);   // перевод скана — Markdown, как .md
      copy.textContent = tr("Скопировано");
    } catch {
      error.textContent = tr("Буфер обмена недоступен — выделите текст вручную");
    }
  });
  readBtn.addEventListener('click', () => readAloud(rec ? translation(rec) : loose,
    { kind: 'translate', id: rec?.id || 'mcp' }, readBox));

  paintCount();
  paintLeft();
  paintRight();
  paintHistory();

  const langsReady = loadLanguages();   // запись открывается после языков: она ставит свои

  /** ?id адреса («В работе», уведомление, «Поиск») — при сборке и при переходе внутри раздела (update). */
  function follow(wanted, linked = true) {
    if (wanted && linked) {
      history.replaceState(history.state, '', '#/translate');
      picked = false;
    }
    return Promise.all([docs.load(), langsReady]).then(() => { if (wanted && !picked) docs.select(wanted, true); });
  }

  const linked = ctx.query && ctx.query.get('id');
  const wanted = linked || (fileMode ? null : selection.recall());
  if (fileMode && !linked && !ctx.hint && ctx.file) choose(ctx.file, false);
  Promise.all([loadModels(), follow(wanted, !!linked)]).then(() => {
    if (!alive) return;
    const last = docs.items[0];
    if (!touched && !rec && !wanted && quick === 'subtitles') setLangs(AUTO, 'ru');
    else if (!touched && !rec && !wanted && last) setLangs(last.source_lang, last.target_lang);   // пара прошлого раза
    paintAuto();
  });

  return {
    follow,
    destroy() {
      releaseFiles();
      // черновик — только текст без записи: исходник открытой (отправленной) записи им не становится, а набранное
      // до её открытия — становится
      if (rec && input.value === (rec.source || '')) input.value = draft.take();
      draft.save();
      alive = false;
      mcp.destroy();
      clearRead(readBox);
      clearTimeout(timer);
      docs.stop();
      if (photo) photo.destroy();
    },
  };
}

export function mount(view, ctx) {
  screen = build(view, ctx);
}

/** Переход внутри открытого раздела (#/translate?id=…): только ?id. */
export function update(ctx) {
  const wanted = ctx.query && ctx.query.get('id');
  if (screen && wanted) screen.follow(wanted);
}

export function unmount() {
  if (screen) screen.destroy();
  screen = null;
}
