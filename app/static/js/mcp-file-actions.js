import { tr } from './i18n.js';
import { api } from './api.js';
import { dateTime } from './time.js';
import { button, el, field, openDialog, words } from './ui.js';

export function retention(file) {
  if (!Object.hasOwn(file, 'expires_at')) return '';
  return file.expires_at == null ? tr("Без автоудаления") :
    tr("Автоудаление {0}", dateTime(file.expires_at, {dateStyle:'short', timeStyle:'short'}));
}

export function copyButton(host, sid, file, refresh) {
  return button(tr("Сохранить копию"), {class: 'btn btn-sm'}, () => {
    const folder = el('input', {class:'input', placeholder:tr("Корень личной папки"), maxlength:4096});
    const note = el('p', {role:'status'});
    const save = button(tr("Сохранить"), {class:'btn btn-accent'});
    const dialog = openDialog(host, {id:'mcp-save-copy', title:tr("Сохранить копию"),
      body:[el('p', {}, file.name), field(tr("Постоянная папка"), folder), note], actions:[save]});
    save.addEventListener('click', async () => {
      save.disabled = true;
      try {
        const data = await api('POST', '/api/my-files/' + sid + '/copy', {
          path:file.path, destination:folder.value.trim(), artifact_id:file.artifact_id,
        });
        note.textContent = tr("Копия сохранена в {0}", data.path);
        folder.disabled = true;
        save.remove();
        dialog.querySelector('.dialog-close').textContent = tr("Закрыть");
        refresh?.();
      } catch (error) {
        note.textContent = words(error);
        save.disabled = false;
      }
    });
  });
}
