import { message, tr } from './i18n.js';
/* Подключение: форма и окно правки — общие для настроек и панели администратора.
 *
 * connectionForm(initial?, { cleaner, offerCleaner, everywhere }) → { el, value(), sections(), showError(err) }: название, вид
 * (OpenAI-совместимый / шлюз srvllm), адрес, токен (при правке пустой — «не менять»). Разделы подключения ставят
 * настройки раздела (settings.js), а не эта форма; `everywhere` (true/false — начальное состояние) добавляет
 * у видов шлюза галочку «Добавить во все разделы», её разделы — sections(). Отказ сохранения — словами под полем: токен (в
 * том числе «новый адрес — введите токен заново») и название — под своими полями, прочее — под адресом.
 *
 * editConnection(host, base, initial, onSaved) — окно «Подключение»: `base` — '/api/connections'
 * своих или '/api/admin/users/<id>/connections' панели. */
import { api, me } from './api.js';
import { historyPairs, NAMES } from './sections-meta.js';
import { button, el, field, openDialog, showError } from './ui.js';

const KINDS = {
  openai: { label: tr("OpenAI-совместимый"), placeholder: tr("адрес API, https, оканчивается на /v1") },
  srvllm: { label: tr("Шлюз с API слотов"), placeholder: tr("адрес шлюза, http, IP и порт, без пути") },
  s06: { label: tr("Шлюз с API сканов и речи"), placeholder: tr("адрес шлюза, IP и порт, без пути /v1") },
  cleaner: { label: tr("Cleaner (своя учётка Cleaner)"), placeholder: tr("адрес Cleaner, HTTPS, IP и порт, без пути") },
};
/** Разделы подключений (без «Агентов» и «Open WebUI» — модели им сообщают мост и сервер Open WebUI) в порядке рельса
 * и голосовой ввод. */
export const SECTION_NAMES = { ...Object.fromEntries(historyPairs()), dictation: NAMES.dictation };
/** Все разделы шлюза для галочки «Добавить во все разделы» (= connections.KINDS.srvllm и connections.NATIVE_SECTIONS,
 * сверяет tests/test_connections.py). */
export const GATEWAY_SECTIONS = {
  srvllm: ['chat', 'photo', 'video', 'speech', 'transcribe', 'ocr', 'translate', 'dictation'],
  s06: ['chat', 'transcribe', 'ocr', 'translate', 'dictation'],
};
const ERROR_FIELD = { name: 'name', token: 'token' };   // прочие коды — под адресом

export function sectionsText(sections) {
  return Object.keys(SECTION_NAMES).filter((s) => sections.includes(s)).map((s) => SECTION_NAMES[s]).join(', ');
}

