/* Распознавание голоса, интернет и голоса озвучки. */
import { tr } from './i18n.js';
import { api, me } from './api.js';
import { editVoice } from './voice-editor.js';
import { button, el, field, openDialog, words } from './ui.js';
import { apiModelOptions, modelLabel } from './models.js';
import { SPEECH_LANGUAGES, dictationLanguage, setDictationLanguage } from './mic.js';
import { say, status } from './settings-fields.js';

/* Язык голосового ввода — выбор этого устройства (mic.js `dictationLanguage`): «Авто» — поле не шлётся. */
export function dictationLanguageBlock() {
  const select = el('select', { class: 'input', id: 'dictation-language' },
    ...SPEECH_LANGUAGES.map(([id, label]) => el('option', { value: id }, label)));
  select.value = dictationLanguage();
  select.addEventListener('change', () => setDictationLanguage(select.value));
  return el('section', { class: 'block' }, el('h2', {}, tr("Язык голосового ввода")), field(tr("Язык"), select, 'language'),
    el('p', { class: 'muted small' }, tr("Выбор действует на этом устройстве. GigaAM распознаёт только русский.")));
}

/* «Интернет» чата: ключ Exa учётки (PUT/DELETE /api/me/exa-key). Страница знает только признак `me.exa_key` —
 * ключ после сохранения из поля стирается и обратно не приходит. Ссылка — в новую вкладку без Referer. */
const EXA_KEYS = 'https://dashboard.exa.ai/api-keys';

export function exaBlock() {
  const key = el('input', { class: 'input', id: 'exa-key', type: 'password', autocomplete: 'off', maxlength: '200',
    spellcheck: 'false' });
  const note = status('exa-status');
  const save = button(tr("Сохранить"), { class: 'btn', id: 'exa-save' });
  const remove = button(tr("Убрать"), { class: 'btn', id: 'exa-remove' });
  const show = () => {
    say(note, me.exa_key ? tr("Ключ задан") : tr("Ключа нет"), me.exa_key ? 'ok' : '');
    remove.disabled = !me.exa_key;
  };
  async function change(method, body) {
    save.disabled = remove.disabled = true;
    try {
      await api(method, '/api/me/exa-key', body);
      me.exa_key = method === 'PUT';
      key.value = '';
      show();
    } catch (err) {
      say(note, words(err), 'error');
      remove.disabled = !me.exa_key;
    } finally {
      save.disabled = false;
    }
  }
  save.addEventListener('click', () => change('PUT', { key: key.value }));
  remove.addEventListener('click', () => change('DELETE'));
  show();
  return el('section', { class: 'block exa-block' }, el('h2', {}, tr("Интернет")),
    el('p', { class: 'muted small' }, tr("Поиск DDGS и чтение открытых страниц доступны без ключа. Ключ Exa добавляет чтение через Exa и резерв на случай пустой выдачи DDGS. Ключ — на "),
    el('a', { href: EXA_KEYS, target: '_blank', rel: 'noopener noreferrer' }, 'dashboard.exa.ai'),
    tr(". При использовании Exa сервис получает только запрос поиска или адрес страницы.")),
    field(tr("Ключ Exa"), key, 'exa-key'), el('div', { class: 'row' }, save, remove, note));
}

/* ---- голоса озвучки ------------------------------------------------------------------ */

function clock(sec) {
  const s = Math.max(0, Math.round(sec || 0));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
}

/** Проба голоса своей короткой фразой: POST /api/voices/<id>/probe — звук в ответе, в историю не идёт,
 * карта занята — словами сразу. Модель — из отмеченных моделей шлюзов srvllm «Озвучки» (выбор виден, когда их
 * больше одной; без выбора сервер берёт умолчание, а если оно не шлюз — первую модель шлюза). Blob плеера
 * освобождается при закрытии окна. */
