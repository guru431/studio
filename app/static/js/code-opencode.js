/* Режим Antigravity и OpenCode, статусы OpenCode. Команды OpenCode — строки меню «/»
 * поля задания (code-skills.js). */
import { tr } from './i18n.js';
import { timeOnly } from './time.js';
import { el } from './ui.js';

export function opencodeView(form, { enabled, pick, changed, antigravity = false }) {
  if (!enabled) return { options: () => ({}), settings() {}, progress() {}, busy() {} };
  const modeLabel = antigravity ? tr('Режим работы') : tr('Основной агент');
  const defaultMode = antigravity ? tr('По настройкам помощника') : tr('По настройкам OpenCode');
  const mode = el('select', { id: 'code-agent-mode', class: 'chip' },
    el('option', { value: '' }, defaultMode));
  form.querySelector('.composer-opts').append(pick(modeLabel, mode));
  const status = el('p', { id: 'code-opencode-status', class: 'muted small', role: 'status', hidden: true });
  form.before(status);
  let touchedMode = false;
  mode.addEventListener('change', () => { touchedMode = true; changed(); });
  return {
    options: () => mode.value ? { agent_mode: mode.value } : {},
    settings(data) {
      const selected = mode.value;
      if (Array.isArray(data.modes)) {
        mode.replaceChildren(el('option', { value: '' }, defaultMode),
          ...data.modes.map(row => el('option', { value: row.id }, row.label || row.id)));
      }
      mode.value = touchedMode ? selected : data.agent_mode || '';
    },
    progress(data) {
      const rows = [];
      const retry = data?.retry;
      if (retry) {
        const stamp = typeof retry.next === 'string' ? Date.parse(retry.next) / 1000 : NaN;
        rows.push(tr('Повторная попытка {0}', retry.attempt) + (Number.isFinite(stamp) ? ` · ${timeOnly(stamp)}` : '')
          + (Number.isFinite(retry.status) ? ` · HTTP ${retry.status}` : ''));
      }
      const states = { started: tr('Сжимаю контекст…'), in_progress: tr('Сжимаю контекст…'),
        completed: tr('Контекст сжат'), failed: tr('Не удалось сжать контекст') };
      if (states[data?.compaction]) rows.push(states[data.compaction]);
      status.textContent = rows.join(' · ');
      status.hidden = !rows.length;
    },
    busy(value) { mode.disabled = value; },
  };
}
