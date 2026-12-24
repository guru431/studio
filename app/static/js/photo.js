import { message as serverMessage, tr } from './i18n.js';
import { studioTools } from './studio-tools.js';
/* Раздел «Фото» (#/photo): лента картинок по дням в одном из видов (превью, плитка, таблица —
 * views.js), поле промпта снизу (field.js: «очистить», «EN» — перевод промпта, микрофон) и строка чипов под
 * ним (исходное фото и сила, модель, размер, серия, пресеты) с «Создать» справа; seed студия выбирает сама
 * (поля нет, спека 2026-10-27-studio-ui-tidy, 4.5). «Скачать» на карточке (save.js), просмотр с действиями,
 * правка кистью (editor.js) и «Описать».
 *
 * Задание: POST /api/images (JSON; с файлом исходника — форма), запись ленты — GET /api/images/<id>
 * (у неё цепочка промптов; в ленте — только число шагов, цепочку просмотр догружает). Идущее задание
 * (working, cancelling) ленту опрашивает раз в POLL_MS — и найденное в ленте после перезагрузки
 * страницы тоже. Одно задание за раз у пользователя: пока идёт своё, «Создать», «EN» и действия
 * просмотра, начинающие задание («Изменить», «Повторить», «Описать»), закрыты.
 * «Повторить» правки кистью идёт с её маской (mask_media_id).
 * Описание — POST /api/images/descriptions и опрос GET …/descriptions/<id>: потерянный ответ опрос
 * повторяет, а текст, вставленный в поле, подтверждается DELETE …/descriptions/<id> — сервер его
 * стирает; окно закрыли раньше — описание отменяется. «В поле промпта» / «Создать по описанию» — текст
 * в поле (и генерация); свой непустой промпт — после вопроса. Перевод — так же через …/translations: ответ
 * заменяет промпт в поле, генерация не начинается; «EN» во время перевода его отменяет, «Вернуть оригинал» —
 * прежний промпт, пока поле не правили. Описание или перевод, начатые до перезагрузки, раздел при открытии (и при
 * «Открыть» в «В работе» — update без ?id) узнаёт из GET /api/images/text и показывает снова: окно «Описать» или
 * «EN» с временем (reopenText). Начатые в другой вкладке, пока раздел открыт: 409 busy с detail.kind — строка
 * #photo-orphan с «Отменить».
 * Текст сервера — только textContent.
 * Чип «модель» — отмеченные модели раздела «Фото» (GET /api/sections), по умолчанию — умолчание
 * раздела; задание несёт пару connection_id + model. Сила и кисть зависят от возможностей модели.
 * Раздел без модели (ctx.hint): лента, просмотр, «Скачать» и «Удалить» — как всегда, вместо поля
 * промпта — подсказка, в просмотре нет «Изменить» и «Повторить».
 * #/photo?id=<id> («Открыть» в «В работе», jobs.js): готовая — просмотр, иначе — её карточка; в уже
 * открытом разделе — update, без пересборки (промпт, исходник, серия, выделение целы); запуск
 * задания зовёт jobs.kick().
 *
 * Спека 2026-10-21-studio-photo-presets-compare-series: чип «★» — пресеты (presets.js); чип «×1» —
 * серия (series.js; ответ несёт ids — лента берёт все строки сразу, строка `queued` — «в очереди
 * серии» без таймера, с «Отменить»); сравнение двух картинок (compare.js) — «Сравнить с исходником»
 * в просмотре и «Сравнить» в режиме выделения при двух отмеченных; «Варианты» в просмотре —
 * GET /api/images/<id>/variants. Параметры по модели — chain.js: силы нет у FLUX, seed — у внешнего
 * сервиса («Повторить с тем же seed» — просто «Повторить»).
 * «Ещё варианты» (просмотр и неудачная карточка) — 1–4 картинки телом «Повторить» без seed с серией по seed;
 * «В поле» просмотра — промпт, модель, формат, сила и исходник записи (source_media_id) в поле и чипы. Чип модели
 * в меню ленты — отбор GET /api/images?model= (views.modelFilter); «Неудачные» режима выделения — select.js. */
import { api } from './api.js';
import { dropFiles } from './chat-drop.js';
import { icon, iconButton } from './icons.js';
import { menuItem, popupMenu, popupPanel } from './menu.js';
import { chainList, paramParts, seedOf } from './chain.js';
import { openCompare } from './compare.js';
import { openEditor } from './editor.js';
import { createFeed, pageQuery } from './feed.js';
import { composerAction, enterSends, fieldBox, fitText, imagePaste } from './field.js';
import { memoryDrafts, sectionDraft } from './drafts.js';
import { kick } from './jobs.js';
import { shareDialog } from './chat-share.js';
import { schemaLimits, sectionMcp } from './mcp-sections.js';
import { presetChip } from './presets.js';
import { resizePhoto } from './resize-photo.js';
import { saveMedia } from './save.js';
import { createSelection } from './select.js';
import { SERIES_MAX, seriesControl } from './series.js';
import { apiModelOptions, modelLabel } from './models.js';
import { button, el, field, openDialog, withCard, words } from './ui.js';
import { groupHeader } from './section-tabs.js';
import { modelFilter, openFeedRow, tableHead, timeOf, viewSwitch } from './views.js';
import { viewerNavigation } from './viewer-navigation.js';

const POLL_MS = 1500;
const STATUS_FAILS = 40;        // отказов опроса подряд (~минута) — дальше статус уже не ждём
const THUMB_SIDE = 384;          // длинная сторона миниатюры (media.THUMB_SIDE)
const PAGE = 30;
const PROMPT_MAX = 24000;
const EXTRA_MAX = 8000;
const PHOTO_MAX = 20 * 1024 * 1024;  // фото с устройства — как у ролика (image_upload.VIDEO_UPLOAD)
const PHOTO_SIDE = 2048;
const UPSCALERS = new Set(['seedvr2-3b-int8', 'realesrgan-x4plus']);
const ACCEPT = 'image/png,image/jpeg,image/webp,image/bmp';
const SIZES = [['portrait', tr("Портрет 832×1216"), '832x1216'], ['square', tr("Квадрат 1024×1024"), '1024x1024'],
  ['landscape', tr("Альбом 1216×832"), '1216x832']];
const RUNNING = new Set(['working', 'cancelling', 'queued']);
const CANCELLABLE = new Set(['working', 'queued']);

let screen = null;
const sources = memoryDrafts('photo', tr("Неотправленные вложения"), () => screen?.clearSource());

function clock(sec) {
  const s = Math.max(0, Math.floor(sec));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
}

function cap(text) {
  return text ? text.charAt(0).toUpperCase() + text.slice(1) : '';
}

function media(id, query = '') {
  return `/api/media/${encodeURIComponent(id)}${query}`;
}

