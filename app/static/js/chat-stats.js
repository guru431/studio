import { locale, tr } from './i18n.js';
/* «Статистика» учётки (спека 2026-11-25-studio-skills-status-local-models, п. 14): ответы, токены ввода и вывода и
 * время генерации по дням (пояс учётки) и моделям за chat_info.STATS_DAYS дней — GET /api/chats/stats. Окно — из
 * строки состояния «Чата» и из «Настроек → Чат». Чисел нет ни у одного ответа группы — «—». */
import { api } from './api.js';
import { button, el, openDialog, plural, words } from './ui.js';
import { duration } from './time.js';

const DAYS = 31;                 // как chat_info.STATS_DAYS

const number = (value) => (Number.isFinite(value) ? value.toLocaleString(locale()) : '—');
// окно словами с верной формой: «31 день», «31 days»
const period = () => `${DAYS} ${plural(DAYS, [tr("день"), tr("дня"), tr("дней")])}`;

/** Окно статистики за DAYS дней (`period`). */
export async function statsDialog(host) {
  const range = el('p', { class: 'muted small' }, tr("Ответы ваших диалогов за {0} по дням и моделям", period()));
  const note = el('p', { class: 'muted small', role: 'status' }, tr("Загружаю…"));
  const groupText = el('th', { scope: 'col' }, tr("Модель"));
  const group = el('select', {}, el('option', { value: 'model' }, tr("Модель")),
    el('option', { value: 'project' }, tr("Проект")));
  const limit = el('input', { class: 'input', type: 'number', min: 0, max: 1000000000, step: 1, required: true, disabled: true });
  const limitNote = el('p', { class: 'muted small', role: 'status' });
  const saveLimit = button(tr("Сохранить"), { class: 'btn btn-sm', type: 'submit', disabled: true });
  const budgetForm = el('form', {}, el('label', {}, tr("Мягкий лимит токенов в день (0 — выключен)"), limit), saveLimit, limitNote);
  const body = el('tbody');
  const table = el('table', { class: 'code-usage-days chat-stats-table', hidden: true },
    el('thead', {}, el('tr', {}, el('th', { scope: 'col' }, tr("День")), groupText,
      ...[tr("Ответы"), tr("Ввод"), tr("Вывод"), tr("Время генерации")]
      .map((name) => el('th', { scope: 'col' }, name)))), body);
  const dialog = openDialog(host, { id: 'chat-stats-dialog', title: tr("Статистика"), cancelText: tr("Закрыть"),
    body: [range, el('label', {}, tr("Группировка"), group), budgetForm, note, el('div', { class: 'chat-stats-scroll' }, table)] });
  let reading = 0;
  async function load(updateLimit = true) {
    const revision = ++reading;
    const by = group.value;
    note.classList.remove('error');
    try {
      const { days, budget } = await api('GET', `/api/chats/stats?days=${DAYS}&by=${by}&budget=true`);
      if (!dialog.open || revision !== reading) return;
      if (updateLimit) limit.value = String(budget.tokens);
      limit.disabled = saveLimit.disabled = false;
      limitNote.textContent = budget.reached ? tr("Достигнут мягкий лимит: учтено {0} из {1} токенов за сегодня.",
        number(budget.used), number(budget.tokens)) : tr("Учтено токенов за сегодня: {0}", number(budget.used));
      limitNote.classList.toggle('error', budget.reached);
      groupText.textContent = by === 'model' ? tr("Модель") : tr("Проект");
      range.textContent = by === 'model' ? tr("Ответы ваших диалогов за {0} по дням и моделям", period())
        : tr("Ответы ваших диалогов за {0} по дням и проектам", period());
      note.textContent = days.length ? '' : tr("За {0} ответов нет", period());
      note.hidden = !!days.length;
      table.hidden = !days.length;
      body.replaceChildren(...days.map((row) => el('tr', {},
        el('td', {}, new Date(`${row.date}T12:00:00`).toLocaleDateString(locale(), { day: 'numeric', month: 'short' })),
        el('td', { class: 'chat-stats-model' }, row[by] || (by === 'project' ? tr("Без проекта") : '—')),
        el('td', {}, number(row.answers)), el('td', {}, number(row.in)), el('td', {}, number(row.out)),
        el('td', {}, Number.isFinite(row.gen_ms) ? duration(row.gen_ms) : '—'))));
    } catch (err) {
      if (!dialog.open || revision !== reading) return;
      note.textContent = words(err);
      note.hidden = false;
      note.classList.add('error');
    }
  }
  group.addEventListener('change', () => load(false));
  budgetForm.addEventListener('submit', async (event) => {
    event.preventDefault();
    const tokens = limit.valueAsNumber;
    if (!Number.isSafeInteger(tokens) || tokens < 0 || tokens > 1000000000) return;
    limit.disabled = saveLimit.disabled = group.disabled = true;
    try {
      await api('PUT', '/api/chats/stats/budget', { tokens });
      await load();
    } catch (err) {
      limitNote.textContent = words(err);
      limitNote.classList.add('error');
    } finally {
      limit.disabled = saveLimit.disabled = group.disabled = false;
    }
  });
  await load();
  return dialog;
}

/** Блок «Статистика» в «Настройках → Чат»: кнопка того же окна. */
export function statsBlock(host) {
  return el('section', { class: 'block', id: 'chat-stats-settings' },
    el('h2', {}, tr("Статистика")),
    el('p', { class: 'muted small' }, tr("Ответы, токены и время генерации ваших диалогов за {0}", period())),
    button(tr("Показать статистику"), { class: 'btn' }, () => statsDialog(host)));
}