function probeVoice(host, voice) {
  const phrase = el('input', { id: 'voice-probe-text', maxlength: '200', value: tr("Привет! Так звучит этот голос."),
    autocomplete: 'off' });
  const modelPick = el('select', { class: 'input', id: 'voice-probe-model' });
  const modelRow = field(tr("Модель"), modelPick, 'model');
  modelRow.hidden = true;
  const fail = el('p', { class: 'error', 'aria-live': 'polite' });
  const player = el('audio', { id: 'voice-probe-audio', controls: true, hidden: true });
  const go = button(tr("Послушать"), { class: 'btn btn-accent', id: 'voice-probe-go' });
  const dialog = openDialog(host, { id: 'voice-probe-dialog', title: tr("Проба: {0}", voice.name), cancelText: tr("Закрыть"),
    body: [field(tr("Фраза (до 200 знаков)"), phrase, 'text'), modelRow, player, fail], actions: [go] });
  api('GET', '/api/sections').then(({ sections }) => {
    const section = sections.find((s) => s.id === 'speech');
    const options = apiModelOptions((section?.links || []).filter(({ connection }) => connection.kind === 'srvllm'),
      ({ connection, model_labels }, model) =>
        el('option', { value: `${connection.id}:${model}` }, model_labels?.[model] || modelLabel(model)));
    modelPick.replaceChildren(...options);
    const preferred = section?.default ? `${section.default.connection_id}:${section.default.model}` : '';
    if ([...modelPick.options].some(option => option.value === preferred)) modelPick.value = preferred;
    modelRow.hidden = modelPick.options.length < 2;
  }).catch(() => {});
  let url = null;
  dialog.addEventListener('close', () => {
    player.pause();
    if (url) URL.revokeObjectURL(url);
  });
  go.addEventListener('click', async () => {
    go.disabled = true;
    fail.textContent = '';
    try {
      const [connId, ...rest] = modelPick.value.split(':');
      const chosen = modelPick.value ? { connection_id: Number(connId), model: rest.join(':') } : {};
      const response = await api('POST', `/api/voices/${encodeURIComponent(voice.id)}/probe`, { text: phrase.value, ...chosen });
      const blob = await response.blob();
      if (!dialog.open) return;
      if (url) URL.revokeObjectURL(url);
      url = URL.createObjectURL(blob);
      player.src = url;
      player.hidden = false;
      player.play().catch(() => {});
    } catch (err) {
      fail.textContent = words(err);
    } finally {
      go.disabled = false;
    }
  });
}

export function voicesBlock(host) {
  const list = el('ul', { class: 'voices' });
  const note = status('voice-status');

  function confirmDelete(voice, trigger) {
    if (host.querySelector('#voice-delete-dialog')) return;
    const yes = button(tr("Удалить"), { class: 'btn btn-danger solid', id: 'voice-delete-confirm' });
    const fail = el('p', { class: 'error', 'aria-live': 'polite' });
    const dialog = openDialog(host, { id: 'voice-delete-dialog', title: tr("Удалить голос?"), actions: [yes],
      body: [el('p', {}, tr("Голос «{0}» уйдёт в корзину на 14 дней — оттуда его можно вернуть. Количество образцов: {1}.", voice.name, voice.sample_count)), fail] });
    dialog.addEventListener('close', () => trigger.focus({ preventScroll: true }));
    yes.addEventListener('click', async () => {
      yes.disabled = true;
      fail.textContent = '';
      try {
        await api('DELETE', `/api/voices/${voice.id}`);
        dialog.close();
        await reload();
      } catch (err) {
        fail.textContent = words(err);
        yes.disabled = false;
      }
    });
  }

  async function reload() {
    try {
      const { items } = await api('GET', '/api/voices');
      list.replaceChildren(...(items.length ? items.map((v) => {
        const del = button(tr("Удалить"), { class: 'btn btn-sm btn-danger voice-delete' }, () => confirmDelete(v, del));
        const tryIt = button(tr("Проба"), { class: 'btn btn-sm voice-probe' }, () => probeVoice(host, v));
        const edit = button(tr("Изменить"), { class: 'btn btn-sm voice-edit' }, () => add(v));
        return el('li', { class: 'voice', 'data-id': v.id }, el('b', {}, v.name),
          el('span', { class: 'muted small' }, tr(" образец {0}", clock(v.duration)),
            tr(" · образцов: {0}", v.sample_count)), tryIt, edit, del);
      }) : [el('li', { class: 'muted small' }, tr("Голосов пока нет: озвучка шлюза srvllm говорит голосом по образцу"))]));
    } catch (err) {
      say(note, words(err), 'error');
    }
  }

  function add(voice = null) {
    editVoice(host, voice, reload).catch(err => say(note, words(err), 'error'));
  }
  reload();
  return el('section', { class: 'block voices-block' }, el('div', { class: 'block-head' }, el('h2', {}, tr("Голоса")),
    button(tr("+ Голос"), { class: 'btn', id: 'voice-add' }, () => add())), list, note);
}