function build(view, ctx) {
  let choice = null;             // { connection_id, model, kind } — модель из чипа; null — умолчание раздела
  let choices = [];              // варианты чипа: [ключ, подпись, выбор]
  let size = 'portrait';
  let sizes = SIZES;             // варианты чипа размера: свои или `size.enum` инструмента MCP
  let source = null;             // { file, url } или { mediaId, url } — исходное фото
  let choosing = 0;
  let preparingSource = false;
  let preparingDescription = false;
  let mcp;
  let submitting = false;
  let describing = false;
  let translating = null;        // { id, started, timer } — идущий перевод промпта
  let undo = null;               // { original, translated } — промпт до «EN», пока поле не правили
  let orphan = null;             // { id, timer } — описание или перевод, начатые до перезагрузки или в другой вкладке
  let shutDescribe = null;      // уборка открытого окна «Описать»: отмена задания, часы, опрос, превью
  const running = new Map();     // id → { item, at, timer } — идущие задания ленты
  const gated = new Set();       // кнопки открытого просмотра, начинающие задание
  let alive = true;
  let canDescribe = false;
  let canTranslate = false;
  const upscaleModes = new Set();

  /* разметка */
  const status = el('p', { id: 'photo-status', class: 'status photo-status', 'aria-live': 'polite' });
  const describeFile = el('input', { type: 'file', id: 'describe-file', class: 'sr', accept: ACCEPT });
  const upscaleFile = el('input', { type: 'file', id: 'upscale-file', class: 'sr', accept: ACCEPT });
  const upscalePick = menuItem(tr("Улучшить фото с устройства…"), { attrs: { id: 'photo-upscale-pick', hidden: true },
    onSelect: () => { menuPopup.close(true); upscaleFile.click(); } });
  const describePick = menuItem(tr("Описать фото с устройства…"), { attrs: { id: 'photo-describe-pick', hidden: true },
    onSelect: () => { menuPopup.close(true); describeFile.click(); } });
  // выбор файла — кнопкой меню: поле файла вне меню, закрытое меню его не прячет
  const refine = menuItem(tr("Дополнить промпт для модели"), { onSelect: () => {
    menuPopup.close(true);
    const option = el('select', { class: 'input' },
      ...[['auto', tr("Авто")], ['z', 'Z-Image Turbo'], ['snofs', 'Krea 2 · SNOFS'],
        ['flux', 'FLUX Chroma'], ['fineview', 'FineView Qwen']].map(([value, label]) => el('option', { value }, label)));
    const preview = el('p', { class: 'small' });
    const apply = button(tr("Дополнить"), { class: 'btn btn-accent' }, () => {
      prompt.value = [prompt.value.trim(), preview.textContent].join(' ');
      prompt.dispatchEvent(new Event('input', { bubbles: true }));
      dialog.close();
    });
    option.onchange = () => {
      const model = option.value === 'auto' ? choice?.model?.toLowerCase() || '' : option.value;
      const key = /snofs|krea/.test(model) ? 'image_prompt_snofs' : /fineview|qwen/.test(model) ? 'image_prompt_fineview'
        : /flux|chroma/.test(model) ? 'image_prompt_chroma' : 'image_prompt';
      const suffix = ctx.me.tool_prompts?.[key] ?? (/snofs|krea/.test(model) ? (option.value === 'auto' ? '' : 'Natural color separation and subtle material textures.')
        : /fineview|qwen/.test(model) ? 'Preserve spatial relationships, precise edges and all quoted lettering.'
          : /flux|chroma/.test(model) ? 'Consistent perspective, coherent color palette and directional light.'
            : 'Clear focal subject, balanced negative space and fine surface detail.');
      preview.textContent = suffix;
      apply.disabled = !suffix || !prompt.value.trim() || prompt.value.length + suffix.length + 1 > 24000 || prompt.value.endsWith(suffix);
    };
    option.onchange();
    const dialog = openDialog(root, { id: 'photo-refine', title: tr("Дополнить промпт для модели"), actions: [apply],
      body: [option, preview, el('p', { class: 'muted small' }, tr("В режиме «Авто» Krea сохраняет исходный текст. Проверьте дополнение перед отправкой."))],
      cancelText: tr("Закрыть") });
  } });
  const menuItems = [describePick, upscalePick, refine,
    menuItem(tr("Заменить лицо"), { attrs: { id: 'photo-face' },
      onSelect: () => { menuPopup.close(true); studioTools(root, { start: 'face' }); } }),
    menuItem(tr("Фильтр по модели"), { attrs: { id: 'photo-filter-model' },
      onSelect: () => { menuPopup.close(true); feedModel.open(root); } })];
  if (ctx.me.is_admin) menuItems.push(menuItem(tr("Освободить карту"), { attrs: { id: 'photo-release' }, onSelect: release }));
  const menu = el('div', { id: 'photo-menu', class: 'photo-menu', role: 'menu', 'aria-label': tr("Ещё") }, ...menuItems);
  const toggle = iconButton('more', tr("Ещё"), { id: 'photo-menu-toggle' });
  const menuPopup = popupMenu(toggle, menu, { align: 'end' });
  const feedBox = el('div', { id: 'photo-feed', class: 'photo-feed' });
  const selection = createSelection({ section: 'photo', nouns: [tr("картинку"), tr("картинки"), tr("картинок")],
    selectable: (item) => !RUNNING.has(item.state), failed: (item) => item.state === 'error' || item.state === 'cancelled',
    mediaOf: (item) => (item.state === 'done' && item.media_id) || null,
    remove: (item) => remove(item),
    // ровно две отмеченные с файлом — сравнение; режим выделения остаётся
    extraActions: [{ id: 'photo-select-compare', label: tr("Сравнить"),
      shown: (items) => items.length === 2 && items.every((i) => i.state === 'done' && i.media_id),
      run: ([a, b]) => openCompare(root, { media_id: a.media_id, label: paramParts(a).filter(Boolean).join(' · ') },
        { media_id: b.media_id, label: paramParts(b).filter(Boolean).join(' · ') }) }] });
  const layout = viewSwitch('photo', 'table', (name) => {
    feedBox.dataset.view = name;
    feed.redraw();
  });
  feedBox.dataset.view = layout.value;
  const feedModel = modelFilter('photo', modelLabel, () => feed.reload());
  const head = groupHeader(tr("Фото"), 'media-head', selection.tools,
    el('div', { class: 'head-tools' }, selection.button, layout.node,
      el('div', { class: 'media-menu-wrap' }, toggle, menu, describeFile, upscaleFile)));

  const sourceImg = el('img', { alt: tr("Исходное фото") });
  const strength = el('input', { type: 'range', id: 'photo-strength', min: '0.05', max: '1', step: '0.05', value: '0.25' });
  const strengthValue = el('output', { for: 'photo-strength' }, '0.25');
  const strengthLabel = el('label', { id: 'photo-strength-label', class: 'strength' }, tr("Сила изменения"), strength, strengthValue);
  const sourceClear = iconButton('x', tr("Убрать фото"), { id: 'photo-source-clear' });
  const sourceNote = el('span', { class: 'muted small', id: 'photo-source-note', role: 'status', hidden: true });
  const sourceChange = button('', { class: 'btn btn-sm', id: 'photo-source-change', hidden: true });
  const sourceBox = el('div', { id: 'photo-source', class: 'photo-source', hidden: true },
    sourceImg, strengthLabel, sourceNote, sourceChange, sourceClear);
  const prompt = el('textarea', { id: 'photo-prompt', rows: '1', maxlength: String(PROMPT_MAX), 'aria-label': tr("Промпт"),
    placeholder: tr("Опишите картинку: кто, где, свет, ракурс, стиль") });
  const file = el('input', { type: 'file', id: 'photo-file', class: 'sr', accept: ACCEPT });
  let quickAction = ctx.query.get('action');
  const { button: quickPick, setLabel: labelQuickPick } = composerAction('photo-quick-pick', tr("Выбрать исходное фото"), 'photo',
    { type: 'button', class: 'ctl-primary', hidden: true });
  quickPick.addEventListener('click', () => {
    if (quickAction === 'upscale' && source?.file) { chooseUpscale({ file: source.original }); return; }
    (quickAction === 'upscale' ? upscaleFile : file).click();
  });
  const chipPhoto = el('label', { class: 'icon-btn attach', id: 'chip-photo', title: tr("Исходное фото") }, icon('clip'),
    el('span', { class: 'sr' }, tr("Исходное фото")), file);
  // в чипе — только имя формата («Портрет»), размеры — в меню
  const chipSize = sizeMenu();
  const seriesName = el('span', { class: 'chip-name' }, '×1');
  const chipSeries = el('button', { type: 'button', class: 'chip ctl-chip', id: 'chip-series',
    title: tr("Серия: несколько вариантов подряд") }, seriesName);
  const series = seriesControl({ prefix: 'photo-series', canStrength: () => !mcp?.tool && !!choice?.strength && !!source,
    canSeed: () => !mcp?.tool && !!choice?.seed, from: () => strength.value, max: seriesMax, onChange: () => {
      seriesName.textContent = series ? series.label() : '×1';
      chipSeries.classList.toggle('on', !!(series && series.value()));
    } });
  // серия — форма (число, что меняется, ползунок): не меню, а панель-диалог у чипа (menu.js popupPanel)
  const seriesMenu = el('div', { class: 'series-menu', id: 'chip-series-menu' }, series.panel);
  popupPanel(chipSeries, seriesMenu, { label: tr("Серия картинок"), side: 'above' });
  const presets = presetChip({ host: () => root, snapshot, apply: applyPreset, say });
  const chipTranslate = el('button', { type: 'button', class: 'chip', id: 'photo-translate', hidden: true }, 'EN');
  const chipUndo = el('button', { type: 'button', class: 'chip ctl-chip', id: 'photo-translate-undo', hidden: true,
    title: tr("Вернуть промпт, каким он был до перевода"), 'aria-label': tr("Вернуть оригинал") },
    icon('refresh', 'ico compact-icon'), el('span', { class: 'compact-label' }, tr("Вернуть оригинал")));
  const { button: go, setLabel: labelGo } = composerAction('photo-go', tr("Создать"), 'generation');
  const error = el('p', { id: 'photo-error', class: 'error photo-error', 'aria-live': 'polite' });
  const orphanLine = el('p', { id: 'photo-orphan', class: 'status photo-error', 'aria-live': 'polite' });
  mcp = sectionMcp('photo', { native: !ctx.hint, fields: ['prompt', 'size', 'strength', 'n'],
    onChange: paintSource, onBusy: syncBusy, onPhoto: (item) => { if (!unfilter([item])) feed.reload(); } });
  const promptBox = fieldBox(prompt, { attach: chipPhoto, tools: [chipTranslate] });
  const promptTools = chipPhoto.parentNode;
  const promptTail = promptTools.lastElementChild;
  const upscaleAttach = el('span', { hidden: true });
  const seriesWrap = el('div', { class: 'chip-wrap' }, chipSeries, seriesMenu);
  const form = el('form', { class: 'composer', id: 'photo-composer', hidden: !!ctx.hint }, sourceBox, promptBox.box, promptBox.error,
    el('div', { class: 'composer-bar composer-compact' }, el('div', { class: 'composer-opts' }, quickPick, mcp.control, mcp.operations, upscaleAttach, chipSize.wrap, chipTranslate,
      chipUndo, seriesWrap, mcp.fields, presets.wrap), go));
  const nativeHint = ctx.hint?.('hint-bar');
  const root = el('div', { class: 'photo' }, head, status, feedBox, error, orphanLine, mcp.output, nativeHint || form,
    selection.bar);
  view.append(root);
  const draft = sectionDraft('photo', prompt);
  if (prompt.value) autosize();

  let focusId = null;            // запись из «В работе», которую ещё ждёт лента
  const feed = createFeed(feedBox, {
    key: (item) => item.id,
    render: card,
    quiet: ['elapsed', 'chain'],          // время идущей — таймер tick; цепочка — не в карточке
    load: async (last) => (await api('GET', `/api/images?limit=${PAGE}${modelQuery()}${pageQuery(last)}`)).items,
    empty: ctx.hint ? tr("Здесь появятся ваши картинки.") : tr("Здесь появятся ваши картинки. Опишите картинку внизу и нажмите «Создать»."),
    head: tableHead(['', tr("Промпт"), tr("Модель"), tr("Размер"), 'Seed', tr("Время"), '']),
    onChange: () => {
      selection.sync();
      focusCard();
    },
    dayTools: selection.dayTools,
  });
  selection.attach({ root, head, feedBox, feed, error });

  /** Отбор ленты по модели (чип в шапке): параметр страниц ленты и перелистывания просмотра. */
  function modelQuery() {
    return feedModel.value ? `&model=${encodeURIComponent(feedModel.value)}` : '';
  }

  /** Записи другой модели в отобранную ленту не встают молча: отбор снимается, лента — заново. */
  function unfilter(list) {
    for (const item of list) feedModel.add(item.model);
    if (!feedModel.value || list.every((item) => item.model === feedModel.value)) return false;
    feedModel.set(null);
    feed.reload();
    return true;
  }

  /* переход к записи из «В работе» (#/photo?id=…): готовая — просмотр, иначе — её карточка в ленте;
   * ?id из адреса убирается: повторное «Открыть» снова сменит адрес */
  function focusCard() {
    const node = focusId && feedBox.querySelector(`.photo-card[data-id="${CSS.escape(focusId)}"]`);
    if (!node) return;
    focusId = null;
    for (const old of feedBox.querySelectorAll('.jobs-focus')) old.classList.remove('jobs-focus');
    node.classList.add('jobs-focus');
    node.scrollIntoView({ block: 'center' });
  }

  /** ?id адреса — при сборке и при переходе внутри раздела (update): прочее состояние не трогает. */
  function follow(wanted) {
    if (!wanted) return;
    history.replaceState(history.state, '', '#/photo');
    api('GET', `/api/images/${encodeURIComponent(wanted)}`).then((item) => {
      if (!alive) return;
      if (item.state === 'done' && item.media_id) {
        const shown = root.querySelector('#viewer');
        if (shown) shown.close();                       // просмотр один: прежний уступает
        openViewer(item);
      } else {
        focusId = item.id;
        if (!unfilter([item])) focusCard();
      }
    }, (err) => { if (alive) error.textContent = words(err); });
  }
  follow(ctx.query.get('id'));

  /* меню чипов и раздела */
  function sizeMenu() {
    const name = el('span', { class: 'chip-name compact-label' });
    const symbol = el('span', { class: 'compact-icon' });
    const chip = el('button', { type: 'button', class: 'chip ctl-chip', id: 'chip-size' },
      symbol, name, icon('down', 'ico caret compact-label'));
    const list = el('div', { class: 'chip-menu', id: 'chip-size-menu', role: 'menu' });
    const chipPopup = popupMenu(chip, list, { side: 'above' });
    let options = [];
    const paint = () => {
      const [format, label] = options.find(([value]) => value === size) || options[0] || [null, tr("Размер")];
      name.textContent = label.split(' ')[0];
      chip.title = label;
      chip.setAttribute('aria-label', label);
      symbol.replaceChildren(icon(SIZES.some(([value]) => value === format) ? format : 'maximize'));
      for (const b of list.querySelectorAll('[data-value]')) b.setAttribute('aria-checked', String(b.dataset.value === size));
    };
    const fill = (next) => {
      options = next;
      list.replaceChildren(...options.map(([value, label]) =>
        menuItem(label, { radio: true, attrs: { 'data-value': value }, onSelect: () => {
          size = value;
          paint();
          chipPopup.close(true);
        } })));
      paint();
    };
    fill(SIZES);
    return { wrap: el('div', { class: 'chip-wrap' }, chip, list), fill, paint };
  }

  function choiceKey(c) {
    return c ? `${c.connection_id}:${c.model}` : null;
  }

  /** Варианты чипа «модель» — отмеченные модели раздела «Фото», выбор — его умолчание. */
  function loadModels(section) {
    const operations = new Set(section.links.flatMap(link => link.operations || []));
    canDescribe = operations.has('describe');
    canTranslate = operations.has('translate');
    upscaleModes.clear();
    for (const mode of ['restore', 'fast']) {
      if (operations.has('upscale_' + mode)) upscaleModes.add(mode);
    }
    choices = section.links.flatMap(({ connection: c, models, model_labels: labels, strength_models: force,
      mask_models: mask, seed_models: seed, image_sizes: dimensions }) => models.map((m) => {
      const label = labels && Object.hasOwn(labels, m) ? labels[m] : modelLabel(m);
      const pick = { connection_id: c.id, model: m, kind: c.kind, label, dimensions: dimensions?.[m],
        strength: !!force?.includes(m), mask: !!mask?.includes(m), seed: !!seed?.includes(m) };
      return [choiceKey(pick), label, pick];
    }));
    const def = section.default && choices.find((c) => c[0] === `${section.default.connection_id}:${section.default.model}`);
    choice = (def || choices[0] || [])[2] || null;
    mcp.bindApiModels(apiModelOptions(section.links, ({ connection, model_labels }, model) =>
      el('option', { value: `${connection.id}:${model}` }, model_labels?.[model] || modelLabel(model))),
      () => choiceKey(choice), value => {
        choice = choices.find(entry => entry[0] === value)?.[2] || null;
        paintSource();
      });
    paintSource();
  }

  function say(text, bad) {
    status.textContent = text;
    status.className = `status photo-status${bad ? ' error' : ''}`;
  }

  /* Исходное фото с устройства или из истории. Новый выбор отменяет подстановку предыдущего файла. */
  function setSource(f, mediaId = null, original = f) {
    choosing += 1;
    preparingSource = false;
    file.value = '';
    if (source?.file) URL.revokeObjectURL(source.url);
    source = f ? { file: f, original, url: URL.createObjectURL(f) } : mediaId ? { mediaId, url: media(mediaId, '?thumb=1') } : null;
    mcp.syncPhotoSource(!!source);
    if (source) sources.set('source', source);
    else sources.delete('source');
    if (source) sourceImg.src = source.url;
    else sourceImg.removeAttribute('src');
    chipPhoto.classList.toggle('on', !!source);
    paintSource();
    syncBusy();
  }

  function paintSource() {
    const active = !!mcp.tool;
    describePick.hidden = !canDescribe;
    upscalePick.hidden = !upscaleModes.size && !mcp.fileSource(['upscale_image']);
    labelQuickPick(quickAction === 'upscale' ? (source?.file ? tr("Улучшить фото") : tr("Улучшить фото с устройства…")) : tr("Выбрать исходное фото"));
    quickPick.hidden = quickAction === 'upscale' ? upscalePick.hidden : quickAction !== 'edit' || !!source;
    const describe = ['image_describe', 'describe_image'].includes(mcp.tool);
    const upscale = mcp.tool === 'upscale_image';
    form.hidden = !!ctx.hint && !active;
    if (nativeHint) {
      nativeHint.hidden = active;
      if (active && !form.parentNode) nativeHint.after(form);
    }
    const blocked = !!source && active && !mcp.hasFile('artifact_id');
    const edit = blocked && (mcp.editSource(mcp.serverId) || mcp.editSource());
    sourceBox.hidden = !source || !active && mcp.operation === 'create';
    sourceNote.hidden = !blocked;
    sourceNote.textContent = blocked ? tr("Текущий инструмент не принимает исходное фото.") : '';
    sourceChange.hidden = !blocked || !(edit || !ctx.hint);
    if (!sourceChange.hidden) sourceChange.textContent = tr("Переключиться на {0}", edit ? mcp.sourceName(edit) : tr("Студия"));
    sourceChange.onclick = !blocked ? null : () => {
      if (edit) mcp.selectSource(edit);
      else mcp.useNative();
      error.textContent = '';
      prompt.focus();
    };
    strengthLabel.hidden = active ? !mcp.has('strength') : !choice?.strength;
    mcp.syncModels();
    chipSize.wrap.hidden = active && !mcp.has('size');
    seriesWrap.hidden = active && (!mcp.has('n') || seriesMax() < 2);
    if (upscale !== promptBox.box.hidden) {
      promptBox.box.hidden = promptBox.error.hidden = upscale;
      upscaleAttach.hidden = !upscale;
      if (upscale) upscaleAttach.append(chipPhoto);
      else promptTools.insertBefore(chipPhoto, promptTail);
    }
    refine.hidden = active || !prompt.value.trim();
    presets.wrap.hidden = upscale;
    chipTranslate.hidden = !translating && (!canTranslate || !prompt.value);
    chipUndo.hidden = upscale || !undo;
    labelGo(upscale ? tr("Улучшить фото") : describe ? tr("Описать фото")
      : mcp.operation === 'edit' ? tr("Изменить фото") : tr("Создать"));
    paintSizes();
    series.refresh();
  }

  /** Размеры: у инструмента MCP со списком `size` — его значения (знакомые — своими подписями, прочие — как есть). */
  function paintSizes() {
    const limits = mcp.tool && mcp.has('size') ? mcp.limits('size') : null;
    const nativeSizes = choice?.dimensions && !mcp.tool ? SIZES.map(([key, label, size]) => {
      const shown = choice.dimensions[size];
      return [key, shown ? label.replace(/\d+×\d+/, shown.replace('x', '×')) : label, size];
    }) : SIZES;
    const list = Array.isArray(limits?.enum) && limits.enum.length && limits.enum.every(value => typeof value === 'string')
      ? limits.enum.map((value) => SIZES.find((s) => s[2] === value) || [value, value, value]) : nativeSizes;
    if (JSON.stringify(list) === JSON.stringify(sizes)) return;
    sizes = list;
    if (!sizes.some((s) => s[0] === size)) size = (sizes.find((s) => s[2] === limits?.default) || sizes[0])[0];
    chipSize.fill(sizes.map(([value, label]) => [value, label]));
  }

  /** Серия у инструмента MCP — не больше `n.maximum` его схемы (и не больше своей SERIES_MAX). */
  function seriesMax() {
    if (!mcp?.tool) return ctx.me.photo_series_max || SERIES_MAX;
    const top = mcp?.tool && mcp.has('n') ? mcp.limits('n')?.max : null;
    return Number.isFinite(top) ? Math.max(1, Math.min(SERIES_MAX, Math.floor(top))) : SERIES_MAX;
  }

  /* пресеты: снимок поля и чипов, применение пресета */
  function snapshot() {
    return { model: choice ? choice.model : null, connection_id: choice ? choice.connection_id : null, size,
      strength: Number(strength.value), prompt: prompt.value.trim() || null };
  }

  /** Модель — если пара есть среди отмеченных моделей раздела (пары нет — единственная связь с этой моделью);
   * формат и сила — всегда; промпт — в пустое
   * поле, в непустое — после вопроса («Оставить свой» ставит всё, кроме промпта). Seed пресета прежнего
   * кода не ставится: поля seed нет. */
  function applyPreset(p) {
    const rest = () => {
      if (p.model) {
        const same = choices.filter(([, , c]) => c.model === p.model);
        // подключение пресета пересоздали (новый id) — единственная связь раздела с этой моделью
        const found = same.find(([, , c]) => p.connection_id === null || p.connection_id === undefined
          || c.connection_id === p.connection_id) || (same.length === 1 ? same[0] : null);
        if (found) {
          choice = found[2];
          mcp.syncModels();
          say('', false);
        } else {
          say(tr("модели «{0}» нет в разделе — выбрана текущая", modelLabel(p.model)), false);
        }
      }
      if (SIZES.some((s) => s[0] === p.size)) {
        size = p.size;
        chipSize.paint();
      }
      if (p.strength !== null && p.strength !== undefined) {
        strength.value = String(p.strength);
        strengthValue.textContent = Number(strength.value).toFixed(2);
      }
      paintSource();
    };
    if (!p.prompt || !prompt.value.trim() || prompt.value.trim() === p.prompt) {
      if (p.prompt) {
        prompt.value = p.prompt;
        autosize();
      }
      rest();
      return;
    }
    const replace = button(tr("Заменить"), { class: 'btn btn-accent', id: 'preset-prompt-replace' });
    const keep = button(tr("Оставить свой"), { class: 'btn', id: 'preset-prompt-keep' });
    const dialog = openDialog(root, { id: 'preset-prompt-dialog', title: tr("Заменить промпт пресетом?"),
      body: [el('p', { class: 'muted small' }, tr("В поле уже есть промпт. Модель, формат и силу пресет поставит в любом случае."))],
      actions: [keep, replace] });
    replace.addEventListener('click', () => {
      prompt.value = p.prompt;
      autosize();
      dialog.close();
      rest();
    });
    keep.addEventListener('click', () => {
      dialog.close();
      rest();
    });
  }

  /* занятость: одно задание за раз */
  function isBusy() {
    return submitting || describing || preparingSource || preparingDescription || !!translating || !!orphan
      || running.size > 0 || mcp.busy;
  }

  function syncBusy() {
    const busy = isBusy();
    // «Повторить» неудачной и отменённой — в ленте: карточки перерисовываются, их кнопки ищутся на месте
    for (const b of [go, ...gated, ...feedBox.querySelectorAll('.card-repeat, .card-variants')]) {
      b.disabled = busy;
      b.title = busy ? tr("Дождитесь конца текущего задания") : '';
    }
    describeFile.disabled = busy;                    // «Описать фото с устройства…» меню раздела
    upscaleFile.disabled = upscalePick.disabled = quickPick.disabled = busy;
    chipTranslate.disabled = busy && !translating;   // во время перевода «EN» его отменяет
    chipTranslate.title = translating ? tr("Отменить перевод")
      : busy ? tr("Дождитесь конца текущего задания") : tr("Перевести промпт на английский");
    chipTranslate.setAttribute('aria-label', chipTranslate.title);
  }

  /* 409 busy: задание картинки с другой вкладки или устройства — в ленте, её перечитать; описание или
   * перевод (detail.kind) в ленте не видны — строка с «Отменить», кнопки закрыты до их конца (опрос статуса) */
  function busyElsewhere(err) {
    if (err?.code !== 'busy') return;
    const { id, kind } = err.detail || {};
    const path = { description: 'descriptions', translation: 'translations' }[kind];
    if (!path || !id) {
      feed.reload();
      return;
    }
    if (orphan?.id === id) return;
    clearTimeout(orphan?.timer);
    const job = { id, timer: null };
    orphan = job;
    const stop = el('button', { type: 'button', class: 'btn-link', id: 'photo-orphan-cancel' }, tr("Отменить"));
    orphanLine.replaceChildren(kind === 'description'
      ? tr("Идёт описание фото, начатое раньше — в другой вкладке или до перезагрузки страницы.")
      : tr("Идёт перевод промпта, начатый раньше — в другой вкладке или до перезагрузки страницы."), ' ', stop);
    stop.addEventListener('click', () => {
      stop.disabled = true;
      api('POST', `/api/images/${encodeURIComponent(id)}/cancel`).then(
        () => { stop.replaceWith(tr("Отменяется — дождитесь освобождения карты.")); },
        (e) => { stop.disabled = false; error.textContent = words(e); });
    });
    const end = (reason = '') => {
      if (orphan !== job) return;
      orphan = null;
      orphanLine.replaceChildren();
      error.textContent = reason;
      syncBusy();
    };
    let fails = 0;
    const check = async () => {
      if (!alive || orphan !== job) return;
      try {
        const r = await api('GET', `/api/images/${path}/${encodeURIComponent(id)}`);
        if (!alive || orphan !== job) return;
        if (['done', 'error', 'cancelled'].includes(r.state)) return end();
        fails = 0;
      } catch (e) {
        if (!alive || orphan !== job) return;
        if (e.code === 'gone') return end();
        if (++fails >= STATUS_FAILS) return end(words(e));
      }
      job.timer = setTimeout(check, POLL_MS);
    };
    job.timer = setTimeout(check, POLL_MS);
    syncBusy();
  }

  /* своё описание или перевод, начатые до перезагрузки (PWA выгружена, вкладку закрыли): при открытии раздела и
   * «Открыть» в «В работе» — снова его окно «Описать» или «EN» с временем; текст — обычным опросом */
  function reopenText() {
    if (ctx.hint) return;
    api('GET', '/api/images/text').then((job) => {
      if (!alive || !job.id || describing || translating || orphan) return;
      if (job.kind === 'description') describe({ jobId: job.id, elapsed: job.elapsed, mediaId: job.source_media_id });
      else if (job.kind === 'translation') translate({ id: job.id, elapsed: job.elapsed });
    }, () => {});
  }

  /* карточки ленты */
  function watch(item) {
    const entry = running.get(item.id);
    if (RUNNING.has(item.state)) {
      if (entry) {
        entry.item = item;
        entry.at = Date.now();
      } else running.set(item.id, { item, at: Date.now(), timer: setTimeout(() => poll(item.id), POLL_MS) });
    } else if (entry) {
      clearTimeout(entry.timer);
      running.delete(item.id);
    }
    syncBusy();
  }

  function forget(id) {
    const entry = running.get(id);
    if (entry) clearTimeout(entry.timer);
    running.delete(id);
    syncBusy();
  }

  /* Одна цепочка опросов на задание: позвали, пока опрос в пути (отмена), — его ответ устарел,
   * он выбрасывается, и тот же опрос сразу спрашивает заново. */
  async function poll(id) {
    const entry = running.get(id);
    if (!entry || !alive) return;
    clearTimeout(entry.timer);
    if (entry.inflight) {
      entry.again = true;
      return;
    }
    entry.inflight = true;
    entry.again = false;
    let item = null;
    try {
      item = await api('GET', `/api/images/${id}`);
      entry.failures = 0;
    } catch (err) {
      if (alive && err.code === 'gone') {
        forget(id);
        if (entry.item.mcp_job_id) await feed.reload();
        else feed.remove(id);
        return;
      }
      entry.failures = (entry.failures || 0) + 1;
      if (alive && running.get(id) === entry && !entry.again && entry.failures >= STATUS_FAILS) {
        forget(id);
        const time = feedBox.querySelector(`.photo-card[data-id="${id}"] .card-time`);
        if (time) time.textContent = tr("Статус недоступен");
        error.textContent = words(err);
        return;
      }
    } finally {
      entry.inflight = false;
    }
    if (!alive) return;
    if (item && !entry.again) {
      if (item.id !== id) {
        forget(id);
        await feed.reload();  // у завершённого задания MCP в ленте отдельная карточка на каждый файл
        return;
      }
      feed.update(item);
      watch(item);
    }
    if (running.get(id) === entry) entry.timer = setTimeout(() => poll(id), entry.again ? 0 : POLL_MS);
  }

  function busyText(entry) {
    const item = entry.item;
    if (item.state === 'queued') return cap(serverMessage(item.detail));      // «в очереди серии · 2 из 3» — без таймера
    const spent = clock(item.elapsed + (Date.now() - entry.at) / 1000);
    return withCard(`${item.state === 'cancelling' ? tr("Отменяю") : tr("Генерирую")} · ${spent}`, item.card);
  }

  function cardProgress(item) {
    return item.mcp_job_id ? serverMessage(item.detail) : busyText(running.get(item.id));
  }

  /** Картинка карточки: миниатюра; в превью — и полный файл, если миниатюры мало (srcset). */
  function picture(item) {
    const thumb = media(item.media_id, '?thumb=1');
    const [w, h] = String(item.size).split('x').map(Number);
    const big = layout.value === 'preview' && w > 0 && h > 0;
    return el('img', { src: thumb, alt: '', loading: 'lazy', decoding: 'async',
      srcset: big ? `${thumb} ${Math.round(w * Math.min(1, THUMB_SIDE / Math.max(w, h)))}w, ${media(item.media_id)} ${w}w` : null,
      sizes: big ? '(max-width: 760px) 100vw, 400px' : null });
  }

  function openButton(item, ...inside) {
    const open = el('button', { type: 'button', class: 'card-open', 'aria-label': tr("Открыть картинку") }, ...inside);
    open.addEventListener('click', (event) => openViewer(item, null, event.currentTarget));
    return open;
  }

  function saveButton(item) {
    const save = el('button', { type: 'button', class: 'card-save', 'aria-label': tr("Скачать"), title: tr("Скачать") }, icon('save'));
    save.addEventListener('click', (event) => {
      event.stopPropagation();
      saveMedia(item.media_id, root);
    });
    return save;
  }

  function canCancel(item) {
    return CANCELLABLE.has(item.state);
  }

  function cancelButton(item) {
    return button(tr("Отменить"), { class: 'btn-link card-cancel' }, async (event) => {
      event.currentTarget.disabled = true;
      try {
        await api('POST', `/api/images/${item.id}/cancel`);
      } catch (err) {
        say(words(err), true);
      }
      poll(item.id);
    });
  }

  function deleteButton(item) {
    return button(tr("Удалить"), { class: 'btn-link card-delete' }, () => remove(item).catch((err) => say(words(err), true)));
  }

  /** «Повторить» неудачной и отменённой: то же тело, что у «Повторить» просмотра (repeatBody); без модели раздела — нет. */
  function repeatButton(item) {
    if (!canRepeatPhoto(item)) return null;
    const busy = isBusy();
    return button(tr("Повторить"), { class: 'btn-link card-repeat', disabled: busy,
      title: busy ? tr("Дождитесь конца текущего задания") : null }, () => repeatPhoto(item));
  }

  function noteText(item) {
    return item.state === 'cancelled' ? cap(serverMessage(item.detail)) || tr("Отменено") : tr("Ошибка: {0}", serverMessage(item.detail) || tr("картинка не получена"));
  }

  /** Модель, размер и seed — столбцы таблицы (seed внешнего сервиса не показывается). */
  function params(item) {
    const shown = seedOf(item);
    const label = item.model_label || (item.model ? modelLabel(item.model) : item.mcp_server);
    return [label, String(item.size || '').replace('x', '×'), shown !== null ? `seed ${shown}` : ''];
  }

  /** Строка вида «Таблица»: миниатюра, промпт, модель, размер, seed, время или ход, действие. */
  function row(item, node) {
    const done = item.state === 'done' && item.media_id;
    const busy = RUNNING.has(item.state);
    const when = done ? el('span', {}, timeOf(item.created))
      : busy ? el('b', { class: 'card-time' }, cardProgress(item))
        : el('span', { class: item.state === 'error' ? 'error' : 'muted' }, noteText(item));
    const opener = done ? openButton(item, picture(item)) : null;
    if (opener) openFeedRow(node, opener);
    node.append(opener || el('span', { class: 'row-thumb' }, busy ? el('span', { class: 'ring', 'aria-hidden': 'true' }) : null),
    el('p', { class: 'cell-prompt', title: item.prompt }, item.prompt),
    el('span', { class: 'cell-meta' }, ...params(item).map((p) => el('span', {}, p)), el('span', { class: 'cell-when' }, when)),
    el('span', { class: 'cell-act' }, ...(done ? [saveButton(item)] : busy ? [canCancel(item) ? cancelButton(item) : null]
      : [repeatButton(item), deleteButton(item)])));
    return node;
  }

  function card(item) {
    if (item.model) feedModel.add(item.model);
    watch(item);
    const node = el('div', { class: 'card photo-card', 'data-id': item.id, 'data-state': item.state });
    if (layout.value === 'table') return selection.decorate(row(item, node), item);
    if (item.state === 'done' && item.media_id) {
      // «Скачать» — рядом с .card-open, а не внутри: кнопка в кнопке недопустима
      node.append(openButton(item, picture(item),
        layout.value === 'tiles' ? el('span', { class: 'card-cap' }, params(item)[0]) : null), saveButton(item));
    } else if (RUNNING.has(item.state)) {
      node.append(el('div', { class: 'card-busy' }, el('span', { class: 'ring', 'aria-hidden': 'true' }),
        el('b', { class: 'card-time' }, cardProgress(item)),
        canCancel(item) ? cancelButton(item) : item.mcp_job_id ? null : el('p', { class: 'small' }, cap(serverMessage(item.detail)))));
    } else {
      node.append(el('div', { class: `card-note${item.state === 'error' ? ' error' : ''}` }, el('p', {}, noteText(item)),
        el('span', { class: 'card-note-acts' }, repeatButton(item), variantsButton(item, 'btn-link'), deleteButton(item))));
    }
    if (layout.value === 'preview') {
      const [w, h] = String(item.size).split('x').map(Number);
      if (w > 0 && h > 0) node.style.setProperty('--ratio', `${w} / ${h}`);
      node.append(el('div', { class: 'card-info' }, el('p', { class: 'card-prompt', title: item.prompt }, item.prompt),
        el('p', { class: 'card-meta' }, [...paramParts(item), timeOf(item.created)].filter(Boolean).join(' · '))));
    }
    return selection.decorate(node, item);
  }

  const tick = setInterval(() => {
    for (const [id, entry] of running) {
      if (entry.item.mcp_job_id) continue;
      const time = feedBox.querySelector(`.photo-card[data-id="${id}"] .card-time`);
      if (time) time.textContent = busyText(entry);
    }
  }, 1000);

  /* задание */
  /** Новые записи — в ленту сразу все (строки серии — по порядку, первая сверху). */
  async function adopt(ids) {
    try {
      const items = await Promise.all(ids.map((id) => api('GET', `/api/images/${id}`)));
      if (unfilter(items)) return;                    // лента заново — новые записи придут первой страницей
      for (const item of items.reverse()) feed.prepend(item);
    } catch {
      feed.reload();
    }
  }

  async function create(body, path = '/api/images', fail = error) {
    if (submitting) return false;
    submitting = true;
    fail.textContent = '';
    syncBusy();
    try {
      const out = await api('POST', path, body);
      await adopt(out.ids || [out.id]);
      kick();
      return true;
    } catch (err) {
      fail.textContent = words(err);
      busyElsewhere(err);                             // задание с другой вкладки или устройства
      return false;
    } finally {
      submitting = false;
      syncBusy();
    }
  }

  /** Тело задания из поля и чипов (без seed — его выбирает студия); withSource — с исходным фото, если оно выбрано. */
  function compose(text, withSource, many) {
    const picked = choice ? { model: choice.model, connection_id: choice.connection_id } : {};
    if (!withSource || !source) return { prompt: text, size, ...picked, ...(many ? { series: many } : {}) };
    if (source.mediaId) {
      return { prompt: text, size, ...picked, source_media_id: source.mediaId,
        ...(choice?.strength ? { strength: Number(strength.value) } : {}), ...(many ? { series: many } : {}) };
    }
    if (source.file.size > PHOTO_MAX) throw new Error(tr("Фото больше 20 МиБ"));
    const body = new FormData();
    for (const [k, v] of Object.entries({ prompt: text, size, ...picked })) body.append(k, String(v));
    if (choice?.strength) body.append('strength', strength.value);
    if (many) body.append('series', JSON.stringify(many));
    body.append('image', source.file, source.file.name);
    return body;
  }

  function submit(withSource = true) {
    const text = prompt.value.trim();
    if (withSource && mcp.tool) {
      error.textContent = '';
      if (source && !mcp.hasFile('artifact_id')) {
        error.textContent = tr("Текущий инструмент не принимает исходное фото.");
        if (!sourceChange.hidden) sourceChange.focus();
        return;
      }
      if ((mcp.tool === 'upscale_image' || mcp.hasFile('artifact_id')) && !source) {
        error.textContent = tr("Выберите исходное фото");
        return;
      }
      const originalSource = source;
      const accepted = ok => { if (ok && sources.get('source') === originalSource) sources.delete('source'); };
      if (mcp.tool === 'upscale_image') {
        mcp.run({}, { files: { artifact_id: source.original || { mediaId: source.mediaId } } }).then(accepted);
        return;
      }
      const many = series.value();
      const raw = prompt.value;
      mcp.run({ prompt: text || undefined, size: (sizes.find(([key]) => key === size) || sizes[0])[2],
        strength: Number(strength.value), n: many?.count || 1 }, { files: { artifact_id: source?.file || source } }).then(ok => {
        accepted(ok);
        if (ok) draft.sent(raw);
        if (ok && many && mcp.has('n')) series.reset();
      });
      return;
    }
    if (!text) {
      error.textContent = tr("Напишите промпт");
      return;
    }
    if (withSource && mcp.operation === 'edit' && !source) {
      error.textContent = tr("Выберите исходное фото");
      return;
    }
    const many = withSource && series.value();
    withSource = withSource && mcp.operation === 'edit';
    let body;
    try {
      body = compose(text, withSource, many);
    } catch (err) {
      error.textContent = words(err);
      return;
    }
    const value = prompt.value;
    const submitted = source;
    create(body).then((ok) => {
      if (ok) draft.sent(value);                    // отправленный промпт черновиком не возвращается
      if (ok && withSource && sources.get('source') === submitted) sources.delete('source');
      if (ok && many) series.reset();               // серия — на один запуск
    });
  }

  function canRepeatPhoto(item) {
    if (!item.mcp_job_id && UPSCALERS.has(item.model)) return false;
    return item.mcp_job_id ? Boolean(item.prompt) && (!['edit', 'brush'].includes(item.kind) || !!item.source_media_id) : !ctx.hint;
  }

  function mcpSource(item) {
    return item.mcp_job_id ? item.mcp_server_id + ':' + item.mcp_tool : undefined;
  }

  function repeatPhoto(item, count, viewer, fail = error) {
    const key = mcpSource(item);
    if (!key) return create(repeatBody(item));
    const tool = mcp.option(key);
    if (!tool || (item.mask_media_id && !tool.files.mask_artifact_id)) {
      fail.textContent = tr("Инструмент MCP недоступен");
      return false;
    }
    const seed = count === undefined ? item.seed ?? undefined : undefined;
    const files = item.source_media_id ? { artifact_id: { mediaId: item.source_media_id } } : {};
    if (item.mask_media_id) files.mask_artifact_id = { mediaId: item.mask_media_id };
    return mcp.run({ prompt: item.prompt, model: item.model || undefined, size: item.size || undefined,
      seed, strength: item.strength ?? undefined, n: count ?? 1 }, { files, source: key, photoJobId: item.mcp_job_id }).then(ok => {
      if (!ok) fail.textContent = mcp.error || tr("Инструмент MCP недоступен");
      else viewer?.close();
      return ok;
    });
  }

  function repeatBody(item) {
    const known = SIZES.find((s) => s[2] === item.size);
    const body = { prompt: item.prompt, model: item.model, size: known ? known[0] : 'original', seed: seedOf(item) };
    if (item.connection_id != null) body.connection_id = item.connection_id;
    if (item.source_media_id) {
      body.source_media_id = item.source_media_id;
      if (item.strength !== null && item.strength !== undefined) body.strength = item.strength;
      if (item.mask_media_id) body.mask_media_id = item.mask_media_id;      // правка кистью — с той же маской
    }
    return body;
  }

  /** «Ещё варианты»: тело «Повторить» без seed (его выбирает студия) и серия по seed; правка кистью — по одному
   * варианту (серии с маской сервер не принимает). Новые записи — в начало ленты (adopt). */
  function chooseVariants(item, after = () => {}) {
    const key = mcpSource(item);
    const limit = key ? mcp.option(key)?.schema.properties?.n?.maximum : seriesMax();
    const top = item.mask_media_id || !Number.isFinite(limit) ? 1 : Math.max(1, Math.min(key ? SERIES_MAX : seriesMax(), Math.floor(limit)));
    const count = el('select', { id: 'photo-variants-count', 'aria-label': tr("Сколько вариантов") },
      ...Array.from({ length: top }, (_, i) => el('option', { value: String(i + 1) }, String(i + 1))));
    const fail = el('p', { class: 'error', 'aria-live': 'polite' });
    const go = button(tr("Сделать"), { class: 'btn btn-accent', id: 'photo-variants-go', disabled: isBusy() });
    const dialog = openDialog(root, { id: 'photo-variants-dialog', title: tr("Ещё варианты"),
      body: [el('p', {}, key ? tr("Повтор с тем же промптом и моделью, с новым seed, если инструмент его поддерживает.") : item.mask_media_id ? tr("Тот же промпт, модель, исходник и маска; seed — новый. Правка кистью — по одному варианту.")
        : tr("Тот же промпт, модель, размер и исходник; seed у каждой картинки — новый.")),
      el('label', {}, tr("Картинок: "), count), fail], actions: [go] });
    go.addEventListener('click', async () => {
      const body = key ? null : repeatBody(item);
      if (body) delete body.seed;
      const n = Number(count.value);
      if (body && n > 1) body.series = { count: n, vary: 'seed' };
      go.disabled = true;
      fail.textContent = '';
      if (await (key ? repeatPhoto(item, n, null, fail) : create(body))) {
        dialog.close();
        after();
      } else {
        if (!key) fail.textContent = error.textContent;
        go.disabled = isBusy();
      }
    });
  }

  function variantsButton(item, cls, after) {
    if (!canRepeatPhoto(item)) return null;
    const busy = isBusy();
    return button(tr("Ещё варианты"), { class: `${cls} card-variants`, disabled: busy,
      title: busy ? tr("Дождитесь конца текущего задания") : null }, () => chooseVariants(item, after));
  }

  /** «В поле»: промпт, модель, формат, сила и исходник записи (тем же файлом истории) — в поле и чипы; свой
   * непустой промпт заменяется после вопроса. Ничего не хранится: значения — из открытой записи. */
  function toField(item, viewer) {
    const apply = () => {
      viewer.close();
      prompt.value = item.prompt;
      autosize();
      const fromMcp = item.mcp_job_id && mcp.selectSource(mcpSource(item), item.model);
      const same = !item.mcp_job_id ? choices.filter(([, , c]) => c.model === item.model) : [];
      if (same.length) {
        mcp.useNative();
        choice = (same.find(([key]) => key === choiceKey(choice)) || same[0])[2];
        mcp.syncModels();
        say('', false);
      } else if (item.mcp_job_id) {
        say(fromMcp ? '' : tr("Инструмент MCP недоступен"), !fromMcp);
      } else {
        mcp.useNative();
        say(tr("модели «{0}» нет в разделе — выбрана текущая", modelLabel(item.model)), false);
      }
      const known = sizes.find((s) => s[2] === item.size);
      if (known) {
        size = known[0];
        chipSize.paint();
      }
      if (item.strength !== null && item.strength !== undefined) {
        strength.value = String(item.strength);
        strengthValue.textContent = Number(strength.value).toFixed(2);
      }
      setSource(null, item.source_media_id);
      prompt.focus();
    };
    const own = prompt.value.trim();
    if (!own || own === item.prompt) {
      apply();
      return;
    }
    const replace = button(tr("Заменить"), { class: 'btn btn-accent', id: 'photo-field-replace' });
    const ask = openDialog(root, { id: 'photo-field-dialog', title: tr("Заменить промпт?"),
      body: [el('p', { class: 'muted small' }, tr("В поле уже есть промпт — промпт записи встанет вместо него."))],
      actions: [replace] });
    replace.addEventListener('click', () => {
      ask.close();
      apply();
    });
  }

  function useAsSource(item, viewer, fail) {
    if ((mcp.tool || ctx.hint) && !mcp.acceptsPhotoSource()) {
      const server = mcp.serverId || item.mcp_server_id;
      const edit = (server && mcp.editSource(server, { withPrompt: true }))
        || mcp.editSource(undefined, { withPrompt: true });
      if (edit) mcp.selectSource(edit);
      else if (!ctx.hint) mcp.useNative();
      else {
        fail.textContent = tr("Нет доступного инструмента для создания фото по исходнику");
        return;
      }
    }
    viewer.close('source');
    error.textContent = '';
    setSource(null, item.media_id);
    prompt.focus();
  }

  async function remove(item, dialogs = []) {
    try {
      await api('DELETE', `/api/images/${item.id}`);
    } catch (err) {
      if (err.code !== 'gone') throw err;
    }
    for (const d of dialogs) d.close();
    forget(item.id);
    feed.remove(item.id);
  }

  /* просмотр */
  function openMcpEditor(item, key) {
    const current = mcp.selection();
    if (`${current?.server_id}:${current?.tool}` !== key) {
      mcp.selectSource(key, item.mcp_server_id ? item.model : undefined);
    }
    const args = mcp.selection().arguments;
    const format = (sizes.find(([value]) => value === size) || sizes[0])?.[2];
    openEditor(item, args.model ? { model: args.model } : null, null, {
      strength: schemaLimits(mcp.option(key).schema.properties?.strength),
      async submit(text, redraw, png) {
        if (isBusy()) throw new Error(tr("Дождитесь конца текущего задания"));
        const files = { artifact_id: { mediaId: item.media_id } };
        if (png) files.mask_artifact_id = new File([png], 'mask.png', { type: 'image/png' });
        if (!await mcp.run({ ...args, prompt: text, size: format, strength: redraw, n: 1 }, { source: key, files })) {
          throw new Error(mcp.error || tr("Инструмент MCP недоступен"));
        }
      },
    });
  }

  function openViewer(item, gallery = null, opener = document.activeElement) {
    const canNative = !ctx.hint;
    const remoteSource = mcpSource(item);
    const canRepeat = canRepeatPhoto(item);
    const selected = mcp.serverId && `${mcp.serverId}:${mcp.tool}`;
    const selectedBrush = mcp.option(selected)?.files.mask_artifact_id && (!remoteSource || mcp.serverId === item.mcp_server_id)
      ? selected : null;
    const img = el('img', { src: media(item.media_id), alt: tr("Картинка") });
    const stage = el('div', { class: 'viewer-stage' }, img);
    const close = iconButton('x', tr("Закрыть"), { class: 'icon-btn viewer-close' });
    const act = (text, cls, fn) => button(text, { class: `btn btn-sm ${cls}` }, fn);
    const dialog = el('dialog', { id: 'viewer', class: 'viewer', 'aria-label': tr("Просмотр картинки") });
    const starts = [
      act(tr("Изменить"), 'act-edit', () => {
        const edit = selectedBrush || (remoteSource && mcp.editSource(item.mcp_server_id));
        if (remoteSource && !edit) {
          missing.textContent = tr("Этот сервер MCP не предоставляет инструмент для изменения фото");
          return;
        }
        dialog.close();
        if (edit) {
          if (mcp.option(edit)?.files.mask_artifact_id) {
            openMcpEditor(item, edit);
            return;
          }
          mcp.selectSource(edit, item.model);
          setSource(null, item.media_id);
          prompt.focus();
          return;
        }
        mcp.useNative();
        openEditor(item, choice, (created) => {
          adopt(created.ids || [created.id]);
          kick();
        });
      }),
      act(seedOf(item) === null ? tr("Повторить") : tr("Повторить с тем же seed"), 'act-repeat', () => {
        if (remoteSource) repeatPhoto(item, undefined, dialog, missing);
        else {
          dialog.close();
          repeatPhoto(item);
        }
      }),
      canDescribe && act(tr("Описать"), 'act-describe', () => {
        dialog.close();
        describe({ mediaId: item.media_id });
      }),
      act(tr("Ещё варианты"), 'act-variants', () => chooseVariants(item, () => dialog.close()))];
    const upscale = (upscaleModes.size || mcp.fileSource(['upscale_image'])) && act(tr("Улучшить фото"), 'act-upscale', () => {
      dialog.close();
      chooseUpscale({ mediaId: item.media_id, server: item.mcp_server_id });
    });
    if (upscale) starts.push(upscale);
    // без модели раздела «Изменить», «Повторить», «Ещё варианты» и «В поле» не начать — их нет; «Описать» решает шлюз раздела
    const canUseSource = canNative || remoteSource || mcp.tool;
    const actions = el('div', { class: 'viewer-actions' }, canNative || remoteSource || selectedBrush ? starts[0] : null,
      canUseSource ? act(tr("Взять за основу"), 'act-use-source', () => useAsSource(item, dialog, missing)) : null,
      act(tr("Создать видео"), 'act-animate', () => {
        dialog.close();
        ctx.navigate(`video?photo=${encodeURIComponent(item.id)}`);
      }),
      canRepeat ? starts[1] : null, canRepeat ? starts[3] : null, starts[2] || null, upscale || null,
      item.prompt && (canNative || remoteSource) ? act(tr("В поле"), 'act-to-field', () => toField(item, dialog)) : null,
      act(tr("Скачать"), 'act-download', () => saveMedia(item.media_id, root)),
      // ссылка «Поделиться» на картинку (chat_shares.ITEMS): картинка, промпт и модель
      act(tr("Поделиться"), 'act-share', () => shareDialog(dialog, `/api/images/${encodeURIComponent(item.id)}/share`,
        tr("Картинка"), api, { kind: 'images' })),
      act(tr("Удалить"), 'btn-danger act-delete', () => confirmDelete(item, dialog)));
    for (const b of starts) if (b) gated.add(b);
    syncBusy();
    const missing = el('p', { id: 'photo-viewer-error', class: 'error small', 'aria-live': 'polite' });
    const onOpen = async (id) => {
      try {
        const step = await api('GET', `/api/images/${encodeURIComponent(id)}`);
        if (!dialog.open || !alive) return;
        dialog.close();
        openViewer(step);
      } catch (err) {
        missing.textContent = err.code === 'gone' ? tr("Картинка удалена") : words(err);
      }
    };
    // цепочка — у записи из GET /api/images/<id>; у записи ленты её нет — догрузить
    let chain = el('ol', { class: 'viewer-chain' });
    const showChain = (steps) => {
      const next = chainList(steps, { current: item.id, onOpen });
      chain.replaceWith(next);
      chain = next;
      // исходник с файлом — предыдущий шаг цепочки (удалённая строка файл не уносит, пока на него ссылаются)
      const at = steps.findIndex((s) => s.image_id === item.id);
      const before = at > 0 ? steps[at - 1] : null;
      if (before && before.media_id) {
        actions.prepend(act(tr("Сравнить с исходником"), 'act-compare', () => openCompare(root,
          { media_id: before.media_id, label: stepLabel(before, at) }, { media_id: item.media_id, label: stepLabel(steps[at], at + 1) })));
      }
    };
    if (item.chain) showChain(item.chain);
    else {
      api('GET', `/api/images/${encodeURIComponent(item.id)}`).then((full) => {
        if (dialog.open) showChain(full.chain);
      }, (err) => { missing.textContent = err.code === 'gone' ? tr("Картинка удалена") : words(err); });
    }
    const variants = el('div', { class: 'viewer-variants', hidden: true });
    api('GET', `/api/images/${encodeURIComponent(item.id)}/variants`).then(({ siblings, children }) => {
      if (!dialog.open || (!siblings.length && !children.length)) return;
      const strip = (title, list, cls) => (list.length ? el('div', { class: `variants-row ${cls}` },
        el('p', { class: 'variants-title' }, title), el('div', { class: 'variants-list' }, ...list.map((v) => {
          const open = el('button', { type: 'button', class: 'variant-open', 'data-id': v.id,
            'aria-label': tr("Открыть вариант"), title: paramParts(v).filter(Boolean).join(' · ') },
          el('img', { src: media(v.media_id, '?thumb=1'), alt: '', loading: 'lazy', decoding: 'async' }));
          open.addEventListener('click', () => {
            dialog.close();
            openViewer(v);
          });
          return open;
        }))) : null);
      variants.replaceChildren(strip(tr("Из того же исходника"), siblings, 'variants-siblings'),
        strip(tr("Сделаны из этой"), children, 'variants-children'));
      variants.hidden = false;
    }, () => {});                                       // варианты — подсказка: без них просмотр тот же
    dialog.append(el('div', { class: 'viewer-top' }, close), stage,
      el('div', { class: 'viewer-bar' }, chain, variants, missing, actions));
    close.addEventListener('click', () => dialog.close());
    dialog.addEventListener('close', () => {
      for (const b of starts) gated.delete(b);
      dialog.remove();
    });
    // 1:1 — точка под пальцем или курсором остаётся на месте; клик мимо картинки — закрыть
    img.addEventListener('click', (event) => {
      if (dialog.classList.contains('full')) {
        dialog.classList.remove('full');
        return;
      }
      if (!img.naturalWidth) return;
      const box = img.getBoundingClientRect();
      const fit = Math.min(box.width / img.naturalWidth, box.height / img.naturalHeight);
      const width = img.naturalWidth * fit, height = img.naturalHeight * fit;
      // Поля вокруг вписанного фото входят в прямоугольник img, но остаются фоном просмотра.
      const fx = (event.clientX - box.left - (box.width - width) / 2) / width;
      const fy = (event.clientY - box.top - (box.height - height) / 2) / height;
      if (fx < 0 || fx > 1 || fy < 0 || fy > 1) { dialog.close(); return; }
      const offsetX = (event.clientX - box.left) * img.clientWidth / box.width;
      const offsetY = (event.clientY - box.top) * img.clientHeight / box.height;
      dialog.classList.add('full');
      stage.scrollLeft = fx * img.offsetWidth - offsetX;
      stage.scrollTop = fy * img.offsetHeight - offsetY;
    });
    stage.addEventListener('click', (event) => { if (event.target === stage) dialog.close(); });
    root.append(dialog);
    dialog.showModal();
    viewerNavigation(dialog, { item, items: feed.items(), section: 'images', open: openViewer,
      done: feedBox.dataset.feed === 'end', opener, gallery, query: modelQuery() });
    return dialog;
  }

  /** Подпись картинки в сравнении: номер шага цепочки и модель · seed · сила (загрузка — «фото с устройства»). */
  function stepLabel(step, n) {
    const parts = paramParts(step).filter(Boolean);
    return `${n}. ${parts.length ? parts.join(' · ') : tr("Фото с устройства")}`;
  }

  function confirmDelete(item, viewer) {
    const fail = el('p', { class: 'error' });
    const confirm = button(tr("Удалить"), { class: 'btn btn-danger solid', id: 'photo-delete-confirm' });
    const dialog = openDialog(root, { id: 'photo-delete-dialog', title: tr("Удалить картинку?"),
      body: [el('p', {}, tr("Картинка уйдёт в корзину на 14 дней вместе с файлом — оттуда её можно вернуть. Если из неё сделаны другие картинки или ролики, файл останется у них исходником.")), fail], actions: [confirm] });
    confirm.addEventListener('click', async () => {
      confirm.disabled = true;
      try {
        await remove(item, [dialog, viewer]);
      } catch (err) {
        fail.textContent = words(err);
        confirm.disabled = false;
      }
    });
  }

  /* «Описать»: текст можно править, «Создать по описанию» — без исходного фото. from.jobId — подхват
   * идущего или готового описания (reopenText): без отправки, сразу опрос; фото с устройства тогда не показать */
  function describe(from) {
    const preview = el('img', { id: 'describe-photo', alt: tr("Фото для описания") });
    const url = from.file ? URL.createObjectURL(from.file) : null;
    if (url || from.mediaId) preview.src = url || media(from.mediaId, '?thumb=1');
    else preview.hidden = true;
    const wait = el('p', { id: 'describe-status', class: 'muted small', 'aria-live': 'polite' }, tr("Модель описывает фото · {0}", '0:00'));
    const text = el('textarea', { id: 'describe-text', class: 'input', rows: '10', maxlength: String(PROMPT_MAX), disabled: true });
    const extra = el('textarea', { id: 'describe-extra', class: 'input', rows: '2', maxlength: String(EXTRA_MAX),
      placeholder: tr("Например: другое освещение, цвет одежды или дополнительные детали") });
    const counter = el('p', { id: 'describe-counter', class: 'muted small' });
    const fail = el('p', { id: 'describe-error', class: 'error', role: 'alert' });
    const make = button(tr("Создать по описанию"), { class: 'btn btn-accent', id: 'describe-create', disabled: true });
    const toField = button(tr("В поле промпта"), { class: 'btn', id: 'describe-to-field', disabled: true });
    const dialog = openDialog(root, { id: 'describe-dialog', title: tr("Описание картинки"), actions: [toField, make], body: [preview,
      el('p', { class: 'muted small' }, tr("Описание на английском можно поправить и использовать как промпт.")),
      wait, field(tr("Подробное описание"), text, 'text'), field(tr("Ваш дополнительный текст"), extra, 'extra'), counter, fail] });
    const started = Date.now() - (from.elapsed || 0) * 1000;
    let jobId = null;
    let finished = false;
    let open = true;
    let timer = null;
    const clockTick = setInterval(() => { wait.textContent = tr("Модель описывает фото · {0}", clock((Date.now() - started) / 1000)); }, 1000);
    const combined = () => {
      const more = extra.value.trim();
      return text.value.trim() + (more ? `\n\nAdditional instructions:\n${more}` : '');
    };
    const count = () => {
      counter.textContent = tr("{0} / {1} знаков. Генерация пойдёт по тексту, без исходного фото.", combined().length, PROMPT_MAX);
    };
    const stop = () => {
      finished = true;
      describing = false;
      clearInterval(clockTick);
      wait.hidden = true;
      syncBusy();
    };
    text.addEventListener('input', count);
    extra.addEventListener('input', count);
    /* окно закрыли или ушли из раздела (destroy: удалённый <dialog> события close не шлёт); задание без
     * id отменит .then создания — он видит !open */
    const shut = () => {
      if (!open) return;
      open = false;
      if (shutDescribe === shut) shutDescribe = null;
      clearTimeout(timer);
      if (url) URL.revokeObjectURL(url);
      if (jobId && !finished) api('POST', `/api/images/${jobId}/cancel`).catch(() => {});
      if (!finished) stop();
    };
    shutDescribe = shut;
    dialog.addEventListener('close', shut);
    /* описание — в поле промпта (create — и сразу генерация); свой непустой промпт заменяется после вопроса */
    const place = (create) => {
      const prompted = combined();
      if (!text.value.trim() || prompted.length > PROMPT_MAX) {
        fail.textContent = tr("Нужно непустое описание; вместе с дополнением — не больше {0} знаков.", PROMPT_MAX);
        return;
      }
      const apply = () => {
        prompt.value = prompted;
        autosize();
        dialog.close();
        if (create) submit(false);
        else prompt.focus();
      };
      const own = prompt.value.trim();
      if (!own || own === prompted) {
        apply();
        return;
      }
      const replace = button(tr("Заменить"), { class: 'btn btn-accent', id: 'describe-replace' });
      const ask = openDialog(root, { id: 'describe-replace-dialog', title: tr("Заменить промпт описанием?"),
        body: [el('p', { class: 'muted small' }, tr("В поле уже есть промпт — описание встанет вместо него."))],
        actions: [replace] });
      replace.addEventListener('click', () => {
        ask.close();
        apply();
      });
    };
    make.addEventListener('click', () => place(true));
    toField.addEventListener('click', () => place(false));

    async function poll() {
      if (!open || !alive) return;
      try {
        const r = await api('GET', `/api/images/descriptions/${jobId}`);
        if (!open) return;
        if (r.state === 'done') {
          stop();
          text.value = r.text;
          api('DELETE', `/api/images/descriptions/${jobId}`).catch(() => {});    // получено — сервер стирает
          text.disabled = false;
          make.disabled = false;
          toField.disabled = false;
          if (r.truncated) fail.textContent = tr("Достигнут лимит ответа модели; описание можно дополнить вручную.");
          count();
          text.focus();
          return;
        }
        if (r.state === 'error' || r.state === 'cancelled') {
          stop();
          fail.textContent = r.state === 'error' ? tr("Ошибка: {0}", serverMessage(r.detail)) : cap(serverMessage(r.detail)) || tr("Отменено");
          return;
        }
      } catch (err) {
        if (!open) return;
        if (err.code === 'gone') {
          stop();
          fail.textContent = words(err);
          return;
        }
      }
      timer = setTimeout(poll, POLL_MS);
    }

    describing = true;
    syncBusy();
    if (from.jobId) {
      jobId = from.jobId;
      poll();
      return;
    }
    const body = new FormData();
    if (from.file) body.append('image', from.file, from.file.name);
    else body.append('source_media_id', from.mediaId);
    api('POST', '/api/images/descriptions', body).then((out) => {
      jobId = out.id;
      if (!open) {
        api('POST', `/api/images/${jobId}/cancel`).catch(() => {});
        return;
      }
      timer = setTimeout(poll, POLL_MS);
    }, (err) => {
      stop();
      if (open) fail.textContent = words(err);
      busyElsewhere(err);
    });
  }

  /* «EN»: перевод промпта на английский. resume — подхват идущего
   * или готового перевода (reopenText, { id, elapsed }): без отправки, сразу опрос */
  async function translate(resume = null) {
    if (translating) {                                    // нажали ещё раз — отменить (id ещё нет — после создания)
      translating.cancelled = true;
      if (translating.id) api('POST', `/api/images/${translating.id}/cancel`).catch(() => {});
      return;
    }
    const text = prompt.value.trim();
    if (!text && !resume) {
      error.textContent = tr("Напишите промпт");
      return;
    }
    error.textContent = '';
    const job = { id: resume?.id || null, started: Date.now() - (resume?.elapsed || 0) * 1000, cancelled: false };
    translating = job;
    prompt.readOnly = true;                               // правка во время перевода пропала бы
    chipTranslate.hidden = false;                         // подхват при пустом поле: время и отмена — на виду
    const paint = () => { chipTranslate.textContent = `EN · ${clock((Date.now() - job.started) / 1000)}`; };
    paint();
    const timer = setInterval(paint, 1000);
    syncBusy();
    try {
      if (!resume) {
        job.id = (await api('POST', '/api/images/translations', { prompt: text })).id;
        if (job.cancelled) api('POST', `/api/images/${job.id}/cancel`).catch(() => {});
      }
      let fails = 0;
      for (;;) {
        await new Promise((resolve) => setTimeout(resolve, POLL_MS));
        if (!alive) {                                     // ушли из раздела: перевод никто не заберёт
          api('POST', `/api/images/${job.id}/cancel`).catch(() => {});
          return;
        }
        let r;
        try {
          r = await api('GET', `/api/images/translations/${job.id}`);
        } catch (err) {
          if (err.code === 'gone') throw err;
          if (job.cancelled) break;                       // отменили, а ответа нет — отмена уже ушла
          if (++fails >= STATUS_FAILS) {                  // не связь мигнула, а отказ надолго — поле вернуть
            api('POST', `/api/images/${job.id}/cancel`).catch(() => {});
            throw new Error(tr("Перевод не получился: {0}", err.message));
          }
          continue;                                       // связь мигнула — спросить ещё раз
        }
        fails = 0;
        if (r.state === 'done') {
          if (!job.cancelled) {                           // отмена опоздала — перевод не нужен
            const original = prompt.value;
            prompt.value = r.text;
            undo = { original, translated: prompt.value };   // «Вернуть оригинал» — пока поле не правили
            autosize();
          }
          api('DELETE', `/api/images/translations/${job.id}`).catch(() => {});   // получен — сервер стирает
          break;
        }
        if (r.state === 'error') throw new Error(tr("Перевод не получился: {0}", serverMessage(r.detail)));
        if (r.state === 'cancelled') break;
      }
    } catch (err) {
      if (alive) {
        error.textContent = words(err);
        busyElsewhere(err);
      }
    } finally {
      clearInterval(timer);
      translating = null;
      if (alive) {
        prompt.readOnly = false;
        chipTranslate.textContent = 'EN';
        chipTranslate.hidden = !canTranslate || !prompt.value;
        syncBusy();
      }
    }
  }

  /* освобождение карты (администратор) */
  async function release() {
    menuPopup.close();
    say('', false);
    try {
      const { results, labels } = await api('POST', '/api/images/release');
      const names = Object.keys(results);
      say(names.map((k) => `${labels?.[k] || modelLabel(k)} — ${serverMessage(results[k].message)}`).join('; '),
        names.some((k) => results[k].state === 'error'));
    } catch (err) {
      say(words(err), true);
    }
  }

  /* после любой записи поля (ввод, пресет, описание — все зовут autosize): поле изменилось — «Вернуть оригинал» нет */
  function autosize() {
    refine.hidden = !!mcp.tool || !prompt.value.trim();
    if (undo && prompt.value !== undo.translated) undo = null;
    chipUndo.hidden = mcp.tool === 'upscale_image' || !undo;
    chipTranslate.hidden = !translating && (!canTranslate || !prompt.value);
    fitText(prompt);
  }

  /* события (меню закрывают сами: menu.js) */

  async function attachSource(selected) {
    if (!selected) return;
    if (!ACCEPT.split(',').includes(selected.type) || !selected.size) {
      error.textContent = tr("Выберите фото PNG, JPEG или WebP");
      return;
    }
    error.textContent = '';
    const mine = ++choosing;
    preparingSource = true;
    syncBusy();
    let f;
    try {
      f = await resizePhoto(selected, PHOTO_SIDE);
    } catch (err) {
      if (alive && mine === choosing) {
        preparingSource = false;
        error.textContent = words(err);
        syncBusy();
      }
      return;
    }
    if (!alive || mine !== choosing) return;
    if (f.size > PHOTO_MAX) {
      preparingSource = false;
      error.textContent = tr("Фото больше 20 МиБ");
      syncBusy();
    } else setSource(f, null, selected);
  }
  file.addEventListener('change', () => {
    const selected = file.files[0];
    file.value = '';
    attachSource(selected);
  });
  const unbindImagePaste = imagePaste(file, attachSource);
  dropFiles(root, ([selected]) => attachSource(selected), () => !form.hidden && !file.disabled);
  sourceClear.addEventListener('click', () => {
    error.textContent = '';
    setSource(null);
  });
  strength.addEventListener('input', () => {
    strengthValue.textContent = Number(strength.value).toFixed(2);
    series.refresh();                                   // сила «от» серии по силе — этот ползунок
  });
  chipTranslate.addEventListener('click', () => translate());
  chipUndo.addEventListener('click', () => {
    if (undo && prompt.value === undo.translated) prompt.value = undo.original;
    undo = null;
    autosize();
    prompt.focus();
  });
  function chooseUpscale({ file: input, mediaId, server = mcp.serverId }) {
    if (isBusy()) return;
    const tools = ['upscale_image'];
    const key = (server && mcp.fileSource(tools, server)) || (!upscaleModes.size && mcp.fileSource(tools));
    if (!key && !upscaleModes.size) {
      error.textContent = tr("Инструмент MCP недоступен");
      return;
    }
    const props = key ? mcp.option(key).schema.properties : null;
    const limits = schemaLimits(props?.scale);
    const names = { restore: tr("Восстановление"), fast: tr("Быстрое увеличение") };
    const modes = props ? schemaLimits(props.mode)?.enum || [] : [...upscaleModes];
    const mode = modes.length ? el('select', { class: 'input', name: 'upscale-mode' },
      ...modes.map(value => el('option', { value }, Object.hasOwn(names, value) ? names[value] : String(value)))) : null;
    if (mode && modes.includes(props?.mode?.default)) mode.value = props.mode.default;
    const low = limits?.min ?? 1;
    const high = limits?.max ?? 4;
    const scale = !props || props.scale ? el('input', { class: 'input', name: 'upscale-scale', type: 'number',
      min: String(low), max: String(high), step: limits?.type === 'integer' ? '1' : 'any',
      value: String(limits?.default ?? Math.min(high, Math.max(low, 2))), required: true }) : null;
    const fail = el('p', { class: 'error', 'aria-live': 'polite' });
    const submit = button(tr("Улучшить фото"), { class: 'btn btn-accent', id: 'photo-upscale-submit' });
    const dialog = openDialog(root, { id: 'photo-upscale-dialog', title: tr("Улучшить фото"),
      body: [input && el('p', {}, input.name), key && el('p', { class: 'muted small' }, tr("Обработка на сервере {0}", mcp.sourceName(key))),
        mode && field(tr("Режим улучшения"), mode, 'upscale-mode'),
        scale && field(tr("Масштаб от {0} до {1}", low, high), scale, 'upscale-scale'), fail],
      actions: [submit], guard: () => !submitting && !mcp.busy });
    submit.addEventListener('click', async () => {
      if ((scale && !scale.reportValidity()) || isBusy()) return;
      submit.disabled = true;
      if (key) {
        const ok = await mcp.run({ mode: mode?.value, scale: scale ? Number(scale.value) : undefined },
          { source: key, files: { artifact_id: input || { mediaId } } });
        if (ok) dialog.close();
        else { fail.textContent = mcp.error || tr("Инструмент MCP недоступен"); submit.disabled = false; }
        return;
      }
      const body = new FormData();
      if (input) body.append('image', input);
      else body.append('source_media_id', mediaId);
      body.append('mode', mode.value);
      body.append('scale', scale.value);
      if (await create(body, '/api/images/upscales', fail)) dialog.close();
      else submit.disabled = false;
    });
  }
  upscaleFile.addEventListener('change', () => {
    const selected = upscaleFile.files[0];
    upscaleFile.value = '';
    if (!selected) return;
    if (selected.size > 10 * 1024 * 1024) error.textContent = tr("Фото больше 10 МиБ");
    else chooseUpscale({ file: selected });
  });
  describeFile.addEventListener('change', async () => {
    const selected = describeFile.files[0];
    describeFile.value = '';
    if (!selected || isBusy()) return;
    preparingDescription = true;
    file.disabled = true;
    syncBusy();
    try {
      const f = await resizePhoto(selected, PHOTO_SIDE);
      if (!alive) return;
      if (f.size > PHOTO_MAX) error.textContent = tr("Фото больше 20 МиБ");   // как у «Создать»: тело Apache не пропустит
      else describe({ file: f });
    } catch (err) {
      if (alive) error.textContent = words(err);
    } finally {
      if (alive) {
        preparingDescription = file.disabled = false;
        syncBusy();
      }
    }
  });
  prompt.addEventListener('input', autosize);
  enterSends(prompt, () => form.requestSubmit());
  form.addEventListener('submit', (event) => {
    event.preventDefault();
    if (!go.disabled) submit(true);
  });
  const pending = sources.get('source');
  if (ctx.file) attachSource(ctx.file);
  else if (pending) setSource(pending.file, pending.mediaId, pending.original);
  else if (quickAction === 'edit') mcp.syncPhotoSource(true);
  syncBusy();
  reopenText();
  if (!ctx.hint) presets.load();
  api('GET', '/api/sections').then(({ sections }) => {
    if (alive) loadModels(sections.find((s) => s.id === 'photo'));
  }, (err) => say(words(err), true));

  return {
    clearSource() { setSource(null); },
    follow,
    reopenText,
    shortcut(action) {
      if (action === quickAction) return;
      quickAction = action;
      paintSource();
    },
    destroy() {
      draft.save();
      alive = false;
      unbindImagePaste();
      mcp.destroy();
      if (shutDescribe) shutDescribe();
      selection.destroy();
      clearInterval(tick);
      for (const entry of running.values()) clearTimeout(entry.timer);
      running.clear();
      if (source) URL.revokeObjectURL(source.url);
    },
  };
}

export function mount(view, ctx) {
  screen = build(view, ctx);
}

/** Переход внутри открытого раздела (#/photo?id=…): только ?id — промпт, исходник, серия и выделение целы; без ?id
 * («Открыть» описания или перевода в «В работе») — их окно (reopenText). */
export function update(ctx) {
  if (!screen) return;
  const id = ctx.query.get('id');
  screen.shortcut(ctx.query.get('action'));
  if (id) screen.follow(id);
  else screen.reopenText();
}

export function unmount() {
  if (screen) screen.destroy();
  screen = null;
}
