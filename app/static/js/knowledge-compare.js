import { api } from './api.js';
import { tr } from './i18n.js';
import { button, el, field, openDialog, words } from './ui.js';

const DOCS = 12;
const PHRASES = 8;
const fold = text => text.trim().toLowerCase().replaceAll('ё', 'е');
// Номера скрытых полей не относятся к тексту документа. Поиск не раскрывает поля.
const visible = line => fold(line.replace(/⟦•••• \d+⟧/g, '\0'));

export function sourceLines(text, phrase, context) {
  const term = fold(phrase);
  if (!term) return { text, hits: 0 };
  const lines = text.split('\n');
  const selected = [];
  let hits = 0, last = -1;
  lines.forEach((line, i) => {
    if (!visible(line).includes(term)) return;
    hits++;
    const from = Math.max(last + 1, context ? i - 1 : i);
    if (context && last >= 0 && from > last + 1) selected.push('…');
    for (let j = from; j <= Math.min(lines.length - 1, context ? i + 1 : i); j++) {
      selected.push(context ? `${j + 1} · ${lines[j]}` : lines[j]);
      last = j;
    }
  });
  return { hits, text: selected.join('\n') };
}

function counts(text, phrases) {
  const totals = phrases.map(() => 0);
  const terms = phrases.map(fold);
  for (const line of text.split('\n')) {
    const value = visible(line);
    terms.forEach((term, i) => { if (value.includes(term)) totals[i]++; });
  }
  return totals;
}

export async function compareDialog(host, sourceButton) {
  const controller = new AbortController();
  const options = { signal: controller.signal, unlock: false };
  const filter = el('input', { class: 'input', type: 'search', autocomplete: 'off' });
  const list = el('div', { class: 'project-file-picker' });
  const all = button(tr("Выбрать видимые"), { class: 'btn btn-sm', disabled: true });
  const clear = button(tr("Снять выбор"), { class: 'btn-link', disabled: true });
  const phrases = el('textarea', { class: 'input', rows: 3, maxlength: 1200, autocomplete: 'off' });
  const note = el('p', { role: 'status' }, tr("Загружаю…"));
  const picked = el('span', { class: 'muted small' });
  const run = button(tr("Сверить"), { class: 'btn btn-accent', id: 'kb-compare-run', disabled: true });
  const result = el('div');
  const dialog = openDialog(host, { id: 'kb-compare', lockSection: 'chat', title: tr("Сверить документы"),
    body: [field(tr("Поиск по базе и названию документа"), filter), el('div', { class: 'row' }, all, clear), list,
      field(tr("Фразы по одной на строку, до {0}", PHRASES), phrases),
      el('div', { class: 'row' }, run, picked), note, result], cancelText: tr("Закрыть") });
  dialog.addEventListener('close', () => controller.abort());
  const choices = [];
  const chosen = () => choices.filter(row => row.check.checked);
  const available = () => choices.filter(row => !row.label.hidden && !row.check.checked);
  function buttons() {
    const n = chosen().length, remaining = available().length;
    all.disabled = phrases.disabled || !remaining || n + remaining > DOCS;
    clear.disabled = phrases.disabled || !n;
  }
  function update() {
    const n = chosen().length;
    picked.textContent = tr("Выбрано документов: {0} из {1}", n, DOCS);
    for (const { check } of choices) check.disabled = !check.checked && n >= DOCS;
    run.disabled = !n || !phrases.value.trim();
    note.textContent = choices.length ? '' : tr("Документы не найдены");
    result.replaceChildren();
    buttons();
  }
  try {
    const { items } = await api('GET', '/api/knowledge', undefined, options);
    if (!dialog.open) return;
    for (const base of items) {
      for (const doc of base.documents) {
        const check = el('input', { type: 'checkbox' });
        const label = el('label', { class: 'check' }, check, base.name + ' · ' + doc.name);
        choices.push({ check, label, base: base.name, doc });
        list.append(label);
      }
    }
  } catch (e) { note.textContent = words(e); return; }
  const empty = el('span', { class: 'muted small', hidden: true }, tr("Документы не найдены"));
  list.append(empty);
  filter.oninput = () => {
    const term = fold(filter.value);
    for (const { label } of choices) label.hidden = !fold(label.textContent).includes(term);
    empty.hidden = choices.some(row => !row.label.hidden);
    buttons();
  };
  all.onclick = () => {
    for (const { check } of available()) check.checked = true;
    update();
  };
  clear.onclick = () => {
    for (const { check } of choices) check.checked = false;
    update();
  };
  list.onchange = phrases.oninput = update;
  filter.oninput();
  update();
  run.onclick = async () => {
    const terms = [...new Map(phrases.value.split('\n').map(s => s.trim()).filter(Boolean)
      .map(s => [fold(s), s])).values()];
    if (terms.length > PHRASES) {
      note.textContent = tr("Оставьте не больше {0} разных фраз", PHRASES);
      return;
    }
    const rows = chosen();
    const table = el('tbody');
    const missing = el('input', { type: 'checkbox' });
    const summary = el('span', { class: 'muted small' });
    missing.onchange = () => {
      let n = 0;
      for (const row of table.rows) {
        row.hidden = missing.checked && row.dataset.complete === 'true';
        if (!row.hidden) n++;
      }
      summary.textContent = tr("Показано документов: {0}", n);
    };
    result.replaceChildren(el('p', { class: 'muted small' },
      tr("Число показывает, в скольких строках есть фраза. Нажмите его, чтобы проверить источник.")),
      el('div', { class: 'row' }, el('label', { class: 'check' }, missing, tr("Только с пропусками")), summary),
      el('div', { class: 'tool-table', tabindex: 0 }, el('table', {},
        el('thead', {}, el('tr', {}, ...[tr("Документ"), ...terms].map(t => el('th', { scope: 'col' }, t)))), table)));
    run.disabled = phrases.disabled = all.disabled = clear.disabled = true;
    for (const { check } of choices) check.disabled = true;
    // По одному документу, без кэша текста. Ячейка заново запрашивает доступ к источнику.
    for (const { doc, base } of rows) {
      if (!dialog.open) return;
      note.textContent = tr("Проверяю документ {0} из {1}", table.rows.length + 1, rows.length);
      const row = el('tr', {}, el('th', { scope: 'row' }, base + ' · ' + doc.name));
      try {
        const data = await api('GET', '/api/knowledge/documents/' + encodeURIComponent(doc.id), undefined, options);
        if (!dialog.open) return;
        const totals = counts(data.text, terms);
        row.dataset.complete = String(totals.every(Boolean));
        totals.forEach((n, i) => {
          const open = sourceButton(doc, terms[i]);
          open.textContent = String(n);
          open.setAttribute('aria-label', `${doc.name} · ${terms[i]} · ${n}`);
          row.append(el('td', {}, open));
        });
      } catch (e) {
        if (!dialog.open) return;
        row.append(el('td', { colspan: terms.length, class: 'error' }, words(e)));
      }
      table.append(row);
      missing.onchange();
    }
    note.textContent = '';
    run.disabled = phrases.disabled = false;
    buttons();
    for (const { check } of choices) check.disabled = !check.checked && rows.length >= DOCS;
  };
}
