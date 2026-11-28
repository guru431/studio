import { api } from './api.js';
import { tr } from './i18n.js';
import { el, field, words } from './ui.js';

export function cleanerAccessBlock({ embedded = false, onSaved } = {}) {
  const endpoint = '/api/cleaner/manual/access';
  const address = el('input', { class: 'input', required: true, type: 'url', name: 'address', autocomplete: 'off',
    id: 'cleaner-manual-address' });
  const key = el('input', { class: 'input', required: true, type: 'password', name: 'key', autocomplete: 'new-password',
    id: 'cleaner-manual-key' });
  const save = el('button', { class: 'btn btn-accent', type: 'submit', disabled: true }, tr("Проверить и сохранить"));
  const status = el('p', { class: 'muted small', role: 'status' });
  const form = el('form', { class: 'cleaner-manual-form' }, field(tr("Адрес Cleaner"), address),
    field(tr("Личный ключ Cleaner"), key), el('div', { class: 'row' }, save), status);
  const automatic = el('p', { hidden: true });
  const help = el('p', {}, tr("Создайте ключ в Cleaner в разделе «Ключи» и выберите «Нет (только API)». Затем введите адрес Cleaner и ключ."));
  const legacy = el('details', { class: 'small', hidden: true },
    el('summary', {}, tr("Ключ для прежних диалогов")));
  const settings = el('div', { hidden: true }, help, form);
  const panel = el('section', { class: embedded ? 'manual-cleaner-settings' : 'block' },
    embedded ? null : el('h2', {}, tr("Ручная очистка")), automatic, settings, legacy,
    embedded ? el('a', { href: '#/settings/cleaner' }, tr("Все настройки Cleaner"))
      : el('a', { href: '#/cleaner' }, tr("Открыть «Очистку»")));

  function ready(data) {
    settings.hidden = false;
    automatic.hidden = !data.automatic;
    if (data.automatic) {
      automatic.textContent = data.configured ? tr("Новые диалоги используют вашу учётную запись Studio.")
        : tr("Администратору нужно разрешить адрес Cleaner в Studio.");
      legacy.hidden = !data.legacy_base_url;
      legacy.append(settings);
    }
    address.value = data.automatic ? data.legacy_base_url : data.base_url;
    key.required = !address.value;
    key.placeholder = address.value ? tr("Пустое поле сохраняет ключ") : '';
  }
  api('GET', endpoint).then(ready).catch((err) => {
    settings.hidden = false;
    status.textContent = words(err);
  })
    .finally(() => { save.disabled = false; });
  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    if (save.disabled) return;
    save.disabled = true;
    status.textContent = '';
    try {
      const data = await api('PUT', endpoint, { base_url: address.value, key: key.value });
      key.value = '';
      ready(data);
      status.textContent = tr("Ручная очистка подключена");
      onSaved?.();
    } catch (err) {
      status.textContent = words(err);
    } finally {
      save.disabled = false;
    }
  });
  return panel;
}
