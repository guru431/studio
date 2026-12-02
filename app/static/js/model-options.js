import { api } from './api.js';
import { tr } from './i18n.js';
import { button, el, field, openDialog, words } from './ui.js';

const CAPABILITIES = {
  chat: { vision: tr("Принимает изображения") },
  photo: { generate: tr("Генерация"), edit: tr("Правка"), mask: tr("Маска"), strength: tr("Сила правки"), seed: 'Seed' },
  transcribe: { diarize: tr("Собеседники"), dictation_ru: tr("Только русский") },
  dictation: { dictation_ru: tr("Только русский") },
};

const FORMATS = {
  photo: { description: tr("Описание фото и перевод промпта"), upscale_fast: tr("Быстрое улучшение"),
    upscale_restore: tr("Восстановление деталей") },
  video: { video_native: tr("Профиль видео провайдера") },
  transcribe: { asr_lite: tr("Облегчённый маршрут распознавания") },
  dictation: { asr_lite: tr("Облегчённый маршрут распознавания") },
  speech: { named_wav: tr("Именованные голоса · WAV") },
};
const IMAGE_SIZES = {
  '832x1216': tr("Размер портрета в API"),
  '1024x1024': tr("Размер квадрата в API"),
  '1216x832': tr("Размер альбома в API"),
};

