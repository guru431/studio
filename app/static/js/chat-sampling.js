import { tr } from './i18n.js';
import { icon } from './icons.js';
import { popupPanel } from './menu.js';
import { button, el, words } from './ui.js';

export const SAMPLING_FIELDS = ['temperature', 'top_p'];
const EFFORT_LEVELS = ['low', 'medium', 'high'];
const unknown = () => tr("Сервер не сообщает");
const defaultLabels = {
  automatic: () => tr("Вычисляется сервером"),
  template: () => tr("По шаблону модели"),
  unlimited: () => tr("Без отдельного лимита"),
};

export function samplingChooser({ current, offered, choose, describe, applied, identity }) {
  const title = tr("Параметры ответа");
  const chip = button(icon('sliders'), { id: 'sampling-chip', class: 'chip ctl-chip', title, 'aria-label': title, hidden: true });
  let metadata = {};
  let generation = 0;
  let source = '';
  const fields = [
    ['temperature', tr("Температура"), 0, 2],
    ['top_p', tr("Доля вероятностей (top_p)"), 0, 1],
    ['top_k', 'top_k', -1, null, 1],
    ['min_p', 'min_p', 0, 1],
    ['thinking_token_budget', tr("Бюджет токенов рассуждения"), 0, null, 1],
    ['reasoning_effort', tr("Уровень рассуждения")],
  ].map(([key, name, min, max, step]) => {
    const id = 'sampling-' + key;
    const inputAttrs = { id, class: 'input', 'aria-describedby': `${id}-info` };
    const inherited = key === 'reasoning_effort' ? el('option', { disabled: true, value: '' }, unknown()) : null;
    const input = inherited
      ? el('select', inputAttrs, inherited, ...EFFORT_LEVELS.map(level => el('option', { value: level }, level)))
      : el('input', { ...inputAttrs, type: 'number', inputmode: step ? 'numeric' : 'decimal', min, max,
        step: step || 'any', placeholder: unknown() });
    const info = el('small', { id: `${id}-info`, class: 'muted' });
    const resetField = button(icon('refresh'), { id: `sampling-reset-${key}`, class: 'icon-btn', title: tr("Сбросить"),
      'aria-label': tr("Сбросить параметр «{0}»", name) }, () => {
      field.mode = 'reset';
      input.setCustomValidity('');
      controls();
      input.focus({ preventScroll: true });
    });
    const container = el('div', { class: 'field' }, el('label', { for: id }, name),
      el('div', { class: 'sampling-control' }, input, resetField), info);
    const field = { key, input, inherited, container, info, resetField, mode: null };
    input.addEventListener('input', () => {
      field.mode = 'edit';
      input.setCustomValidity('');
      controls();
    });
    return field;
  });
  let saving = false;
  const status = el('p', { class: 'error small', 'aria-live': 'polite', hidden: true });
  const save = button(tr("Сохранить"), { id: 'sampling-save', class: 'btn btn-sm btn-accent' }, () => {
    const next = { ...current() };
    for (const { key, input, mode } of fields) {
      if (input.disabled || !mode) continue;
      if (mode === 'reset') {
        delete next[key];
        continue;
      }
      const value = key === 'reasoning_effort' ? input.value : input.valueAsNumber;
      input.setCustomValidity(key === 'top_p' && value === 0 ? tr("Введите число больше нуля") : '');
      if (!input.reportValidity()) return;
      if (input.value) next[key] = value;
      else delete next[key];
    }
    persist(next);
  });
  const reset = button(tr("Сбросить"), { id: 'sampling-reset', class: 'btn btn-sm' }, () => persist({}));
  const panel = el('div', { id: 'sampling-panel', class: 'sampling-panel' },
    ...fields.map(({ container }) => container), status, el('div', { class: 'sampling-actions' }, reset, save));
  const popup = popupPanel(chip, panel, { label: title, side: 'above', autoFocus: false, followViewport: true });

  function visible(key, fallback) {
    const declared = metadata[key]?.supported;
    return declared === true || (declared !== false && fallback.includes(key));
  }
  function controls() {
    const supported = offered();
    const overrides = current();
    const last = applied();
    for (const { key, input, inherited, container, info, resetField, mode } of fields) {
      container.hidden = !visible(key, supported);
      const { default: standard, default_mode: defaultMode } = metadata[key] ?? {};
      const standardLabel = standard ?? (Object.hasOwn(defaultLabels, defaultMode) ? defaultLabels[defaultMode]() : unknown());
      if (inherited) {
        inherited.hidden = EFFORT_LEVELS.includes(standard);
        inherited.value = inherited.hidden ? '' : standard ?? '';
        inherited.textContent = standardLabel;
      } else input.placeholder = standardLabel;
      if (mode !== 'edit') {
        const value = (mode === 'reset' ? standard : overrides[key] ?? standard) ?? '';
        if (input.value !== String(value)) input.value = value;
      }
      info.textContent = tr("Умолчание: {0} · В ответе: {1}", standardLabel, last?.[key] ?? unknown());
      input.disabled = container.hidden || saving;
      resetField.disabled = input.disabled || mode === 'reset' || (mode !== 'edit' && !Object.hasOwn(overrides, key));
    }
    reset.disabled = saving || !Object.keys(overrides).length;
    save.disabled = saving || !fields.some(({ key }) => visible(key, supported));
  }

  function paint() {
    if (source !== identity()) {
      source = identity();
      generation++;
      metadata = {};
      popup.close();
    }
    const supported = offered();
    chip.hidden = !supported.length;
    chip.setAttribute('aria-pressed', String(Object.keys(current()).some(key => visible(key, supported))));
    if (chip.hidden) popup.close();
    controls();
  }

  async function persist(next) {
    if (saving) return;
    saving = true;
    status.hidden = true;
    controls();
    try {
      await choose(next);
      popup.close(popup.isOpen());
    } catch (err) {
      status.textContent = words(err);
      status.hidden = false;
    } finally {
      saving = false;
      paint();
    }
  }

  panel.addEventListener('beforetoggle', async (event) => {
    if (event.newState !== 'open') return;
    for (const field of fields) {
      field.mode = null;
      field.input.setCustomValidity('');
    }
    status.hidden = true;
    controls();
    const mine = ++generation;
    try {
      const spec = await describe();
      if (mine === generation) metadata = spec || {};
    } catch { if (mine === generation) metadata = {}; }
    if (mine === generation) controls();
  });
  panel.addEventListener('keydown', (event) => {
    if (event.key !== 'Enter' || event.isComposing || event.target.tagName !== 'INPUT') return;
    event.preventDefault();
    save.click();
  });
  return { chip, panel, paint, close: () => popup.close() };
}
