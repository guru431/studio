import { tr } from './i18n.js';
import { icon } from './icons.js';
import { popupPanel } from './menu.js';
import { button, el, words } from './ui.js';

export const SAMPLING_FIELDS = ['temperature', 'top_p'];
const unknown = () => tr("Сервер не сообщает");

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
    const input = key === 'reasoning_effort'
      ? el('select', { id: 'sampling-' + key, class: 'input' },
        ...['', 'low', 'medium', 'high'].map(level => el('option', { value: level }, level || tr("Как у модели"))))
      : el('input', { id: 'sampling-' + key, class: 'input', type: 'number',
        inputmode: step ? 'numeric' : 'decimal', min, max, step: step || 'any', placeholder: tr("Как у модели") });
    const info = el('small', { class: 'muted' });
    const label = el('label', { class: 'field' }, el('span', {}, name), input, info);
    return { key, input, label, info };
  });
  let saving = false;
  const status = el('p', { class: 'error small', 'aria-live': 'polite', hidden: true });
  const save = button(tr("Сохранить"), { id: 'sampling-save', class: 'btn btn-sm btn-accent' }, () => {
    const next = { ...current() };
    for (const { key, input } of fields) {
      if (input.disabled) continue;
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
    ...fields.map(({ label }) => label), status, el('div', { class: 'sampling-actions' }, reset, save));
  const popup = popupPanel(chip, panel, { label: title, side: 'above', autoFocus: false, followViewport: true });

  function visible(key, fallback) {
    const declared = metadata[key]?.supported;
    return declared === true || (declared !== false && fallback.includes(key));
  }
  function controls() {
    const supported = offered();
    for (const { key, input, label, info } of fields) {
      label.hidden = !visible(key, supported);
      info.textContent = tr("Умолчание: {0} · В ответе: {1}", metadata[key]?.default ?? unknown(), applied()?.[key] ?? unknown());
      input.disabled = label.hidden || saving;
    }
    reset.disabled = saving || !Object.keys(current()).length;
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
    const value = current();
    for (const { key, input } of fields) {
      input.value = value[key] ?? '';
      input.setCustomValidity('');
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
