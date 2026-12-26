import { message as serverMessage, tr } from './i18n.js';
import { transferText } from './time.js';
/* Раздел «Видео» (#/video): лента роликов по дням в одном из видов (views.js), поле промпта снизу
 * (field.js: «очистить», микрофон) с фото-источником над ним и строкой чипов под ним (модель — если в
 * разделе их больше одной, длительность, качество, «плавно») и «Оживить» справа; seed выбирает студия
 * (поля нет, спека 2026-10-27-studio-ui-tidy, 4.5). Превью — карточка с ходом ролика и плеером, у ролика из фото истории —
 * «Промпты» (цепочка, chain.js); плитка и таблица — постер и ход, готовый ролик открывается в
 * просмотре (плеер, цепочка, «Скачать», «Удалить»). Цепочку записи ленты (в ней — только число
 * шагов) догружает GET /api/videos/<id>.
 *
 * Ролик: POST /api/videos (форма: файл `image` с устройства или `source_media_id` — фото, пришедшее
 * из раздела «Фото» адресом #/video?photo=<image_id>, с описанием исходного фото как контекстом;
 * прежний #/video?source=<media_id> тоже принимается). Ведёт ролик наблюдатель службы; идущие
 * ролики ленты (queued, in_progress) страница опрашивает GET /api/videos/<id> раз в POLL_MS — и
 * найденные после перезагрузки тоже. Роликов может идти несколько: очередь — у шлюза.
 * Раздел без модели (ctx.hint): лента и просмотр — как всегда, вместо поля промпта — подсказка.
 * #/video?id=<id> («Открыть» в «В работе», jobs.js): готовый — просмотр, иначе — его карточка; в уже
 * открытом разделе — update, без пересборки (промпт и фото-источник целы); созданный ролик зовёт
 * jobs.kick(). «Повторить» и «Ещё варианты» (2–4) у законченного ролика — POST /api/videos/<id>/repeat:
 * тот же кадр, промпт и параметры, новый seed. «В поле» просмотра — кадр (source_media_id), описание фото,
 * движение и параметры ролика в поле и чипы. Фильтр по модели в меню — отбор ленты GET /api/videos?model=;
 * «Неудачные» режима выделения — select.js. Текст сервера — только textContent. */
import { api } from './api.js';
import { dropFiles } from './chat-drop.js';
import { icon } from './icons.js';
import { menuItem, popupMenu } from './menu.js';
import { chainList } from './chain.js';
import { createFeed, pageQuery } from './feed.js';
import { composerAction, enterSends, fieldBox, fitText, imagePaste } from './field.js';
import { memoryDrafts, sectionDraft } from './drafts.js';
import { kick } from './jobs.js';
import { shareDialog } from './chat-share.js';
import { saveMedia } from './save.js';
import { createSelection } from './select.js';
import { apiModelOptions, modelLabel } from './models.js';
import { sectionMcp } from './mcp-sections.js';
import { button, el, openDialog, withCard, words } from './ui.js';
import { groupHeader } from './section-tabs.js';
import { modelFilter, openFeedRow, tableHead, timeOf, viewSwitch } from './views.js';
import { viewerNavigation } from './viewer-navigation.js';

const POLL_MS = 3000;
const PAGE = 30;
const PROMPT_MAX = 4000;
const NATIVE_SECONDS = [1, 30];
const DEFAULT_SECONDS = 5;
const PHOTO_MAX = 20 * 1024 * 1024;
const ACCEPT = 'image/png,image/jpeg,image/webp,image/bmp';
const QUALITIES = [['fast', tr("Быстро 480p")], ['standard', tr("Обычно 576p")], ['high', tr("Высоко 720p")]];
// Old records retain their actual legacy profile; new H3 jobs use native only.
const RESOLUTION = { fast: '480p', standard: '576p', high: '720p' };
const SOURCES = { given: tr("свой промпт"), auto: tr("придуман по фото"), fallback: tr("запасной промпт") };
const RUNNING = new Set(['queued', 'in_progress']);
const MOTION_HINT = tr("Опишите движение в кадре");

let screen = null;
const sources = memoryDrafts('video', tr("Неотправленные вложения"), () => screen?.clearSource());

function clock(sec) {
  const s = Math.max(0, Math.floor(sec));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
}

function cap(text) {
  return text ? text.charAt(0).toUpperCase() + text.slice(1) : '';
}

/** Промпт ролика: описание исходного фото (если есть) и движение — одним текстом с подписями. */
function videoText(context, motion) {
  return context ? `Описание исходного фото:\n${context}\n\nДвижение в видео:\n${motion || 'Естественное движение в кадре.'}` : motion;
}

function media(id, query = '') {
  return `/api/media/${encodeURIComponent(id)}${query}`;
}