export function editModelOptions(host, url, section, link, candidates, onSaved) {
  const saved = link.model_options || {};
  const ids = [...new Set([...candidates, ...Object.keys(saved)])];
  const model = el('select', { class: 'input', id: 'model-option-id' },
    ...ids.map((id) => el('option', { value: id }, saved[id]?.label || id)),
    el('option', { value: '' }, tr("Другой ID модели…")));
  const custom = el('input', { class: 'input', maxlength: '200', autocomplete: 'off' });
  const customField = field(tr("ID модели"), custom, 'custom-model');
  const inputs = {};
  function input(key, label, attrs = {}, tag = 'input') {
    const control = el(tag, { class: 'input', id: `model-option-${key}`, ...attrs });
    inputs[key] = control;
    return field(label, control, key);
  }
  function select(key, label, items) {
    const row = input(key, label, {}, 'select');
    inputs[key].append(el('option', { value: '' }, tr("Как у подключения")),
      ...Object.entries(items).map(([id, name]) => el('option', { value: id }, name)));
    return row;
  }
  const flags = Object.entries(CAPABILITIES[section] || {}).map(([id, label]) => {
    const check = el('input', { type: 'checkbox', value: id });
    return [check, el('label', { class: 'check' }, check, label)];
  });
  const body = [
    field(tr("Модель"), model, 'model-option-id'), customField,
    input('label', tr("Подпись модели"), { maxlength: '100' }),
    input('api_id', tr("ID для запроса к API"), { maxlength: '200', placeholder: tr("Как ID модели") }),
    flags.length ? el('div', { class: 'checks' }, ...flags.map(([, label]) => label)) : null,
    FORMATS[section] ? select('format', tr("Формат API"), FORMATS[section]) : null,
    section === 'chat' ? input('context_window', tr("Резервное окно контекста"), { type: 'number', min: 8192, max: 4000000 }) : null,
    ['chat', 'translate'].includes(section) && link.connection.admin_model_controls
      ? select('local', tr("Модель работает локально"), { true: tr("Да"), false: tr("Нет") }) : null,
    section === 'chat' && link.connection.admin_model_controls
      ? select('transcript', tr("Разрешить передачу расшифровок"), { true: tr("Да"), false: tr("Нет") }) : null,
    section === 'photo' ? input('release_id', tr("ID для освобождения слота"), { maxlength: '200' }) : null,
    section === 'photo' ? input('timeout', tr("Время запроса, с"), { type: 'number', min: 10, max: 3600 }) : null,
    ...(section === 'photo' ? Object.entries(IMAGE_SIZES).map(([id, label]) =>
      input(id, label, { placeholder: '1024x1024', pattern: '(auto|[1-9][0-9]{0,4}x[1-9][0-9]{0,4})' })) : []),
    section === 'video' ? input('fixed_seconds', tr("Фиксированная длительность, с"), { type: 'number', min: 1, max: 30 }) : null,
    section === 'transcribe' ? input('max_audio_seconds', tr("Длина записи за запрос, с"), { type: 'number', min: 60, max: 86400 }) : null,
    section === 'speech' && link.connection.kind === 'srvllm'
      ? input('route', tr("Путь API озвучки"), { maxlength: '160', placeholder: '/speech/custom' }) : null,
    section === 'speech' && link.connection.kind === 'srvllm'
      ? select('release_photo', tr("Освобождать слоты фото перед озвучкой"), { true: tr("Да"), false: tr("Нет") }) : null,
    section === 'speech' && link.connection.kind !== 'srvllm'
      ? input('voices', tr("Голоса, по одному «ID = подпись» на строку"), { rows: 4, maxlength: '16000' }, 'textarea') : null,
  ];
  const fail = el('p', { class: 'error', 'aria-live': 'polite' });
  const save = button(tr("Сохранить"), { class: 'btn btn-accent' });
  const clear = button(tr("Сбросить"), { class: 'btn' });
  const dialog = openDialog(host, { id: 'model-options-dialog', title: tr("Настройки модели"),
    body: [el('div', { class: 'conn-form' }, ...body), fail], actions: [clear, save] });

  function load() {
    fail.textContent = '';
    customField.hidden = !!model.value;
    const option = saved[model.value] || {};
    for (const [key, control] of Object.entries(inputs)) {
      const value = Object.hasOwn(IMAGE_SIZES, key) ? option.image_sizes?.[key] : option[key];
      control.value = key === 'voices' ? Object.entries(value || {}).map(([id, name]) => `${id} = ${name}`).join('\n')
        : String(value ?? '');
    }
    for (const [check] of flags) check.checked = (option.capabilities || []).includes(check.value);
    clear.disabled = !Object.hasOwn(saved, model.value);
  }

  async function submit(reset) {
    const id = model.value || custom.value.trim();
    if (!id) {
      fail.textContent = tr("Укажите ID модели");
      custom.focus();
      return;
    }
    let options = null;
    if (!reset) {
      const current = saved[id] || {};
      options = { ...current };
      if (section === 'photo') options.image_sizes = {};
      for (const [key, control] of Object.entries(inputs)) {
        const value = control.value.trim();
        if (Object.hasOwn(IMAGE_SIZES, key)) {
          if (value) options.image_sizes[key] = value;
          continue;
        }
        if (value) options[key] = control.type === 'number' ? Number(value)
          : ['local', 'transcript', 'release_photo'].includes(key) ? value === 'true' : value;
        else delete options[key];
      }
      if (inputs.voices && options.voices) {
        const pairs = options.voices.split('\n').filter((line) => line.trim()).map((line) => {
          const index = line.indexOf('=');
          return index < 0 ? [] : [line.slice(0, index).trim(), line.slice(index + 1).trim()];
        });
        if (pairs.some(([key, name]) => !key || !name) || new Set(pairs.map(([key]) => key)).size !== pairs.length) {
          fail.textContent = tr("Укажите разные ID голосов и подпись через «=».");
          return;
        }
        options.voices = Object.fromEntries(pairs);
      }
      const visibleFlags = new Set(flags.map(([check]) => check.value));
      const enabled = flags.filter(([check]) => check.checked).map(([check]) => check.value);
      if (flags.length) options.capabilities = [...(current.capabilities || []).filter((id) => !visibleFlags.has(id)), ...enabled];
    }
    save.disabled = clear.disabled = true;
    fail.textContent = '';
    try {
      await api('PUT', url, { model: id, options });
      dialog.close();
      await onSaved();
    } catch (error) {
      fail.textContent = words(error);
    } finally {
      save.disabled = false;
      clear.disabled = !Object.hasOwn(saved, model.value);
    }
  }
  model.addEventListener('change', load);
  save.addEventListener('click', () => submit(false));
  clear.addEventListener('click', () => submit(true));
  load();
}