export function connectionForm(initial, { cleaner = false, offerCleaner = false, everywhere = null, shared = false } = {}) {
  const name = el('input', { class: 'input', name: 'name', maxlength: '64', autocomplete: 'off', required: true });
  const kind = el('select', { class: 'input', name: 'kind' },
    ...Object.entries(KINDS).filter(([value]) => cleaner ? value === 'cleaner' : !shared || value !== 'cleaner')
      .map(([value, k]) => el('option', { value }, k.label)));
  const url = el('input', { class: 'input', name: 'base_url', maxlength: '2048', autocomplete: 'off',
    inputmode: 'url', spellcheck: 'false', autocapitalize: 'none' });
  const token = el('input', { class: 'input', name: 'token', type: 'password', maxlength: '512',
    autocomplete: 'new-password', spellcheck: 'false', autocapitalize: 'none',
    placeholder: initial ? tr("не менять ({0})", message(initial.token_hint)) : tr("ключ API") });
  const cleanerNote = el('p', { class: 'muted small', hidden: true }, tr("Cleaner: только чат и перевод через сервер. Нужен ключ Cleaner с доступом к подключению и моделям; адрес должен разрешить администратор."));
  const s06Note = el('p', { class: 'muted small', hidden: true },
    tr("Поддерживает чат, перевод, сканы, расшифровку и голосовой ввод."));
  const local = el('input', { type: 'checkbox', name: 'local_models', checked: !!initial?.local_models });
  const localBox = me?.is_admin ? el('label', { class: 'check' }, local, tr("Все модели подключения работают локально")) : null;
  const all = el('input', { type: 'checkbox', name: 'everywhere', checked: !!everywhere });
  const allBox = el('label', { class: 'check', hidden: true }, all, tr("Добавить во все разделы этого шлюза"));
  const viaCleaner = el('input', { type: 'checkbox', name: 'via_cleaner' });
  const viaCleanerBox = el('label', { class: 'check' }, viaCleaner, tr("Через Cleaner"));
  const addressHelp = shared ? tr("Укажите адрес из списка разрешённых. Studio использует ключ на сервере.")
    : tr("Адреса из списка администратора студия зовёт сама, остальные — ваш браузер. Фото, видео и речь — только через студию.");
  const addressNote = el('p', { class: 'muted small' }, addressHelp);
  const box = el('form', { class: 'conn-form', novalidate: true },
    field(tr("Название"), name, 'name'), field(tr("Вид"), kind, 'kind'),
    field(tr("Адрес"), url, 'base_url'), addressNote,
    field(tr("Токен"), token, 'token'), offerCleaner ? viaCleanerBox : null,
    cleanerNote, s06Note, localBox, everywhere === null ? null : allBox);
  box.addEventListener('submit', (event) => event.preventDefault());

  kind.value = initial ? (initial.cleaner ? 'cleaner' : initial.s06 ? 's06' : initial.kind) : (cleaner ? 'cleaner' : 'openai');
  name.value = initial ? initial.name : (cleaner ? 'Cleaner' : '');
  url.value = initial ? initial.base_url : '';
  function updateAddressNote() {
    addressNote.textContent = !viaCleanerBox.hidden && viaCleaner.checked
      ? tr("Укажите публичный HTTPS-адрес провайдера. Cleaner очистит текст, ключ API останется в Studio.") : addressHelp;
  }

  function updateKind() {
    url.placeholder = KINDS[kind.value].placeholder;
    cleanerNote.hidden = kind.value !== 'cleaner';
    s06Note.hidden = kind.value !== 's06';
    allBox.hidden = !GATEWAY_SECTIONS[kind.value];
    viaCleanerBox.hidden = !offerCleaner || kind.value !== 'openai';
    updateAddressNote();
  }
  kind.addEventListener('change', updateKind);
  viaCleaner.addEventListener('change', updateAddressNote);
  updateKind();

  return {
    el: box,
    value() {
      const out = { name: name.value.trim(), kind: ['cleaner', 's06'].includes(kind.value) ? 'openai' : kind.value,
        cleaner: kind.value === 'cleaner', s06: kind.value === 's06', base_url: url.value.trim() };
      if (localBox) out.local_models = local.checked;
      if (!initial || token.value.trim()) out.token = token.value.trim();
      if (!viaCleanerBox.hidden && viaCleaner.checked) out.via_cleaner = true;
      return out;
    },
    /** Разделы галочки «Добавить во все разделы»: она видна и отмечена — все разделы вида, иначе []. */
    sections() { return everywhere !== null && !allBox.hidden && all.checked ? GATEWAY_SECTIONS[kind.value] : []; },
    showError(err) { showError(box, err, ERROR_FIELD, 'base_url'); },
  };
}

/** Окно правки: «Сохранить» (`#conn-save`) шлёт POST или PATCH, отказ — в форму, успех — onSaved(conn). */
export function editConnection(host, base, initial, onSaved) {
  const form = connectionForm(initial, { shared: initial?.shared });
  const save = button(tr("Сохранить"), { class: 'btn btn-accent', id: 'conn-save' });
  const dialog = openDialog(host, { id: 'conn-dialog', title: initial ? tr("Подключение") : tr("Новое подключение"),
    body: [form.el], actions: [save] });
  form.el.querySelector('[name=name]').focus();
  async function submit() {
    if (save.disabled) return;                  // Enter во время сохранения — не второй запрос
    save.disabled = true;
    try {
      const conn = initial ? await api('PATCH', `${base}/${initial.id}`, form.value())
        : await api('POST', base, form.value());
      dialog.close();
      onSaved(conn);
    } catch (err) {
      form.showError(err);
    } finally {
      save.disabled = false;
    }
  }
  save.addEventListener('click', submit);
  form.el.addEventListener('keydown', (event) => {
    if (event.key === 'Enter' && event.target.tagName === 'INPUT') submit();
  });
}