function build(view, ctx) {
  let quality = 'standard';
  let smooth = true;
  let source = null;             // { file, url } с устройства или { mediaId, url } из раздела «Фото»
  let submitting = false;
  let loadingSource = false;
  let sourceVersion = 0;         // смена фото и уход из раздела делают ответ переноса устаревшим
  const running = new Map();     // id → { item, at, timer } — идущие ролики ленты
  let alive = true;

  /* разметка */
  const feedBox = el('div', { id: 'video-feed', class: 'video-feed' });
  const selection = createSelection({ section: 'video', nouns: [tr("ролик"), tr("ролика"), tr("роликов")],
    selectable: (item) => !RUNNING.has(item.state), failed: (item) => item.state === 'failed' || item.state === 'cancelled',
    mediaOf: (item) => (item.state === 'done' && item.media_id) || null, remove: (item) => remove(item) });
  const layout = viewSwitch('video', 'preview', (name) => {
    feedBox.dataset.view = name;
    feed.redraw();
  });
  feedBox.dataset.view = layout.value;
  const feedModel = modelFilter('video', modelLabel, () => feed.reload());
  const toggle = el('button', { type: 'button', class: 'icon-btn', id: 'video-menu-toggle',
    'aria-label': tr("Ещё"), title: tr("Ещё") }, icon('more'));
  const orientation = el('select', { class: 'input' },
    ...[['source', tr("Как у исходника")], ['portrait', tr("Портрет")], ['landscape', tr("Альбом")], ['square', tr("Квадрат")]]
      .map(([value, name]) => el('option', { value }, name)));
  const refineMotion = el('input', { type: 'checkbox' });
  const sequence = el('input', { type: 'number', class: 'input', min: 6, max: 600, step: 1 });
  const sceneOptions = menuItem(tr("Ориентация и движение"), { onSelect: () => {
    menuPopup.close(true);
    openDialog(root, { id: 'video-scene', title: tr("Ориентация и движение"), cancelText: tr("Закрыть"),
      body: [el('label', {}, tr("Ориентация кадра"), orientation),
        el('label', {}, tr("Серия из отрезков по 5 с, общая длина 6–600 с (необязательно)"), sequence),
        el('p', { class: 'small muted' }, tr("Свободное место заполняется размытым фоном.")),
        el('label', { class: 'check' }, refineMotion, tr("Дополнить движение с учётом кадра, света и длительности"))] });
  } });
  const menu = el('div', { id: 'video-menu', role: 'menu', 'aria-label': tr("Ещё") },
    sceneOptions, menuItem(tr("Фильтр по модели"), { attrs: { id: 'video-filter-model' },
      onSelect: () => { menuPopup.close(true); feedModel.open(root); } }));
  const menuPopup = popupMenu(toggle, menu, { align: 'end' });
  const head = groupHeader(tr("Видео"), 'media-head', selection.tools,
    el('div', { class: 'head-tools' }, selection.button, layout.node, el('div', { class: 'media-menu-wrap' }, toggle, menu)));

  const file = el('input', { type: 'file', id: 'video-file', class: 'sr', accept: ACCEPT });
  const pick = el('label', { class: 'icon-btn attach', id: 'video-pick', title: tr("Фото для ролика — выбрать с устройства") }, icon('clip'),
    el('span', { class: 'sr' }, tr("Фото для ролика — выбрать с устройства")), file);
  const sourceImg = el('img', { alt: tr("Фото для ролика") });
  const sourceName = el('span', { class: 'video-source-name' });
  const sourceClear = el('button', { type: 'button', class: 'icon-btn', id: 'video-source-clear', 'aria-label': tr("Убрать фото"),
    title: tr("Убрать фото") }, icon('x'));
  const chosen = el('div', { class: 'video-chosen', hidden: true }, sourceImg, sourceName, sourceClear);
  const sourceBox = el('div', { id: 'video-source', class: 'video-source', hidden: true }, chosen);
  const photoPrompt = el('textarea', { id: 'video-photo-prompt', class: 'input', rows: '3',
    'aria-label': tr("Описание исходного фото"), maxlength: '24000' });
  // счётчик: описание фото и движение уходят одним промптом до PROMPT_MAX; «Без описания фото» — только движение
  const photoCount = el('span', { id: 'video-photo-count', class: 'small muted' });
  const photoDrop = el('button', { type: 'button', class: 'btn-link', id: 'video-photo-drop' }, tr("Без описания фото"));
  const photoContext = el('details', { id: 'video-photo-context', hidden: true },
    el('summary', { class: 'small muted' }, tr("Описание исходного фото")),
    el('p', { class: 'small muted' }, tr("Передаётся вместе с описанием движения. Можно изменить или очистить.")), photoPrompt,
    el('p', { class: 'small' }, photoCount, ' ', photoDrop));
  const prompt = el('textarea', { id: 'video-prompt', rows: '1', maxlength: String(PROMPT_MAX), 'aria-label': tr("Промпт движения"),
    placeholder: MOTION_HINT });
  const secondsWords = tr("Длительность: {0}–{1} с", ...NATIVE_SECONDS);
  const seconds = el('input', { id: 'video-seconds', inputmode: 'numeric', maxlength: String(String(NATIVE_SECONDS[1]).length),
    value: String(DEFAULT_SECONDS), 'aria-label': secondsWords, autocomplete: 'off' });
  const chipSeconds = el('label', { class: 'chip ctl-chip chip-num', id: 'chip-seconds', title: secondsWords }, seconds,
    el('span', {}, tr("с")));
  const qualityName = el('span', { class: 'chip-name compact-label' });
  const chipQuality = el('button', { type: 'button', class: 'chip ctl-chip', id: 'chip-quality' },
    icon('sliders', 'ico compact-icon'), qualityName, icon('down', 'ico caret compact-label'));
  const qualityMenu = el('div', { class: 'chip-menu', id: 'chip-quality-menu', role: 'menu', 'aria-label': tr("Качество") },
    ...QUALITIES.map(([value, label]) => menuItem(label, { radio: true, attrs: { 'data-value': value }, onSelect: () => {
      quality = value;
      paintQuality();
      qualityPopup.close(true);
    } })));
  const qualityPopup = popupMenu(chipQuality, qualityMenu, { side: 'above' });
  const chipSmooth = el('button', { type: 'button', class: 'chip ctl-chip', id: 'chip-smooth', 'aria-pressed': 'true',
    title: tr("Плавно: дорисовка кадров до 32 к/с; выключено — 16 к/с"), 'aria-label': tr("плавно") },
    icon('media', 'ico compact-icon'), el('span', { class: 'compact-label' }, tr("плавно")));
  // модель — из отмеченных раздела «Видео»; выбор показывается, только если вариантов больше одного
  const modelPick = el('select', { id: 'video-model', hidden: true });
  // выбор «как у Агентов» (picker.js): select под кнопкой хранит значение и change
  function nativeQuality() { return !mcp.tool && modelPick.selectedOptions[0]?.dataset.native === 'true'; }
  function fixedSeconds() { return mcp.tool ? null : Number(modelPick.selectedOptions[0]?.dataset.seconds) || null; }
  function paintModel() {
    const active = !!mcp.tool;
    form.hidden = !!ctx.hint && !active;
    if (nativeHint) {
      nativeHint.hidden = active;
      if (active && !form.parentNode) nativeHint.after(form);
    }
    mcp.syncModels();
    sceneOptions.hidden = active;
    chipSeconds.hidden = active && !mcp.has('seconds');
    qualityWrap.hidden = active && !mcp.has('quality');
    pick.hidden = active && !mcp.hasFile('artifact_id');
    sourceBox.hidden = !source || pick.hidden;
    photoContext.hidden = pick.hidden || !photoPrompt.value;
    chipSmooth.hidden = nativeQuality() || (active && !mcp.has('smooth'));
    seconds.readOnly = fixedSeconds() !== null;
    chipQuality.disabled = nativeQuality();
    qualityPopup.close();
    const fixed = fixedSeconds();
    if (fixed !== null) seconds.value = String(fixed);
    paintSeconds();
    paintQuality();
    paintGo();
  }
  /** [от, до, умолчание] целых секунд: у инструмента MCP с `seconds` — из его схемы, иначе (и при бессмысленной
   * схеме) — свои NATIVE_SECONDS. */
  function secondsRange() {
    const fixed = fixedSeconds();
    if (fixed !== null) return [fixed, fixed, fixed];
    const limits = mcp.tool && mcp.has('seconds') ? mcp.limits('seconds') : null;
    const low = limits ? Math.max(1, Math.ceil(limits.min ?? NATIVE_SECONDS[0])) : NATIVE_SECONDS[0];
    const high = limits ? Math.floor(limits.max ?? NATIVE_SECONDS[1]) : NATIVE_SECONDS[1];
    if (low > high) return [...NATIVE_SECONDS, DEFAULT_SECONDS];
    const wanted = limits?.default;
    const fallback = Number.isInteger(wanted) && wanted >= low && wanted <= high ? wanted : Math.min(Math.max(DEFAULT_SECONDS, low), high);
    return [low, high, fallback];
  }
  function paintSeconds() {
    const [low, high, fallback] = secondsRange();
    const words = tr("Длительность: {0}–{1} с", low, high);
    seconds.maxLength = String(high).length;
    seconds.setAttribute('aria-label', words);
    chipSeconds.title = words;
    const value = seconds.value.trim();
    if (!/^\d+$/.test(value) || Number(value) < low || Number(value) > high) seconds.value = String(fallback);
  }
  modelPick.addEventListener('change', paintModel);
  const { button: go, setLabel: labelGo } = composerAction('video-go', tr("Оживить"), 'video');
  const error = el('p', { id: 'video-error', class: 'error video-error', 'aria-live': 'polite' });
  const mcp = sectionMcp('video', { native: !ctx.hint, fields: ['prompt', 'seconds', 'quality', 'smooth'],
    onChange: paintModel, onBusy: paintGo, onVideo: (item) => {
      if (feedModel.value && item.model !== feedModel.value) feedModel.set(null);
      feed.reload();
    } });
  const promptBox = fieldBox(prompt, { attach: pick });
  const qualityWrap = el('div', { class: 'chip-wrap' }, chipQuality, qualityMenu);
  const form = el('form', { class: 'composer', id: 'video-composer', hidden: !!ctx.hint }, sourceBox, photoContext, promptBox.box, promptBox.error,
    el('div', { class: 'composer-bar composer-compact' }, el('div', { class: 'composer-opts' }, mcp.control, mcp.operations, modelPick, chipSeconds,
      qualityWrap, chipSmooth, mcp.fields), go));
  const nativeHint = ctx.hint?.('hint-bar');
  const root = el('div', { class: 'video' }, head, feedBox, error, mcp.output, nativeHint || form,
    selection.bar);
  view.append(root);
  const draft = sectionDraft('video', prompt);
  if (prompt.value) autosize();

  let focusId = null;           // запись из «В работе», которую ещё ждёт лента
  const feed = createFeed(feedBox, {
    key: (item) => item.id,
    render: card,
    quiet: ['elapsed', 'progress', 'detail', 'chain'],      // ход, слова и время — таймер tick; цепочка — не в карточке
    load: async (last) => {
      const { items } = await api('GET', `/api/videos?limit=${PAGE}${modelQuery()}${pageQuery(last)}`);
      if (alive) for (const item of items) if (item.mcp_job_id) feedModel.add(item.model);
      return items;
    },
    empty: ctx.hint ? tr("Здесь появятся ваши ролики.") : tr("Здесь появятся ваши ролики. Выберите фото внизу и нажмите «Оживить»."),
    head: tableHead(['', tr("Промпт"), tr("Ролик"), 'Seed', tr("Время"), '']),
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

  /** Новые ролики: модель другая, чем у отбора, — отбор снимается, лента заново (true); иначе — в начало ленты. */
  function admit(list) {
    for (const item of list) feedModel.add(item.model);
    if (feedModel.value && list.some((item) => item.model !== feedModel.value)) {
      feedModel.set(null);
      feed.reload();
      return true;
    }
    for (const item of list) feed.prepend(item);
    return false;
  }

  /* переход к записи из «В работе» (#/video?id=…): готовый — просмотр, иначе — его карточка в ленте;
   * ?id из адреса убирается: повторное «Открыть» снова сменит адрес */
  function focusCard() {
    const node = focusId && feedBox.querySelector(`.video-card[data-id="${CSS.escape(focusId)}"]`);
    if (!node) return;
    focusId = null;
    for (const old of feedBox.querySelectorAll('.jobs-focus')) old.classList.remove('jobs-focus');
    node.classList.add('jobs-focus');
    node.scrollIntoView({ block: 'center' });
  }

  /** ?id адреса — при сборке и при переходе внутри раздела (update): прочее состояние не трогает. */
  function follow(wanted) {
    if (!wanted) return;
    history.replaceState(history.state, '', '#/video');
    api('GET', `/api/videos/${encodeURIComponent(wanted)}`).then((item) => {
      if (!alive) return;
      if (item.state === 'done' && item.media_id) {
        const shown = root.querySelector('#video-viewer');
        if (shown) shown.close();                       // просмотр один: прежний уступает
        openViewer(item);
      } else {
        focusId = item.id;
        if (feedModel.value && item.model !== feedModel.value) {
          feedModel.set(null);
          feed.reload();                                // карточку найдёт onChange первой страницы
        } else focusCard();
      }
    }, (err) => { if (alive) error.textContent = words(err); });
  }
  follow(ctx.query.get('id'));

  /* чип качества: в чипе — «576p», полные слова — в меню, в title и aria-label */
  function paintQuality() {
    const qualityLabel = (value) => {
      const label = QUALITIES.find(([v]) => v === value)[1];
      return nativeQuality() ? tr("Как у модели") : label;
    };
    qualityName.textContent = nativeQuality() ? tr("Как у модели") : RESOLUTION[quality];
    const named = tr("Качество: {0}", qualityLabel(quality));
    chipQuality.setAttribute('aria-label', named);
    chipQuality.title = named;
    for (const b of qualityMenu.children) {
      b.setAttribute('aria-checked', String(b.dataset.value === quality));
      b.textContent = qualityLabel(b.dataset.value);
    }
  }

  /* фото-источник */
  function paintGo() {
    go.disabled = submitting || loadingSource || mcp.busy;
    labelGo(loadingSource ? tr("Перенос фото…") : mcp.tool === 'video_estimate' ? tr("Оценить") : tr("Оживить"));
  }

  function setSource(next) {
    sourceVersion += 1;
    loadingSource = false;
    paintGo();
    error.textContent = '';
    if (source && source.file) URL.revokeObjectURL(source.url);
    source = next;
    if (source) sources.set('source', source);
    else sources.delete('source');
    photoPrompt.value = source?.photoPrompt || '';
    photoContext.hidden = pick.hidden || !photoPrompt.value;
    photoContext.open = false;
    paintPromptHint();
    pick.classList.toggle('on', !!source);
    sourceBox.hidden = !source || pick.hidden;
    chosen.hidden = !source;
    if (source) {
      sourceImg.src = source.url;
      sourceName.textContent = source.file ? tr("Фото с устройства") : tr("Фото из ленты");
    } else sourceImg.removeAttribute('src');
  }

  function paintPromptHint() {
    prompt.placeholder = photoPrompt.value.trim() ? tr("Опишите движение в кадре; описание фото уже добавлено") : MOTION_HINT;
    const n = videoText(photoPrompt.value.trim(), prompt.value.trim()).length;
    photoCount.textContent = tr("{0} / {1} знаков вместе с движением", n, PROMPT_MAX);
    photoCount.classList.toggle('error', n > PROMPT_MAX);
  }

  /** Перенос читает только свою запись через обычный API; тексты остаются в памяти страницы,
   * URL содержит лишь id. Ошибка и смена источника не оставляют прежнее фото для отправки. */
  async function transfer(query) {
    const photoId = query.get('photo');
    const mediaId = query.get('source');
    if (!photoId && !mediaId) return;
    history.replaceState(history.state, '', '#/video');
    setSource(null);
    if (!photoId) {
      setSource({ mediaId, url: media(mediaId, '?thumb=1') });
      return;
    }
    loadingSource = true;
    paintGo();
    const version = sourceVersion;
    try {
      const item = await api('GET', `/api/images/${encodeURIComponent(photoId)}`);
      if (!alive || version !== sourceVersion) return;
      if (item.state !== 'done' || !item.media_id) throw new Error(tr("Фото ещё не готово для видео"));
      setSource({ mediaId: item.media_id, url: media(item.media_id, '?thumb=1'), photoPrompt: item.prompt });
    } catch (err) {
      if (alive && version === sourceVersion) error.textContent = err.code === 'gone' ? tr("Фото удалено или недоступно") : words(err);
    } finally {
      if (alive && version === sourceVersion) {
        loadingSource = false;
        paintGo();
      }
    }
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
  }

  function forget(id) {
    const entry = running.get(id);
    if (entry) clearTimeout(entry.timer);
    running.delete(id);
  }

  /* Одна цепочка опросов на ролик (как в photo.js): ответ опроса, ушедшего до «Отменить» или удаления,
   * устарел — он выбрасывается; запись сменилась (отмена кончила ролик) — цепочка не продолжается. */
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
      item = await api('GET', `/api/videos/${id}`);
    } catch (err) {
      if (alive && err.code === 'gone' && running.get(id) === entry) {
        forget(id);
        feed.remove(id);
        return;
      }
    } finally {
      entry.inflight = false;
    }
    if (!alive || running.get(id) !== entry) return;
    if (item && !entry.again) {
      if (item.id !== id) {
        forget(id);
        feed.reload();
        return;
      }
      feed.update(item);
      watch(item);
    }
    if (running.get(id) === entry) entry.timer = setTimeout(() => poll(id), entry.again ? 0 : POLL_MS);
  }

  function busyText(entry) {
    const item = entry.item;
    const spent = clock((item.elapsed ?? 0) + (Date.now() - entry.at) / 1000);
    if (item.transfer) return `${transferText(item.transfer)} · ${spent}`;
    return item.state === 'in_progress' && item.progress != null ? `${item.progress}% · ${spent}` : spent;
  }

  function clipParams(item) {
    if (item.mcp_job_id) return [item.model && modelLabel(item.model), item.mcp_server,
      item.seconds != null && tr("{0} с", item.seconds), item.size || RESOLUTION[item.quality] || item.quality].filter(Boolean).join(' · ');
    return [modelLabel(item.model || ''), tr("{0} с", item.seconds),
      item.quality === 'native' ? tr("Как у модели") : RESOLUTION[item.quality] || item.quality,
      item.quality === 'native' ? '' : item.smooth ? tr("32 к/с") : tr("16 к/с")].filter(Boolean).join(' · ');
  }

  function seedText(item) {
    return item.seed !== null && item.seed !== undefined ? `seed ${item.seed}` : '';
  }

  function metaText(item) {
    return [clipParams(item), SOURCES[item.prompt_source], seedText(item)].filter(Boolean).join(' · ');
  }

  function posterOf(item) {
    return item.source_media_id ? media(item.source_media_id, '?thumb=1') : null;
  }

  function still(item) {
    const src = posterOf(item);
    return src ? el('img', { src, alt: '', loading: 'lazy', decoding: 'async' }) : null;
  }

  function failText(item) {
    return item.state === 'failed' ? cap(serverMessage(item.detail)) || tr("Ролик не получился") : cap(serverMessage(item.detail)) || tr("Отменено");
  }

  /** Ход идущего ролика или итог неудачного — поверх постера. */
  function overlay(item) {
    const over = el('div', { class: 'video-over' });
    if (RUNNING.has(item.state)) {
      over.append(el('span', { class: 'ring', 'aria-hidden': 'true' }),
        el('p', { class: 'video-state' }, withCard(cap(serverMessage(item.detail)) || tr("В очереди"), item.card)));
      if (item.progress != null) {
        const bar = el('span');
        bar.style.width = `${item.progress}%`;
        over.append(el('div', { class: 'video-bar', role: 'progressbar', 'aria-label': tr("Ход ролика"),
          'aria-valuemin': '0', 'aria-valuemax': '100', 'aria-valuenow': String(item.progress) }, bar));
      }
      over.append(el('b', { class: 'card-time' }, busyText(running.get(item.id))));
    } else over.append(el('p', { class: item.state === 'failed' ? 'video-fail' : '' }, failText(item)));
    return over;
  }

  /** Постер ролика со значком, нажатие — просмотр. */
  function openButton(item, ...inside) {
    const open = el('button', { type: 'button', class: 'video-open', 'aria-label': tr("Открыть ролик") }, still(item),
      el('span', { class: 'video-play', 'aria-hidden': 'true' }, icon(item.media_id ? 'play' : 'video')), ...inside);
    open.addEventListener('click', (event) => openDetails(item, event.currentTarget));
    return open;
  }

  function openDetails(item, opener) {
    if (item.state === 'done' && item.media_id) return openViewer(item, null, opener);
    const dialog = openDialog(root, { id: 'video-viewer', title: tr("Просмотр ролика"), cancelText: tr("Закрыть"),
      body: [el('p', {}, failText(item)), el('p', { class: 'muted' }, metaText(item)), el('p', { class: 'viewer-prompt' }, item.prompt)],
      actions: [repeatButton(item, 'btn btn-sm act-repeat', () => dialog.close())] });
    return dialog;
  }

  function cancelButton(item, cls) {
    return button(tr("Отменить"), { class: `${cls} card-cancel` }, (event) => cancel(item, event.currentTarget));
  }

  function deleteButton(item, cls) {
    return button(tr("Удалить"), { class: `${cls} card-delete` }, () => remove(item).catch((err) => { error.textContent = words(err); }));
  }

  /* «Повторить» и «Ещё варианты»: тот же кадр, промпт, длительность и качество, seed — новый у каждого
   * (POST /api/videos/<id>/repeat). Новые ролики — в начало ленты; отказ после первого — словами. */
  async function repeat(item, count, control, after = () => {}, frame = null) {
    if (item.sequence_seconds && !window.confirm(tr("Собрать ролик {0} с из {1} последовательных генераций?",
      item.seconds, Math.ceil(item.seconds/5)*count))) return;
    control.disabled = true;
    error.textContent = '';
    try {
      const body = frame ? { count, source: await mcp.fileInput(frame) } : { count };
      const out = await api('POST', `/api/videos/${encodeURIComponent(item.id)}/repeat`, body);
      kick();
      if (!alive) return;
      admit(out.items);
      if (serverMessage(out.message)) error.textContent = tr("Сделано {0} из {1}: {2}", out.items.length, count, serverMessage(out.message));
      after();
    } catch (err) {
      if (alive) error.textContent = words(err);
      throw err;
    } finally {
      control.disabled = false;
    }
  }

  function repeatButton(item, cls, after) {
    return button(tr("Повторить"), { class: `${cls} card-repeat`, title: tr("Тот же кадр, промпт и параметры, новый seed") },
      (event) => {
        if (item.mcp_job_id && !item.source_media_id) chooseVariants(item, after, true);
        else repeat(item, 1, event.currentTarget, after).catch(() => {});
      });
  }

  function variantsButton(item, cls, after) {
    return button(tr("Ещё варианты"), { class: `${cls} card-variants` }, () => chooseVariants(item, after));
  }

  function chooseVariants(item, after = () => {}, single = false) {
    const count = el('select', { id: 'video-variants-count', 'aria-label': tr("Сколько вариантов") },
      ...[2, 3, 4].map((n) => el('option', { value: String(n) }, String(n))));
    const frame = item.mcp_job_id && !item.source_media_id
      ? el('input', { type: 'file', id: 'video-repeat-source', accept: ACCEPT }) : null;
    const fail = el('p', { class: 'error', 'aria-live': 'polite' });
    const go = button(single ? tr("Повторить") : tr("Сделать"), { class: 'btn btn-accent', id: 'video-variants-go', disabled: !!frame });
    const dialog = openDialog(root, { id: 'video-variants-dialog', title: single ? tr("Повторить") : tr("Ещё варианты"),
      body: [frame ? el('label', {}, tr("Для повтора выберите исходное фото"), frame)
        : el('p', {}, tr("Тот же кадр, промпт, длительность и качество; seed у каждого ролика — новый.")),
      single ? null : el('label', {}, tr("Роликов: "), count), fail], actions: [go], guard: () => !dialog.dataset.busy });
    frame?.addEventListener('change', () => { go.disabled = !frame.files.length || !!dialog.dataset.busy; });
    go.addEventListener('click', () => {
      if (frame && !frame.files.length) return;
      fail.textContent = '';
      dialog.dataset.busy = '1';
      if (frame) frame.disabled = true;
      count.disabled = true;
      repeat(item, single ? 1 : Number(count.value), go, () => {
        dialog.close();
        after();
      }, frame?.files[0]).catch((err) => { fail.textContent = words(err); }).finally(() => {
        delete dialog.dataset.busy;
        if (frame) frame.disabled = false;
        count.disabled = false;
      });
    });
  }

  /** «В поле»: кадр (тем же файлом истории), описание фото и движение, модель, длительность, качество и «плавно»
   * ролика — в поле и чипы; свой непустой промпт заменяется после вопроса. Ничего не хранится. */
  function toField(item, viewer, fail) {
    const parts = /^Описание исходного фото:\n([\s\S]*)\n\nДвижение в видео:\n([\s\S]*)$/.exec(item.prompt || '');
    const motion = parts ? parts[2] : item.prompt || '';
    const apply = () => {
      if (item.mcp_job_id && !mcp.selectSource(`${item.mcp_server_id}:${item.mcp_tool}`, item.model, item.mcp_arguments)) {
        fail.textContent = tr("Инструмент MCP недоступен");
        return;
      }
      if (!item.mcp_job_id) mcp.useNative();
      viewer.close();
      const same = [...modelPick.options].filter((o) => o.value.split(':').slice(1).join(':') === item.model);
      if (same.length) modelPick.value = (same.find((o) => o.value === modelPick.value) || same[0]).value;
      if (QUALITIES.some(([value]) => value === item.quality)) quality = item.quality;
      if (item.smooth != null) smooth = item.smooth;
      chipSmooth.setAttribute('aria-pressed', String(smooth));
      if (item.seconds != null) {
        sequence.value = !item.mcp_job_id && item.seconds > 30 ? String(item.seconds) : '';
        seconds.value = sequence.value ? '5' : String(item.seconds);
      }
      setSource(item.source_media_id ? { mediaId: item.source_media_id, url: media(item.source_media_id, '?thumb=1'),
        photoPrompt: parts ? parts[1] : '' } : null);
      prompt.value = motion;
      autosize();
      paintPromptHint();
      paintModel();
      prompt.focus();
    };
    const own = prompt.value.trim();
    if (!own || own === motion.trim()) {
      apply();
      return;
    }
    const replace = button(tr("Заменить"), { class: 'btn btn-accent', id: 'video-field-replace' });
    const ask = openDialog(root, { id: 'video-field-dialog', title: tr("Заменить промпт?"),
      body: [el('p', { class: 'muted small' }, tr("В поле уже есть промпт — промпт ролика встанет вместо него."))],
      actions: [replace] });
    replace.addEventListener('click', () => {
      ask.close();
      apply();
    });
  }

  /** Миниатюра шага-картинки в цепочке ролика — эта картинка в «Фото» (#/photo?id=…). */
  function openStep(id) {
    ctx.navigate(`photo?id=${encodeURIComponent(id)}`);
  }

  /** «Промпты»: цепочки в записи ленты нет — она из GET /api/videos/<id>. */
  function chainButton(item) {
    return button(tr("Промпты"), { class: 'btn btn-sm card-chain' }, async (event) => {
      const b = event.currentTarget;
      b.disabled = true;
      try {
        const full = await api('GET', `/api/videos/${encodeURIComponent(item.id)}`);
        if (alive) openDialog(root, { id: 'chain-dialog', title: tr("Как получен ролик"), cancelText: tr("Закрыть"),
          body: [chainList(full.chain, { current: null, onOpen: openStep })] });
      } catch (err) {
        error.textContent = words(err);
      } finally {
        b.disabled = false;
      }
    });
  }

  /* плееры «Превью» дальше трёх экранов от видимой части ленты отдают ролик: `src` снят, `load()` освобождает буфер
   * и декодер — число живых роликов не растёт с длиной истории; у края ленты `src` возвращается. Играющий не трогаем;
   * карточка, заменённая опросом или сменой вида, из наблюдения уходит */
  const players = new IntersectionObserver((changes) => {
    for (const { target, isIntersecting } of changes) {
      if (!target.isConnected) players.unobserve(target);
      else if (isIntersecting) {
        if (!target.hasAttribute('src')) target.src = target.dataset.src;
      } else if (target.hasAttribute('src') && target.paused) {
        target.removeAttribute('src');
        target.load();
      }
    }
  }, { root: feedBox, rootMargin: '300% 0px' });

  /** Вид «Превью»: плеер или ход ролика, под ним — итог, параметры, промпт и действия. */
  function previewCard(item, node) {
    const acts = el('div', { class: 'video-acts' });
    const body = el('div', { class: 'video-body' });
    if (item.state === 'done' && item.media_id) {
      // кадр-исходник уже есть постером: без него Range-запросов к шаре по каждому ролику ленты нет до нажатия
      const poster = posterOf(item);
      const player = el('video', { class: 'video-player', controls: true, playsinline: true, preload: poster ? 'none' : 'metadata',
        poster, src: media(item.media_id), 'data-src': media(item.media_id) });
      players.observe(player);
      node.append(player);
      body.append(el('p', { class: 'video-line' }, [cap(serverMessage(item.detail)) || tr("Готово"),
        item.elapsed != null && clock(item.elapsed)].filter(Boolean).join(' · ')));
      acts.append(...[button(tr("Открыть"), { class: 'btn btn-sm card-viewer' }, (event) => openViewer(item, null, event.currentTarget)),
        button(tr("Скачать"), { class: 'btn btn-sm card-download' }, () => saveMedia(item.media_id, root)),
        variantsButton(item, 'btn btn-sm'),
        button(tr("Удалить"), { class: 'btn btn-sm btn-danger card-delete' }, () => confirmDelete(item))].filter(Boolean));
    } else if (RUNNING.has(item.state)) {
      acts.append(cancelButton(item, 'btn btn-sm'));
      node.append(el('div', { class: 'video-stage' }, still(item), overlay(item)));
    } else {
      acts.append(button(tr("Открыть"), { class: 'btn btn-sm card-viewer' }, (event) => openDetails(item, event.currentTarget)),
        deleteButton(item, 'btn btn-sm btn-danger'));
      node.append(el('div', { class: 'video-stage' }, still(item), overlay(item)));
    }
    body.append(el('p', { class: 'video-meta' }, metaText(item)));
    if (item.prompt) body.append(el('p', { class: 'video-prompt', title: item.prompt }, item.prompt));
    if (item.steps > 1) acts.prepend(chainButton(item));
    body.append(acts);
    node.append(body);
    return node;
  }

  /** Вид «Плитка»: только кадр; действия идущего и неудачного — ссылками поверх. */
  function tileCard(item, node) {
    if (item.state === 'done' && item.media_id) {
      node.append(openButton(item, item.seconds != null ? el('span', { class: 'card-cap' }, tr("{0} с", item.seconds)) : null));
      return node;
    }
    const over = overlay(item);
    const actions = RUNNING.has(item.state) ? [cancelButton(item, 'btn-link')]
      : [button(tr("Открыть"), { class: 'btn-link card-viewer' }, (event) => openDetails(item, event.currentTarget)),
        deleteButton(item, 'btn-link')];
    over.append(...actions.filter(Boolean));
    node.append(el('div', { class: 'video-stage' }, still(item), over));
    return node;
  }

  /** Вид «Таблица»: постер, промпт, параметры, seed, время или ход и действия. */
  function row(item, node) {
    const done = item.state === 'done' && item.media_id;
    const busy = RUNNING.has(item.state);
    const when = done ? el('span', {}, [timeOf(item.created), item.elapsed != null && clock(item.elapsed)].filter(Boolean).join(' · '))
      : busy ? el('b', { class: 'card-time', title: cap(serverMessage(item.detail)) }, busyText(running.get(item.id)))
        : el('span', { class: item.state === 'failed' ? 'error' : 'muted' }, failText(item));
    const save = el('button', { type: 'button', class: 'icon-btn card-download', 'aria-label': tr("Скачать"), title: tr("Скачать") },
      icon('save'));
    save.addEventListener('click', () => saveMedia(item.media_id, root));
    const opener = busy ? null : openButton(item);
    if (opener) openFeedRow(node, opener);
    node.append(opener || el('span', { class: 'row-thumb' }, still(item), el('span', { class: 'ring', 'aria-hidden': 'true' })),
    el('p', { class: 'cell-prompt', title: item.prompt || '' }, item.prompt || SOURCES[item.prompt_source] || ''),
    el('span', { class: 'cell-meta' }, el('span', {}, clipParams(item)), el('span', {}, seedText(item)),
      el('span', { class: 'cell-when' }, when)),
    el('span', { class: 'cell-act' }, done ? save : busy ? cancelButton(item, 'btn-link') : deleteButton(item, 'btn-link')));
    return node;
  }

  function card(item) {
    watch(item);
    const node = el('article', { class: 'card video-card', 'data-id': item.id, 'data-state': item.state });
    if (layout.value === 'table') return selection.decorate(row(item, node), item);
    return selection.decorate(layout.value === 'tiles' ? tileCard(item, node) : previewCard(item, node), item);
  }

  /* просмотр ролика (плитка и таблица): плеер, параметры, цепочка, «Скачать», «Удалить» */
  function openViewer(item, gallery = null, opener = document.activeElement) {
    for (const player of feedBox.querySelectorAll('video')) player.pause();
    const close = el('button', { type: 'button', class: 'icon-btn viewer-close', 'aria-label': tr("Закрыть"), title: tr("Закрыть") },
      icon('x'));
    const player = el('video', { class: 'viewer-video', controls: true, autoplay: true, playsinline: true, preload: 'metadata',
      poster: posterOf(item), src: media(item.media_id) });
    const dialog = el('dialog', { id: 'video-viewer', class: 'viewer', 'aria-label': tr("Просмотр ролика") });
    const act = (text, cls, fn) => button(text, { class: `btn btn-sm ${cls}` }, fn);
    const missing = el('p', { class: 'error small', 'aria-live': 'polite' });
    const details = api('GET', `/api/videos/${encodeURIComponent(item.id)}`);
    let chain = el('ol', { class: 'viewer-chain' });
    dialog.append(el('div', { class: 'viewer-top' }, close), el('div', { class: 'viewer-stage' }, player),
      el('div', { class: 'viewer-bar' }, el('p', { class: 'viewer-meta' }, metaText(item)), chain, missing,
        el('div', { class: 'viewer-actions' }, act(tr("Скачать"), 'act-download', () => saveMedia(item.media_id, root)),
          // ссылка «Поделиться» на ролик (chat_shares.ITEMS): ролик, промпт и модель
          act(tr("Поделиться"), 'act-share', () => shareDialog(dialog, `/api/videos/${encodeURIComponent(item.id)}/share`,
            tr("Ролик"), api, { kind: 'videos' })),
          repeatButton(item, 'btn btn-sm act-repeat', () => dialog.close()),
          variantsButton(item, 'btn btn-sm act-variants', () => dialog.close()),
          ctx.hint && !item.mcp_job_id ? null : act(tr("В поле"), 'act-to-field', async () => {
            try {
              const full = item.mcp_job_id ? await details : item;
              if (dialog.open) toField(full, dialog, missing);
            } catch (err) {
              if (dialog.open) missing.textContent = words(err);
            }
          }),
          act(tr("Удалить"), 'btn-danger act-delete', () => confirmDelete(item, dialog)))));
    close.addEventListener('click', () => dialog.close());
    dialog.addEventListener('close', () => {
      player.pause();
      dialog.remove();
    });
    details.then((full) => {
      if (!dialog.open) return;
      const next = chainList(full.chain, { current: null, onOpen: (id) => {
        dialog.close();
        openStep(id);
      } });
      chain.replaceWith(next);
      chain = next;
    }, (err) => { missing.textContent = err.code === 'gone' ? tr("Ролик удалён") : words(err); });
    root.append(dialog);
    dialog.showModal();
    viewerNavigation(dialog, { item, items: feed.items(), section: 'videos', open: openViewer,
      done: feedBox.dataset.feed === 'end', opener, gallery, query: modelQuery() });
    return dialog;
  }

  api('GET', '/api/sections').then(({ sections }) => {
    const section = sections.find((s) => s.id === 'video');
    const options = apiModelOptions(section.links, ({ connection: c, model_labels, video_options }, m) =>
      el('option', { value: `${c.id}:${m}`, 'data-native': String(!!video_options?.[m]?.native),
        'data-seconds': video_options?.[m]?.fixed_seconds ?? '' }, model_labels?.[m] || modelLabel(m)));
    modelPick.replaceChildren(...options);
    if (section.default) modelPick.value = `${section.default.connection_id}:${section.default.model}`;
    mcp.bindApiSelect(modelPick);
    paintModel();
  }, () => {});

  // ход, слова и время идущего — на месте: опрос карточку с ними не пересоздаёт (quiet ленты)
  const tick = setInterval(() => {
    for (const [id, entry] of running) {
      const card = feedBox.querySelector(`.video-card[data-id="${id}"]`);
      if (!card) continue;
      const { item } = entry;
      const time = card.querySelector('.card-time');
      if (time) {
        time.textContent = busyText(entry);
        if (time.closest('.cell-when')) {
          time.title = cap(serverMessage(item.detail));
          if (item.mcp_job_id) time.textContent = [time.title, time.textContent].filter(Boolean).join(' · ');
        }
      }
      const state = card.querySelector('.video-state');
      if (state) state.textContent = item.transfer ? transferText(item.transfer) :
        withCard(cap(serverMessage(item.detail)) || tr("В очереди"), item.card);
      const bar = card.querySelector('.video-bar');
      if (bar && item.progress != null) {
        bar.setAttribute('aria-valuenow', String(item.progress));
        bar.firstElementChild.style.width = `${item.progress}%`;
      }
    }
  }, 1000);

  async function cancel(item, control) {
    control.disabled = true;
    error.textContent = '';
    try {
      const out = await api('POST', `/api/videos/${item.id}/cancel`);
      if (!alive) return;
      const entry = running.get(item.id);
      if (entry && entry.inflight) entry.again = true;      // опрос в пути ушёл до отмены — его ответ устарел
      feed.update(out);
      watch(out);
    } catch (err) {
      error.textContent = words(err);
      control.disabled = false;
    }
  }

  async function remove(item, dialogs = []) {
    try {
      await api('DELETE', `/api/videos/${item.id}`);
    } catch (err) {
      if (err.code !== 'gone') throw err;
    }
    for (const d of dialogs) if (d) d.close();
    forget(item.id);
    feed.remove(item.id);
  }

  function confirmDelete(item, viewer = null) {
    const fail = el('p', { class: 'error' });
    const confirm = button(tr("Удалить"), { class: 'btn btn-danger solid', id: 'video-delete-confirm' });
    const dialog = openDialog(root, { id: 'video-delete-dialog', title: tr("Удалить ролик?"),
      body: [el('p', {}, RUNNING.has(item.state)
        ? tr("Генерация остановится. Запись уйдёт в корзину на 14 дней и вернётся со статусом «Отменено».")
        : tr("Ролик уйдёт в корзину на 14 дней вместе с файлом — оттуда его можно вернуть.")), fail], actions: [confirm] });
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

  /* ролик */
  function compose() {
    const needSource = !mcp.tool || mcp.hasFile('artifact_id');
    if (needSource && !source) throw new Error(tr("Выберите фото для ролика"));
    const sec = seconds.value.trim();
    const [low, high] = secondsRange();
    if ((!mcp.tool || mcp.has('seconds')) && (!/^\d+$/.test(sec) || Number(sec) < low || Number(sec) > high)) {
      throw new Error(tr("Длительность — целое число секунд от {0} до {1}", low, high));
    }
    if (needSource && source?.file?.size > PHOTO_MAX) throw new Error(tr("Фото больше 20 МиБ"));
    const text = videoText(needSource ? photoPrompt.value.trim() : '', prompt.value.trim());
    if (text.length > PROMPT_MAX) {
      photoContext.open = true;                     // свёрнутое поле резать наугад нельзя: раскрыть со счётчиком
      photoPrompt.focus();
      throw new Error(tr("Описание фото и движение вместе — до 4000 знаков. Сократите описание исходного фото."));
    }
    if (!mcp.tool && sequence.value && !sequence.checkValidity()) throw new Error(tr("Укажите длину серии от 6 до 600 секунд"));
    const [connId, ...model] = modelPick.value.split(':');
    return { prompt: text, seconds: Number(sec), quality: nativeQuality() ? 'native' : quality, smooth: !nativeQuality() && smooth,
      ...(!mcp.tool && connId ? { connection_id: connId, model: model.join(':') } : {}) };
  }

  async function submit() {
    if (submitting || loadingSource || mcp.busy) return;
    error.textContent = '';
    let values;
    try {
      values = compose();
    } catch (err) {
      error.textContent = words(err);
      return;
    }
    submitting = true;
    paintGo();
    const value = prompt.value;
    const submitted = source;
    try {
      if (mcp.tool) {
        if (await mcp.run({ ...values, prompt: values.prompt || undefined }, { files: { artifact_id: source?.file || source } })) {
          draft.sent(value);
          if (sources.get('source') === submitted) sources.delete('source');
        }
        return;
      }
      const body = new FormData();
      if (source.file) body.append('image', source.file, source.file.name);
      else body.append('source_media_id', source.mediaId);
      if (sequence.value) {
        const total = Number(sequence.value);
        if (!window.confirm(tr("Собрать ролик {0} с из {1} последовательных генераций?", total, Math.ceil(total/5)))) return;
        body.append('sequence_seconds', String(total));
      }
      if (orientation.value !== 'source') body.append('orientation', orientation.value);
      if (refineMotion.checked) body.append('refine_motion', 'true');
      for (const [key, value] of Object.entries(values)) body.append(key, String(value));
      const out = await api('POST', '/api/videos', body);
      sequence.value = '';
      draft.sent(value);                            // отправленный промпт черновиком не возвращается
      if (sources.get('source') === submitted) sources.delete('source');
      kick();
      if (alive) admit([out]);
    } catch (err) {
      error.textContent = words(err);
    } finally {
      submitting = false;
      paintGo();
    }
  }

  function autosize() {
    fitText(prompt);
  }

  /* события (меню качества закрывает себя само: menu.js) */
  chipSmooth.addEventListener('click', () => {
    smooth = !smooth;
    chipSmooth.setAttribute('aria-pressed', String(smooth));
  });
  function attachSource(f) {
    if (!f) return;
    if (!f.size || !ACCEPT.split(',').includes(f.type)) {
      error.textContent = tr("Выберите фото PNG, JPEG или WebP");
      return;
    }
    setSource({ file: f, url: URL.createObjectURL(f) });
  }
  file.addEventListener('change', () => {
    const selected = file.files[0];
    file.value = '';
    attachSource(selected);
  });
  const unbindImagePaste = imagePaste(file, attachSource);
  dropFiles(root, ([selected]) => attachSource(selected), () => !form.hidden && !pick.hidden && !file.disabled);
  sourceClear.addEventListener('click', () => {
    setSource(null);
  });
  prompt.addEventListener('input', autosize);
  prompt.addEventListener('input', paintPromptHint);
  photoPrompt.addEventListener('input', () => {
    if (source) {
      source.photoPrompt = photoPrompt.value;
      sources.set('source', source);
    }
    paintPromptHint();
  });
  photoDrop.addEventListener('click', () => {
    photoPrompt.value = '';
    photoContext.hidden = true;
    photoPrompt.dispatchEvent(new Event('input'));
    prompt.focus();
  });
  enterSends(prompt, () => form.requestSubmit());
  form.addEventListener('submit', (event) => {
    event.preventDefault();
    submit();
  });

  paintQuality();
  const pending = sources.get('source');
  if (ctx.file) attachSource(ctx.file);
  else if (pending?.file) attachSource(pending.file);
  else setSource(pending || null);
  transfer(ctx.query);

  return {
    clearSource() { setSource(null); },
    follow,
    transfer,
    destroy() {
      draft.save();
      alive = false;
      unbindImagePaste();
      mcp.destroy();
      sourceVersion += 1;
      selection.destroy();
      players.disconnect();
      clearInterval(tick);
      for (const entry of running.values()) clearTimeout(entry.timer);
      running.clear();
      if (source && source.file) URL.revokeObjectURL(source.url);
    },
  };
}

export function mount(view, ctx) {
  screen = build(view, ctx);
}

/** Переход внутри открытого раздела (#/video?id=…): только ?id — промпт, фото-источник и выделение целы. */
export function update(ctx) {
  if (screen) {
    screen.follow(ctx.query.get('id'));
    screen.transfer(ctx.query);
  }
}

export function unmount() {
  if (screen) screen.destroy();
  screen = null;
}
