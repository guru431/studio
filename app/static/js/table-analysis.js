import { api } from './api.js';
import { button, el, field, words } from './ui.js';
import { tr } from './i18n.js';

const small = (title, run) => button(title, { class: 'btn btn-sm' }, run);
const names = (select, values) => select.replaceChildren(...values.map(value =>
  el('option', { value }, value || '—')));
const choice = items => el('select', { class: 'input' },
  ...items.map(([value, name]) => el('option', { value }, name)));
const selected = input => Array.from(input.selectedOptions, o => o.value).filter(Boolean);

export function grid(host, header, rows) {
  const table = el('table', {}, el('thead', {}, el('tr', {}, ...header.map(label => el('th', {}, label)))));
  const body = el('tbody');
  for (const row of rows) body.append(el('tr', {}, ...row.map(value => el('td', {}, String(value ?? '—')))));
  table.append(body);
  host.append(el('div', { class: 'tool-table', tabindex: 0 }, table));
}

function filters(host) {
  const list = el('div');
  let columns = [];
  const add = small(tr("Добавить условие"), () => {
    const column = choice(columns.map((name, i) => [i + 1, (i + 1) + ' · ' + name]));
    const op = choice([['contains', tr("Содержит")], ['not_contains', tr("Не содержит")],
      ['eq', '='], ['ne', '≠'], ['number_gte', '≥'], ['number_lte', '≤'], ['number_gt', '>'], ['number_lt', '<'],
      ['date_from', tr("С даты")], ['date_to', tr("По дату")]]);
    const value = el('input', { class: 'input', maxlength: 500 });
    op.onchange = () => { value.type = op.value.startsWith('date_') ? 'date' : 'text'; };
    const row = el('div', { class: 'block table-filter' }, field(tr("Столбец"), column),
      field(tr("Условие"), op), field(tr("Значение"), value), small(tr("Убрать"), () => {
        row.remove();
        add.disabled = false;
        list.dispatchEvent(new Event('input', { bubbles: true }));
      }));
    row.read = () => ({ column: Number(column.value), op: op.value, value: value.value });
    list.append(row);
    add.disabled = list.children.length >= 20;
    column.focus();
  });
  add.disabled = true;
  host.append(list, add);
  return {
    read: () => Array.from(list.children, row => row.read()),
    reset(values) {
      columns = values;
      list.replaceChildren();
      add.disabled = !values.length;
    },
  };
}

export function reportFields(host, inputs) {
  const { group, metric } = inputs;
  group.multiple = metric.multiple = true;
  group.size = metric.size = 3;
  const agg = choice([['', tr("Авто")], ['sum', tr("Сумма")], ['mean', tr("Среднее значение")],
    ['median', tr("Медиана")], ['min', tr("Минимум")], ['max', tr("Максимум")], ['count', tr("Количество")]]);
  const sort = choice([]);
  const order = choice([['desc', tr("По убыванию")], ['asc', tr("По возрастанию")]]);
  const chart = choice([['bar', tr("Столбчатая")], ['line', tr("График")], ['pie', tr("Круговая")], ['', tr("Без диаграммы")]]);
  host.append(field(tr("Расчёт"), agg), field(tr("Сортировка"), sort), field(tr("Порядок"), order),
    field(tr("Диаграмма"), chart));
  const tests = filters(host);
  let columns;
  const update = () => {
    const keys = [...selected(group), ...selected(metric)];
    names(sort, ['', ...(keys.length ? keys : columns)]);
  };
  group.onchange = metric.onchange = update;
  return {
    reset(values) {
      columns = values;
      names(group, ['', ...values]);
      names(metric, ['', ...values]);
      if (values.length) group.selectedIndex = 1;
      tests.reset(values);
      update();
    },
    read: () => ({ group: selected(group), metric: selected(metric), agg: agg.value, sort: sort.value,
      order: order.value, chart: chart.value, filters: tests.read() }),
  };
}

export function indexedWorkbook(box, path) {
  const root = el('details', {}, el('summary', {}, tr("Фильтры и отметки Excel")));
  const sheet = choice([]);
  const header = el('input', { class: 'input', type: 'number', min: 0, value: 0 });
  const assignee = el('input', { class: 'input', type: 'number', min: 1 });
  const checks = el('input', { class: 'input', placeholder: 'C:N', maxlength: 7 });
  const results = el('div', { role: 'status' });
  root.append(field(tr("Лист"), sheet), field(tr("Строка заголовков (0 — авто)"), header));
  const tests = filters(root);
  const search = small(tr("Показать строки"), () => load(false));
  root.append(field(tr("Столбцы отметок"), checks), field(tr("Номер столбца исполнителя"), assignee), search, results);
  box.append(root);
  let version = 0;
  let loaded = false;
  let loadingSchema = false;
  async function load(schema, page = 1) {
    const mine = ++version;
    loadingSchema = schema;
    search.disabled = true;
    results.replaceChildren('…');
    try {
      const data = await api('POST', path + '/excel', { sheet: Math.max(1, sheet.selectedIndex + 1),
        header_row: Number(header.value), page, schema_only: schema, filters: schema ? [] : tests.read(),
        assignee_column: schema ? 0 : Number(assignee.value), checks_columns: schema ? '' : checks.value.trim() });
      if (mine !== version || !root.isConnected) return;
      results.replaceChildren();
      if (schema) {
        names(sheet, data.sheets);
        sheet.value = data.sheet;
        tests.reset(data.columns);
        results.append(el('p', {}, data.columns.map((name, i) => (i + 1) + ' · ' + name).join(', ')));
        loaded = true;
        return;
      }
      const extra = checks.value.trim() ? [tr("Отметок")] : [];
      results.append(el('p', {}, tr("Строк данных") + ' · ' + data.total));
      grid(results, ['№', ...extra, ...data.columns], data.rows.map(row =>
        [row.number, ...(extra.length ? [row.checks] : []), ...row.cells]));
      if (data.assignees) grid(results, [tr("Исполнитель"), tr("Отметок"), tr("Строк данных"), '№'],
        Object.entries(data.assignees).map(([name, value]) => [name, value.checks, value.rows.length, value.rows.join(', ')]));
      if (page > 1) results.append(small(tr("Назад"), () => load(false, page - 1)));
      if (page * 50 < data.total) results.append(small(tr("Далее"), () => load(false, page + 1)));
    } catch (e) { if (mine === version) results.textContent = words(e); }
    finally { if (mine === version) { loadingSchema = false; search.disabled = false; } }
  }
  root.ontoggle = () => { if (root.open && !loaded) load(true); };
  sheet.onchange = () => { header.value = 0; load(true); };
  header.onchange = () => load(true);
  root.oninput = ({ target }) => {
    if (target === sheet || target === header || loadingSchema) return;
    version++;
    results.replaceChildren();
    search.disabled = false;
  };
}
