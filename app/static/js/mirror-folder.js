import { tr } from './i18n.js';
import { api } from './api.js';
import { button, computerPin, el, field, openDialog, words } from './ui.js';

/** Смена папки копии из окна проекта и из общих настроек зеркал. */
export function mirrorFolder(host, item, current, saved, signal) {
  const endpoint = `/api/code/mirrors/${item.id}/folder`;
  const controller = new AbortController();
  const request = (method, path, body) => api(method, path, body, { signal: controller.signal });
  const select = el('select', { class: 'input', disabled: true });
  const chosen = el('p', { class: 'muted small mirror-selected-folder' });
  const pin = computerPin({ 'aria-label': tr("PIN компьютера") });
  const unlock = button(tr("Открыть"));
  const pinBox = el('div', { class: 'row', hidden: true }, pin, unlock);
  const note = el('p', { class: 'status', role: 'status' });
  const save = button(tr("Сохранить"), { class: 'btn btn-accent', id: 'mirror-folder-save', disabled: true });
  const dialog = openDialog(host, { id: 'mirror-folder-dialog', title: tr("Изменить папку зеркала"), actions: [save],
    signal, body: [el('p', { class: 'muted small mirror-selected-folder' }, current), pinBox,
      field(tr("Новая папка проекта"), select), chosen, note] });
  dialog.addEventListener('close', () => controller.abort(), { once: true });
  let folders = [];

  function tell(text, error = false) {
    note.textContent = text;
    note.classList.toggle('error', error);
  }

  function selected() {
    chosen.textContent = folders.find((item) => item.project === select.value)?.folder || '';
    save.disabled = select.disabled || !pinBox.hidden || !select.value;
  }

  function refused(error) {
    if (!dialog.open || controller.signal.aborted) return;
    if (error.code === 'closed' || error.code === 'pin_needed') {
      pinBox.hidden = false;
      pin.focus();
      tell(tr("Введите PIN компьютера, чтобы проверить папки зеркала."));
    } else tell(words(error), true);
  }

  async function load() {
    select.disabled = true;
    selected();
    tell(tr("Проверяю папки проектов…"));
    try {
      const result = await request('GET', endpoint);
      folders = result.items;
      const option = (item) => el('option', { value: item.project }, item.folder);
      const groups = [["repository", tr("Тот же Git-репозиторий")], ["name", tr("Совпадает имя папки")],
        [null, tr("Остальные папки")]];
      select.replaceChildren(el('option', { value: '' }, tr("Выберите проект")), ...groups.flatMap(([match, label]) => {
        const matching = folders.filter((item) => item.match === match);
        return matching.length ? [el('optgroup', { label }, ...matching.map(option))] : [];
      }));
      select.disabled = !folders.length;
      tell(!result.complete ? tr("Часть папок проектов недоступна.") : folders.length ? ''
        : tr("Добавьте родительскую папку проекта в настройки моста на этом компьютере."));
    } catch (error) {
      refused(error);
    } finally {
      selected();
    }
  }

  async function openComputer() {
    if (!pin.value || unlock.disabled) return;
    const value = pin.value;
    pin.value = '';
    unlock.disabled = true;
    try {
      await request('POST', `/api/code/agents/${item.agent ?? item.destination}/open`, { pin: value });
      pinBox.hidden = true;
      await load();
    } catch (error) {
      refused(error);
    } finally {
      unlock.disabled = false;
    }
  }
  unlock.addEventListener('click', openComputer);
  pin.addEventListener('keydown', (event) => {
    if (event.key === 'Enter' && !event.isComposing) openComputer();
  });
  select.addEventListener('change', selected);
  save.addEventListener('click', async () => {
    select.disabled = true;
    selected();
    try {
      const changed = await request('PUT', endpoint, { project: select.value });
      dialog.close();
      saved(changed);
    } catch (error) {
      refused(error);
    } finally {
      select.disabled = false;
      selected();
    }
  });
  load();
}
