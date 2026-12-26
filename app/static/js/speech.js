import { message as serverMessage, tr } from './i18n.js';
/* Раздел «Аудио» (#/speech): лента отдельных озвучек и окно записи с текстом, плеером и действиями.
 * Внизу — поле текста (до LONG_MAX знаков: длиннее записи — несколько озвучек, «n / 200 000 · будет N частей»;
 * правка записи — до предела записи PART_MAX; сверх — отказ словами; field.js: «очистить», микрофон)
 * и строка под ним: «модель» (отмеченные модели раздела), «голос», «язык» (Qwen3-TTS и F5-TTS шлюза: #chip-language),
 * счётчик и «Озвучить» справа; у шлюза srvllm — свои голоса по образцу (их заводят в настройках раздела «Аудио»),
 * у внешнего сервиса — имя голоса с подсказками; у инструмента MCP с перечнем голосов (`enum` поля voice) — его
 * голоса группой «имя сервера» рядом с личными.
 * Озвучка — POST /api/speeches, задание на сервере (очередь пользователя: «в очереди · N»); идущие
 * опрашиваются раз в POLL_MS, готовые части идущей можно слушать до склейки (#sp-live).
 * Страницы по PAGE с «Показать ещё» (createPicker, feed.js),
 * выбор по номеру. Раздел без модели (ctx.hint): озвучки слушаются, скачиваются и удаляются, вместо
 * поля текста — подсказка. #/speech?id=<id> («Открыть» в «В работе», jobs.js) выбирает озвучку;
 * принятая озвучка зовёт jobs.kick(). Текст сервера — только textContent. */
import { api } from './api.js';
import { dropFiles } from './chat-drop.js';
import { icon } from './icons.js';
import { NAMES } from './sections-meta.js';
import { busyBlock, createPicker, keep } from './feed.js';
import { composerAction, fieldBox } from './field.js';
import { sectionDraft } from './drafts.js';
import { kick } from './jobs.js';
import { mcpHeaders, protectedSourceTag, schemaLimits, sectionMcp } from './mcp-sections.js';
import { apiModelOptions, modelLabel, sourceOptions } from './models.js';
import { picker } from './picker.js';
import { saveFile, saveMedia } from './save.js';
import { createSelection } from './select.js';
import { shareDialog } from './chat-share.js';
import { speechFeed } from './speech-feed.js';
import { el, openDialog, plural, withCard, words } from './ui.js';
import { groupHeader } from './section-tabs.js';
import { editVoice, holdVoiceEditor } from './voice-editor.js';

const POLL_MS = 3000;
const PAGE = 60;
const LONG_MAX = 200000;                            // speeches.LONG_MAX
const PART_MAX = { srvllm: 2000, other: 4000 };     // speeches.TEXT_MAX, speeches.EXTERNAL_MAX
const RUNNING = new Set(['queued', 'working', 'cancelling']);
const SERVICE_VOICES = ['alloy', 'ash', 'coral', 'echo', 'fable', 'nova', 'onyx', 'sage', 'shimmer'];   // speeches.SERVICE_VOICES

let screen = null;

/** 200000 → «200 000». */
function grouped(n) {
  return String(n).replace(/\B(?=(\d{3})+(?!\d))/g, ' ');
}

// Сервер считает символы Unicode, включая эмодзи, по одному. Черновик до отправки остаётся на устройстве.
const characters = value => value.length - (value.match(/[\u{10000}-\u{10ffff}]/gu)?.length || 0);

/** Сколько записей даст текст: как speeches.split_text — абзацы, предложения, слова, соседние — вместе до limit. */
function partCount(text, limit) {
  let count = 0;
  let last = 0;
  const add = (size, sep) => {
    if (count && last + sep + size <= limit) last += sep + size;
    else {
      count += 1;
      last = size;
    }
  };
  for (const raw of text.split(/\n\s*\n/)) {
    const paragraph = raw.trim();
    const size = characters(paragraph);
    if (size <= limit) {
      if (paragraph) add(size, 2);
      continue;
    }
    for (const rawSentence of paragraph.split(/(?<=[.!?…])\s+|\n+/)) {
      const sentence = rawSentence.trim();
      const length = characters(sentence);
      if (length <= limit) {
        if (sentence) add(length, 1);
        continue;
      }
      for (const word of sentence.split(/\s+/)) {
        let remaining = characters(word);
        if (remaining > limit) {
          const whole = Math.floor((remaining - 1) / limit);
          count += whole;
          last = limit;
          remaining -= whole * limit;
        }
        if (remaining) add(remaining, 1);
      }
    }
  }
  return count;
}

