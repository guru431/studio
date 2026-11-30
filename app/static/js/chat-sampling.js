import { tr } from './i18n.js';
import { icon } from './icons.js';
import { popupPanel } from './menu.js';
import { button, el, words } from './ui.js';

export const SAMPLING_FIELDS = ['temperature', 'top_p'];

export function samplingChooser({ current, offered, choose }) {
  const title = tr("Параметры ответа");
  const chip = button(icon('sliders'), { id: 'sampling-chip', class: 'chip ctl-chip', title, 'aria-label': title, hidden: true });
  const fields = [
    ['temperature', tr("Температура"), 2],
    ['top_p', tr("Доля вероятностей (top_p)"), 1],
  ].map(([key, name, max]) => {
    const input = el('input', { id: `sampling-${key}`, class: 'input', type: 'number', inputmode: 'decimal',
      min: 0, max, step: 'any', placeholder: tr("По умолчанию") });
    const label = el('label', { class: 'field' }, el('span', {}, name), input);
    return { key, input, label };
  });
  let saving = false;
  const status = el('p', { class: 'error small', 'aria-live': 'polite', hidden: true });
  const save = button(tr("Сохранить"), { id: 'sampling-save', class: 'btn btn-sm btn-accent' }, () => {
    const next = { ...current() };
    for (const { key, input } of fields) {
      if (input.disabled) continue;
      const value = input.valueAsNumber;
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

  function controls() {
    const supported = offered();
    for (const { key, input, label } of fields) {
      label.hidden = !supported.includes(key);
      input.disabled = label.hidden || saving;
    }
    reset.disabled = saving || !Object.keys(current()).length;
    save.disabled = saving || !supported.length;
  }

  function paint() {
    const supported = offered();
    chip.hidden = !supported.length;
    chip.setAttribute('aria-pressed', String(supported.some((key) => Object.hasOwn(current(), key))));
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

  panel.addEventListener('beforetoggle', (event) => {
    if (event.newState !== 'open') return;
    const value = current();
    for (const { key, input } of fields) {
      input.value = value[key] ?? '';
      input.setCustomValidity('');
    }
    status.hidden = true;
    controls();
  });
  panel.addEventListener('keydown', (event) => {
    if (event.key !== 'Enter' || event.isComposing || event.target.tagName !== 'INPUT') return;
    event.preventDefault();
    save.click();
  });
  return { chip, panel, paint, close: () => popup.close() };
}