function build(view, ctx) {
  let links = [];
  let voices = [];
  let editing = null;
  let sending = false;
  let needsVoice = false;
  let sampleId = '', serviceVoice, presetVoice;
  let viewer = null;
  let card = null;
  let alive = true;
  const records = createPicker({ url: '/api/speeches', size: PAGE, pollMs: POLL_MS, pollSelected: true,
    running: (i) => RUNNING.has(i.state), paint: paintList,
    changed: (a, b) => a.state !== b.state || a.detail !== b.detail || a.parts !== b.parts || a.finished !== b.finished,
    show() {
      paintList();
      paintView();
    },
    fail(err) { error.textContent = words(err); } });
  const { refresh } = records;
  let following = 0;
  async function openRecord(id, opener) {
    const mine = ++following;
    await records.select(id);
    if (!alive || mine !== following || records.current?.id !== id) return;
    clearViewer();
    feed.pause();
    const dialog = openDialog(root, { id: 'sp-viewer', title: tr("Озвучка"), cancelText: tr("Закрыть"),
      body: [el('div', { class: 'sp-view' }), el('p', { class: 'sp-view-error error', 'aria-live': 'polite' })] });
    viewer = dialog;
    dialog.addEventListener('close', () => {
      if (viewer !== dialog) return;
      closeViewer();
      opener?.focus({ preventScroll: true });
    });
    paintView();
  }

  const selection = createSelection({ section: 'speech', nouns: [tr("озвучку"), tr("озвучки"), tr("озвучек")],
    selectable: (item) => !RUNNING.has(item.state), failed: (item) => item.state === 'error' || item.state === 'cancelled',
    mediaOf: (item) => item.media_id, remove });
  const feed = speechFeed({
    selection,
    empty: ctx.hint ? tr("Здесь появятся ваши озвучки") : tr("Напишите или продиктуйте текст внизу и нажмите «Озвучить»."),
    status: (item) => RUNNING.has(item.state) ? withCard(serverMessage(item.detail), item.card)
      : item.state === 'error' ? tr("ошибка") : item.state === 'cancelled' ? tr("отменено") : '',
    pick: (id, opener) => { if (!selection.selecting) openRecord(id, opener); },
    more: () => records.more(),
  });
  const head = groupHeader(NAMES.speech, 'media-head', selection.tools,
    el('div', { class: 'head-tools' }, selection.button, feed.control));
  const error = el('p', { class: 'error speech-error', 'aria-live': 'polite' });

  // без maxlength: вставка длинного текста не режется молча — сверх TEXT_MAX счётчик красный, «Озвучить» закрыта словами
  const text = el('textarea', { id: 'speech-text', rows: '1', 'aria-label': tr("Текст для озвучки"),
    placeholder: tr("Текст, который нужно озвучить") });
  const count = el('span', { id: 'speech-count', class: 'muted small composer-count' }, `0 / ${grouped(LONG_MAX)}`);
  const over = el('p', { class: 'error small', id: 'speech-over', 'aria-live': 'polite', hidden: true });
  const modelPick = el('select', { id: 'chip-model', hidden: true });
  const mcpModelPick = el('select', { class: 'chip', id: 'chip-mcp-model', 'aria-label': tr("Модель") });
  // выборы — «как у Агентов» (picker.js): select остаётся под кнопкой и хранит значение; голос сервиса — поле в рамке чипа
  mcpModelPick.hidden = true;
  let voiceView = null;          // выбор голоса-образца: пересоздаётся вместе с select #chip-voice
  // язык озвучки шлюза (Qwen3-TTS, F5-TTS); названия языков — на самих языках
  const langPick = el('select', { class: 'chip', id: 'chip-language', 'aria-label': tr("Язык озвучки") },
    el('option', { value: 'ru' }, 'Русский'), el('option', { value: 'en' }, 'English'));
  const langView = picker(view, tr("Язык озвучки"), langPick);
  const voiceBox = el('span', { class: 'sp-voice' });
  const { button: go, setLabel: labelGo } = composerAction('speech-go', tr("Озвучить"), 'speech');
  const voiceLabel = tr("Добавить голос");
  const addVoice = el('button', { type: 'button', id: 'speech-add-voice', class: 'chip ctl-chip',
    title: voiceLabel, 'aria-label': voiceLabel, 'aria-describedby': 'speech-voice-hint', hidden: true },
    icon('plus', 'ico compact-icon'), el('span', { class: 'compact-label' }, voiceLabel));
  const hint = el('p', { id: 'speech-voice-hint', class: 'muted small sp-voice-hint', hidden: true });
  const editNote = el('p', { class: 'muted small', id: 'speech-edit-note', hidden: true }, tr("Изменение записи"));
  const { button: cancelEdit } = composerAction('speech-edit-cancel', tr("Отменить изменение"), 'x',
    { type: 'button', class: 'btn btn-sm', hidden: true });
  const textFile = el('input', { type: 'file', id: 'speech-file', class: 'sr', accept: '.txt,.md,text/plain,text/markdown',
    tabindex: '-1', 'aria-hidden': 'true' });
  const fileLabel = tr("Загрузить текст из TXT или Markdown");
  const attach = el('button', { type: 'button', class: 'icon-btn attach', id: 'speech-attach', title: fileLabel,
    'aria-label': fileLabel }, icon('clip'));
  const mcp = sectionMcp('speech', { native: !ctx.hint, fields: ['text', 'voice', 'model', 'engine', 'reference_text', 'language'],
    onChange: paintMcp, onBusy: paintBusy });
  mcp.bindMcpModel(mcpModelPick);
  const textBox = fieldBox(text, { fit: true, attach });
  const form = el('form', { class: 'composer', id: 'speech-composer', hidden: !!ctx.hint }, editNote, textBox.box, textFile, textBox.error, over, hint,
    el('div', { class: 'composer-bar composer-compact' }, el('div', { class: 'composer-opts' }, mcp.control, mcp.operations, modelPick, mcpModelPick,
      voiceBox, addVoice, langView.wrap, mcp.fields, count, cancelEdit), go));
  const nativeHint = ctx.hint?.('hint-bar');
  const root = el('div', { class: 'speech' }, head, feed.node, error, mcp.output, nativeHint || form, selection.bar);
  view.append(root);
  selection.attach({ root, head, feedBox: feed.node, feed: { items: () => records.items }, error });
  const draft = sectionDraft('speech', text);
  paintCount();

  /* модель и голос */
  function chosen() {
    const [connId, ...rest] = (modelPick.value || '').split(':');
    const link = links.find((l) => String(l.connection.id) === connId);
    const model = rest.join(':');
    return { connection_id: Number(connId), model, kind: link?.connection.kind ?? 'srvllm',
      presets: link?.preset_voices?.[model] };
  }

  function languageKey(value) {
    const lower = String(value).toLowerCase();
    if (lower === 'russian' || lower === 'русский') return 'ru';
    if (lower === 'english') return 'en';
    return lower;
  }

  function paintLanguage(useSample = false) {
    const schema = mcp.argument('language');
    const active = !!mcp.tool;
    langView.wrap.hidden = active ? !schema || (mcp.canClone() && !useSample) : chosen().kind !== 'srvllm';
    if (langView.wrap.hidden) return;
    const previous = languageKey(langPick.value);
    const declared = schemaLimits(schema)?.enum?.filter(value => typeof value === 'string' && !!value);
    const values = declared?.length ? declared : active && useSample ? ['Russian', 'English'] : ['ru', 'en'];
    const same = values.find(value => languageKey(value) === previous);
    langPick.replaceChildren(...values.map(value => {
      const code = languageKey(value);
      return el('option', { value }, code === 'ru' ? tr("Русский") : code === 'en' ? 'English' : value);
    }));
    langPick.value = same ?? (values.includes(schema?.default) ? schema.default : values[0]);
    langView.sync();
  }

  function paintVoice() {
    const { kind, presets } = chosen();
    const active = !!mcp.tool;
    const previous = voiceBox.querySelector('#chip-voice');
    if (previous?.dataset.preset) presetVoice = previous.value;
    else if (previous?.tagName === 'SELECT') sampleId = previous.value;
    if (previous?.tagName === 'INPUT') serviceVoice = previous.value;
    hint.hidden = true;
    const canClone = mcp.canClone();
    const namedModel = mcp.argument('model')?.['x-studio-named-voice-model'];
    const requiresSample = canClone && (mcp.requires('reference_artifact_id') || mcp.requires('reference_text')
      || (namedModel && mcpModelPick.value !== namedModel));
    const clone = canClone && !!voices.length;
    needsVoice = active ? requiresSample && !clone : kind === 'srvllm' && !voices.length;
    addVoice.hidden = !needsVoice;
    // голоса сервера MCP — перечень (`enum`) поля voice инструмента: группой «имя сервера» рядом с личными
    const schema = requiresSample ? null : mcp.argument('voice');
    const shared = Array.isArray(schema?.enum) ? schema.enum.filter((v) => typeof v === 'string' && v) : [];
    voiceBox.hidden = needsVoice || (active && !mcp.has('voice') && !clone);
    if (needsVoice) {
      voiceView?.unmount();
      voiceView = null;
      voiceBox.replaceChildren();
      hint.textContent = tr("Для озвучки этим источником запишите или загрузите образец голоса.");
      hint.hidden = false;
    } else if (!active && presets) {
      const pick = el('select', { class: 'chip', id: 'chip-voice', 'aria-label': tr("Голос"), 'data-preset': '1' },
        ...Object.entries(presets).map(([id, name]) => el('option', { value: id }, name)));
      if (Object.hasOwn(presets, presetVoice)) pick.value = presetVoice;
      voiceView?.unmount();
      voiceView = picker(view, tr("Голос"), pick);
      voiceBox.replaceChildren(voiceView.wrap);
    } else if (shared.length) {
      const mine = clone ? voices.map((v) => el('option', { value: v.id }, v.name)) : [];
      const pick = el('select', { class: 'chip', id: 'chip-voice', 'aria-label': tr("Голос") },
        ...(mine.length ? [el('optgroup', { label: tr("Мои голоса") }, ...mine)] : []),
        el('optgroup', { label: mcp.server || 'MCP' }, ...shared.map((v) => el('option', { value: v, 'data-mcp': '1' }, v))));
      const known = [...pick.options].find((o) => o.value === sampleId);
      pick.value = known ? sampleId : shared.includes(schema.default) ? schema.default : shared[0];
      const sampleHint = () => {
        hint.textContent = tr("Выбранный образец голоса будет отправлен на MCP-сервер.");
        hint.hidden = !!pick.selectedOptions[0]?.dataset.mcp;
        paintLanguage(!hint.hidden);
      };
      pick.addEventListener('change', sampleHint);
      voiceView?.unmount();
      voiceView = picker(view, tr("Голос"), pick);
      voiceBox.replaceChildren(voiceView.wrap);
      sampleHint();
    } else if (active ? clone && (requiresSample || mcpModelPick.options.length || kind === 'srvllm' || !mcp.has('voice')) : kind === 'srvllm') {
      const pick = el('select', { class: 'chip', id: 'chip-voice', 'aria-label': tr("Голос") },
        ...voices.map((v) => el('option', { value: v.id }, v.name)));
      if (voices.some(v => v.id === sampleId)) pick.value = sampleId;
      voiceView?.unmount();
      voiceView = picker(view, tr("Голос"), pick);
      voiceBox.replaceChildren(voiceView.wrap);
      if (active) {
        hint.textContent = tr("Выбранный образец голоса будет отправлен на MCP-сервер.");
        hint.hidden = false;
      }
    } else {
      const options = el('datalist', { id: 'service-voices' }, ...SERVICE_VOICES.map((v) => el('option', { value: v })));
      voiceView?.unmount();
      voiceView = null;
      voiceBox.replaceChildren(el('label', { class: 'ctl-chip sp-voice-field' }, el('input', { id: 'chip-voice', list: 'service-voices',
        value: serviceVoice || '', placeholder: tr("Голос сервиса"),
        maxlength: '64', 'aria-label': tr("Голос сервиса"), autocomplete: 'off' })), options);
    }
    const voice = voiceBox.querySelector('#chip-voice');
    paintLanguage(requiresSample || (canClone && voice?.tagName === 'SELECT' && !voice.selectedOptions[0]?.dataset.mcp));
    syncPicks();
    paintCount();
  }

  /** Подписи выборов после программной смены значения, опций или видимости select. */
  function syncPicks() {
    mcp.syncModels();
    voiceView?.sync();
    langView.sync();
  }

  /** Предел поля новой озвучки общий. Размер части учитывает меньший предел инструмента. */
  function partMax() {
    if (mcp.tool) {
      const max = mcp.argument('text')?.maxLength;
      if (Number.isInteger(max) && max > 0) return Math.min(max, PART_MAX.srvllm);
    }
    return PART_MAX[chosen().kind === 'srvllm' || mcp.tool ? 'srvllm' : 'other'];
  }

  function limit() {
    return editing ? partMax() : LONG_MAX;
  }

  function paintMcp() {
    const active = !!mcp.tool;
    form.hidden = !!ctx.hint && !active;
    if (nativeHint) {
      nativeHint.hidden = active;
      if (active && !form.parentNode) nativeHint.after(form);
    }
    const schema = mcp.argument('model');
    const choices = mcp.models();
    const previous = mcpModelPick.value;
    mcpModelPick.replaceChildren(...(choices.length ? [sourceOptions('MCP', mcp.source,
      choices.map(id => el('option', { value: id }, modelLabel(id))))] : []));
    if (choices.includes(previous)) mcpModelPick.value = previous;
    else if (choices.includes(schema?.const ?? schema?.default)) mcpModelPick.value = schema.const ?? schema.default;
    paintVoice();
    paintView();
  }

  function paintBusy() {
    cancelEdit.disabled = addVoice.disabled = attach.disabled = sending || mcp.busy;
    go.disabled = needsVoice || sending || mcp.busy || characters(text.value.normalize('NFC')) > limit();
  }

  function paintCount() {
    const max = limit();
    const normalized = text.value.normalize('NFC');
    const size = characters(normalized);
    const long = size > max;
    const parts = !long && max === LONG_MAX && size > partMax() ? partCount(normalized.trim(), partMax()) : 1;
    count.textContent = `${grouped(size)} / ${grouped(max)}`
      + (parts > 1 ? ` · ${tr("будет {0} {1}", parts, plural(parts, [tr("часть"), tr("части"), tr("частей")]))}` : '');
    count.classList.toggle('muted', !long);
    count.classList.toggle('error', long);
    over.textContent = tr("Текст длиннее {0} знаков — сократите его или разделите на несколько записей.", grouped(max));
    over.hidden = !long;
    paintBusy();
  }

  async function loadChoices() {
    try {
      const [{ sections }, voiceList] = await Promise.all([api('GET', '/api/sections'), api('GET', '/api/voices')]);
      const section = sections.find((s) => s.id === 'speech');
      links = section.links;
      voices = voiceList.items;
      const options = apiModelOptions(links, ({ connection: c, model_labels }, m) =>
        el('option', { value: `${c.id}:${m}` }, model_labels?.[m] || modelLabel(m)));
      modelPick.replaceChildren(...options);
      if (section.default) modelPick.value = `${section.default.connection_id}:${section.default.model}`;
      mcp.bindApiSelect(modelPick);
      paintMcp();
    } catch (err) {
      error.textContent = words(err);
    }
  }

  function paintList() {
    if (alive) feed.paint(records);
  }

  function confirmDelete(item) {
    const fail = el('p', { class: 'error' });
    const yes = el('button', { type: 'button', class: 'btn btn-danger solid', id: 'sp-delete-confirm' }, tr("Удалить"));
    const dialog = openDialog(root, { id: 'sp-delete-dialog', title: tr("Удалить озвучку?"), actions: [yes],
      body: [el('p', {}, tr("Текст и звук уйдут в корзину на 14 дней — оттуда их можно вернуть.")), fail] });
    yes.addEventListener('click', async () => {
      yes.disabled = true;
      try {
        await remove(item);
        dialog.close();
        await records.load();
      } catch (err) {
        fail.textContent = words(err);
        yes.disabled = false;
      }
    });
  }

  async function remove(item) {
    await api('DELETE', `/api/speeches/${encodeURIComponent(item.id)}`);
    if (!alive) return;
    if (editing?.id === item.id) endEdit();
    if (records.current?.id === item.id) viewer?.close();
    records.forget(item.id);
    paintList();
  }

  /* Слушать по мере готовности: готовые части идущей озвучки (GET …/parts/<n>) — по очереди в одном плеере,
   * он переживает перерисовку при опросе; следующая часть — по `ended`, а пока её нет — после опроса.
   * Итоговый mp3 от этого не меняется; кончилась — обычный плеер готовой озвучки. */
  let live = null;            // { id, audio, note, box, next, ready, waiting }

  function playPart() {
    if (!live || live.next >= live.ready) {
      if (live) live.waiting = true;
      return;
    }
    live.waiting = false;
    live.audio.src = `/api/speeches/${encodeURIComponent(live.id)}/parts/${live.next}`;
    live.next += 1;
    live.audio.play().catch(() => {});      // без жеста автозапуск может быть запрещён: «Play» — у человека
  }

  function liveAudio(item) {
    if (!live || live.id !== item.id) {
      if (live) live.audio.pause();
      const audio = el('audio', { class: 'sp-audio sp-live', id: 'sp-live', controls: true, preload: 'auto' });
      const note = el('p', { class: 'muted small' });
      live = { id: item.id, audio, note, box: el('div', { class: 'sp-live-box' }, note, audio), next: 0, ready: 0,
        waiting: false };
      audio.addEventListener('ended', playPart);
      live.ready = item.parts;
      audio.src = `/api/speeches/${encodeURIComponent(item.id)}/parts/0`;
      live.next = 1;
    }
    live.ready = item.parts;
    if (live.waiting) playPart();
    live.note.textContent = tr("Готово частей: {0} — можно слушать, пока озвучка идёт", item.parts);
    return live.box;
  }

  function setText(value) {
    text.value = value;
    text.dispatchEvent(new Event('input', { bubbles: true }));
  }

  function endEdit(restore = true) {
    if (editing && restore) {
      if (editing.source) mcp.selectSource(`${editing.source.server_id}:${editing.source.tool}`, editing.mcpModel, editing.source.arguments);
      else mcp.useNative();
      modelPick.value = editing.model;
      mcpModelPick.value = editing.mcpModel;
      paintVoice();
      const voice = voiceBox.querySelector('#chip-voice');
      if (voice) voice.value = editing.voice;
      langPick.value = editing.language;
      syncPicks();
      setText(editing.draft);
    }
    editing = null;
    editNote.hidden = true;
    cancelEdit.hidden = true;
    labelGo(tr("Озвучить"));
    paintCount();
  }

  async function startEdit(item) {
    const dialog = viewer;
    await choicesReady;
    if (!alive || !dialog?.open || viewer !== dialog || records.current?.id !== item.id || cancelEdit.disabled) return;
    if (editing && !window.confirm(tr("Отменить правку озвучки?"))) return;
    let source;
    try { source = mcp.selection(); }
    catch (err) { dialog.querySelector('.sp-view-error').textContent = words(err); return; }
    if (!editing) editing = { draft: text.value, model: modelPick.value, state: history.state, hash: location.hash,
      source, mcpModel: mcpModelPick.value, voice: voiceBox.querySelector('#chip-voice')?.value, language: langPick.value };
    if (item.mcp) {
      const { server_id, tool, arguments: args } = item.mcp;
      if (!mcp.selectSource(`${server_id}:${tool}`, args.model, args)) return;
      if ([...mcpModelPick.options].some(option => option.value === args.model)) mcpModelPick.value = args.model;
    } else mcp.useNative();
    editing.id = item.id;
    const option = `${item.connection_id}:${item.model}`;
    if ([...modelPick.options].some((o) => o.value === option)) modelPick.value = option;
    paintVoice();
    const pick = voiceBox.querySelector('#chip-voice');
    if (pick) pick.value = !item.mcp && chosen().kind === 'srvllm' && !voices.some((v) => v.id === item.voice) ? '' : item.voice;
    langPick.value = item.language || 'ru';
    syncPicks();
    setText(item.text);
    editNote.hidden = false;
    cancelEdit.hidden = false;
    labelGo(tr("Озвучить заново"));
    closeViewer();
    text.focus();
  }

  function paintView() {
    const item = records.current;
    const dialog = viewer;
    if (!dialog?.open || !item || (card && card.box.dataset.id !== item.id)) return;
    const body = dialog.querySelector('.sp-view');
    const fail = dialog.querySelector('.sp-view-error');
    if (!card) {
      card = { box: el('article', { class: 'sp-record', 'data-id': item.id }), busy: null, stamp: '' };
      body.append(card.box);
    }
    const editable = item.mcp ? !!mcp.option(`${item.mcp.server_id}:${item.mcp.tool}`) : !ctx.hint;
    const stamp = JSON.stringify([item.text, item.voice_name, item.state, item.media_id, item.model, editable,
      RUNNING.has(item.state) ? null : item.detail, item.mcp?.protected]);
    if (stamp === card.stamp) {
      if (card.busy) busyBlock(card.busy, item, {});
      if (item.parts > 0) {
        const box = liveAudio(item);
        if (!box.isConnected) card.box.insertBefore(box, card.box.lastChild);
      }
      return;
    }
    card.stamp = stamp;
    if (!RUNNING.has(item.state) && live) {
      live.audio.pause();
      live = null;
    }
    card.box.querySelectorAll('audio').forEach((a) => a.pause());
    const nodes = [el('p', { class: 'sp-text' }, item.text),
      el('p', { class: 'muted small sp-voice-name' }, tr("Голос: {0}", item.voice_name || item.voice)),
      item.model ? el('p', { class: 'muted small' }, tr("Модель: {0}", modelLabel(item.model))) : null].filter(Boolean);
    if (item.mcp?.protected) nodes.unshift(protectedSourceTag(tr("Ссылки, добавление в проект и выгрузка истории недоступны")));
    const acts = el('div', { class: 'tr-acts' });
    card.busy = RUNNING.has(item.state) ? busyBlock(card.busy, item, { id: 'sp-cancel',
      url: '/api/speeches', fail: (err) => { fail.textContent = words(err); }, after: refresh }) : null;
    if (card.busy) {
      nodes.push(card.busy.box);
      if (item.parts > 0) nodes.push(liveAudio(item));
    } else {
      // отказ повторной озвучки оставляет прежний звук: слова ошибки и плеер вместе
      if (item.state !== 'done') nodes.push(el('p', { class: item.state === 'error' ? 'error' : 'muted' }, withCard(serverMessage(item.detail), item.card)));
      if (item.media_id) {
        nodes.push(el('audio', { class: 'sp-audio', controls: true, preload: 'metadata',
          src: `/api/media/${encodeURIComponent(item.media_id)}` }));
        const save = el('button', { type: 'button', class: 'btn btn-sm', id: 'sp-download' }, tr("Скачать mp3"));
        save.addEventListener('click', () => saveMedia(item.media_id, dialog));
        acts.append(save);
        if (item.state === 'done' && !item.mcp?.protected) {
          const format = el('select', { class: 'input' }, ...['wav', 'opus', 'flac', 'aac', 'pcm', 'mp3']
            .map(value => el('option', { value }, value.toUpperCase())));
          const speed = el('input', { class: 'input', type: 'number', min: 0.5, max: 2, step: 0.05, value: 1 });
          const name = el('input', { class: 'input', maxlength: 120, value: 'speech' });
          const exportAudio = el('button', { type: 'button', class: 'btn btn-sm' }, tr("Скачать"));
          exportAudio.onclick = async () => {
            if (!speed.reportValidity()) return;
            exportAudio.disabled = true;
            const filename = name.value.trim().replace(/[\\/:*?"<>|\x00-\x1f]/g, '_') || 'speech';
            const options = { speed: speed.valueAsNumber, format: format.value, filename };
            try {
              const reply = await api('POST', '/api/speeches/' + encodeURIComponent(item.id) + '/export', options);
              await saveFile(new File([await reply.blob()], filename + '.' + options.format), dialog);
            } catch (e) { fail.textContent = words(e); }
            finally { exportAudio.disabled = false; }
          };
          nodes.push(el('details', {}, el('summary', {}, tr("Формат и темп озвучки")),
            el('label', {}, tr("Формат результата"), format), el('label', {}, tr("Темп (0,5–2)"), speed),
            el('label', {}, tr("Имя файла без расширения"), name), exportAudio));
          const share = el('button', { type: 'button', class: 'btn btn-sm', id: 'sp-share' }, tr("Поделиться"));
          share.addEventListener('click', () => shareDialog(dialog, `/api/speeches/${encodeURIComponent(item.id)}/share`,
            item.text.slice(0, 80), api, { kind: 'speeches' }));
          acts.append(share);
        }
      }
    }
    if (!RUNNING.has(item.state)) {
      if (editable || item.state === 'error' || item.state === 'cancelled') {
        const repeat = el('button', { type: 'button', class: 'btn btn-sm sp-repeat' }, tr("Повторить"));
        repeat.addEventListener('click', async () => {
          repeat.disabled = true;
          fail.textContent = '';
          try {
            const done = item.state === 'done';
            await api(done ? 'POST' : 'PATCH', done ? '/api/speeches' : `/api/speeches/${encodeURIComponent(item.id)}`, {
              text: item.text, voice: item.voice, connection_id: item.connection_id, model: item.model, language: item.language,
            }, { headers: mcpHeaders(item.mcp) });
            kick();
            await refresh();
            if (done && dialog.open) {
              dialog.close();
              feed.node.scrollTop = 0;
            }
          } catch (err) {
            fail.textContent = words(err);
          } finally {
            repeat.disabled = false;
          }
        });
        acts.append(repeat);
      }
      if (editable) {
        const edit = el('button', { type: 'button', class: 'btn btn-sm sp-edit' }, tr("Изменить"));
        edit.addEventListener('click', () => startEdit(item));
        acts.append(edit);
      }
      const del = el('button', { type: 'button', class: 'btn btn-sm btn-danger', id: 'sp-delete' },
        tr("Удалить"));
      del.addEventListener('click', () => confirmDelete(item));
      acts.append(del);
    }
    nodes.push(acts);
    keep(card.box, nodes);
  }

  function clearViewer() {
    const dialog = viewer;
    viewer = null;
    dialog?.querySelectorAll('audio').forEach(audio => audio.pause());
    if (dialog?.open) dialog.close();
    card = live = null;
  }

  function closeViewer() {
    following += 1;
    clearViewer();
    records.deselect();
    paintList();
  }

  text.addEventListener('input', paintCount);
  async function importText([file]) {
    if (!file || attach.disabled) return;
    if (!/\.(txt|md)$/i.test(file.name)) {
      error.textContent = tr("Выберите файл TXT или Markdown");
      return;
    }
    if (file.size > LONG_MAX * 4 + 3) {
      error.textContent = tr("Текст из файла не помещается в поле озвучки");
      return;
    }
    const target = following;
    let content;
    try {
      content = new TextDecoder('utf-8', { fatal: true }).decode(await file.arrayBuffer()).trim();
    } catch {
      if (alive && following === target) error.textContent = tr("Не удалось прочитать файл. Сохраните его в UTF-8");
      return;
    }
    if (!alive || following !== target || attach.disabled) return;
    const combined = [text.value, content].filter(Boolean).join('\n\n');
    if (!content || characters(combined.normalize('NFC')) > limit()) {
      error.textContent = content ? tr("Текст из файла не помещается в поле озвучки") : tr("В файле нет текста");
      return;
    }
    error.textContent = '';
    setText(combined);
  }
  attach.addEventListener('click', () => textFile.click());
  textFile.addEventListener('change', () => {
    importText([...textFile.files]);
    textFile.value = '';
  });
  dropFiles(root, importText, () => !form.hidden && !attach.disabled);
  modelPick.addEventListener('change', paintVoice);
  mcpModelPick.addEventListener('change', paintVoice);
  cancelEdit.addEventListener('click', () => endEdit());
  function openNewVoice() {
    editVoice(root, null, (voice) => {
      if (!alive) return;
      voices = [...voices, voice];
      sampleId = voice.id;
      paintMcp();
      go.focus({ preventScroll: true });
    }).catch(err => { error.textContent = words(err); });
  }
  addVoice.addEventListener('click', async () => {
    await choicesReady;
    if (alive && !addVoice.hidden) openNewVoice();
  });
  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    if (go.disabled) return;
    const value = text.value.normalize('NFC').trim();
    const voiceField = voiceBox.querySelector('#chip-voice');
    const voice = voiceField ? voiceField.value.trim() : '';
    if (!value) {
      error.textContent = tr("Напишите текст");
      return;
    }
    if (!voice && (!mcp.tool || needsVoice)) {
      error.textContent = tr("Выберите голос");
      return;
    }
    error.textContent = '';
    sending = true;
    paintBusy();
    const raw = text.value;
    const edited = editing?.id;
    const navigation = following;
    try {
      const { connection_id: connectionId, model } = chosen();
      const source = mcp.selection();
      let submittedVoice = voice;
      if (source) {
        // голос из перечня сервера уходит полем voice, личный — образцом (voiceId)
        const shared = !!voiceField?.selectedOptions?.[0]?.dataset.mcp;
        const voiceId = voiceField?.tagName === 'SELECT' && !shared && mcp.canClone() ? voice : undefined;
        const namedModel = mcp.argument('model')?.['x-studio-named-voice-model'];
        const mcpModel = mcpModelPick.value;
        source.voice_id = voiceId;
        if (mcpModel && (voiceId || !mcp.canClone() || namedModel === mcpModel)) source.arguments.model = mcpModel;
        submittedVoice = voiceBox.hidden ? '' : voice;
      }
      await api(edited ? 'PATCH' : 'POST', edited ? `/api/speeches/${encodeURIComponent(edited)}` : '/api/speeches', { text: value, voice: submittedVoice,
        ...(model ? { connection_id: connectionId, model } : {}),
        ...(langView.wrap.hidden ? {} : { language: langPick.value }) }, { headers: mcpHeaders(source) });
      draft.sent(raw);                 // ушли из раздела до ответа — озвученный текст черновиком не вернётся
      kick();
      if (alive && text.value === raw && editing?.id === edited) {
        if (edited) endEdit();
        else setText('');
      }
      await refresh();
      if (alive && following === navigation && !edited) {
        feed.node.scrollTop = 0;
      }
    } catch (err) {
      error.textContent = words(err);
    } finally {
      sending = false;
      paintBusy();
    }
  });
  const choicesReady = loadChoices();
  let quickAction;
  function shortcut(action) {
    if (action === quickAction) return;
    quickAction = action;
    if (action !== 'voices' && action !== 'own-voice') return;
    choicesReady.then(() => requestAnimationFrame(() => {
      if (!alive || quickAction !== action || root.closest('[inert]')) return;
      if (action === 'voices') {
        if (voiceView) voiceView.trigger.click();
        else (voiceBox.querySelector('#chip-voice') || addVoice).focus();
        return;
      }
      const link = links.find(item => item.connection.kind === 'srvllm'
        && item.models.some(model => !item.preset_voices?.[model]));
      const model = link?.models.find(model => !link.preset_voices?.[model]);
      if (link && model && (chosen().kind !== 'srvllm' || chosen().presets || mcp.tool)) {
        modelPick.value = `${link.connection.id}:${model}`;
        mcp.useNative();
      }
      openNewVoice();
    }));
  }
  shortcut(ctx.query.get('action'));
  /** Список и ?id «В работе»: выбрать озвучку, ?id из адреса убрать — при сборке и при переходе внутри
   * раздела (update; список заново — запись могла начаться на другом устройстве). */
  async function follow(wanted, chat = null) {
    const mine = ++following;
    records.load();
    if (!wanted && !chat) return;
    history.replaceState(history.state, '', '#/speech');
    try {
      // Старые ссылки из «Доступов и ссылок» открывают первую запись сохранённой группы.
      const id = wanted || (await api('GET', `/api/speeches/chats/${encodeURIComponent(chat)}`)).items[0]?.id;
      if (id && alive && mine === following) {
        if (selection.selecting) selection.exit();
        await openRecord(id);
      }
    } catch (err) {
      if (alive && mine === following) error.textContent = words(err);
    }
  }
  follow(ctx.query.get('id'), ctx.query.get('chat'));

  return {
    follow,
    shortcut,
    holdEdit() {
      if (!editing || location.hash.startsWith('#/speech')) return false;
      if (window.confirm(tr("Отменить правку озвучки?"))) return false;
      if (history.state?.entry) history.pushState(editing.state, '', editing.hash);
      else history.replaceState(editing.state, '', editing.hash);
      return true;
    },
    destroy() {
      alive = false;
      selection.destroy();
      mcp.destroy();
      if (editing) setText(editing.draft);
      draft.save();
      closeViewer();
      records.stop();
      feed.pause();
    },
  };
}

export function mount(view, ctx) {
  screen = build(view, ctx);
}

/** Переход внутри открытого раздела (#/speech?id=… или ?chat=…): набранный текст и голос целы. */
export function update(ctx) {
  const wanted = ctx.query.get('id');
  const chat = ctx.query.get('chat');
  screen?.shortcut(ctx.query.get('action'));
  if (screen && (wanted || chat)) screen.follow(wanted, chat);
}

export function hold() {
  return holdVoiceEditor() || screen?.holdEdit();
}

export function unmount() {
  if (screen) screen.destroy();
  screen = null;
}
