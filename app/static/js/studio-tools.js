/* Short, explicit user actions. No model or MCP receives the selected files or service credentials. */
import { api } from './api.js';
import { button, el, field, openDialog, words } from './ui.js';
import { tr } from './i18n.js';
import { computer, local as l, printFile, printText, records } from './document-actions.js';
import { mediaTask, faceEditor } from './tool-media.js';

const tools = [
  [l('Документы и почта', 'Documents and mail'), [
    ['slides', l('Презентация из текста или документа', 'Slides from text or a document'), 'doc text'],
    ['fill', l('Протокол по шаблону Word', 'Word minutes template'), 'template text'],
    ['merge', l('Word по строкам Excel', 'Mail merge from Excel'), 'template xlsx sheet'],
    ['compare', l('Сравнить версии с правками Word', 'Compare with Word revisions'), 'doc second'],
    ['convert', l('Конвертировать документ или книгу', 'Convert document or book'), 'doc target'],
    ['mail', l('Письмо и вложения', 'Email and attachments'), 'mail'],
    ['unpack', l('Распаковать архив', 'Unpack archive'), 'archive'],
    ['extract', l('Прочитать документ или книгу', 'Read document or book'), 'doc'],
    ['print', l('Печать файла или текста', 'Print file or text'), 'print text']]],
  [l('Таблицы', 'Spreadsheets'), [
    ['table', l('Excel из списка или текста', 'Excel from text or list'), 'doc text delimiter'],
    ['inspect', l('Структура и строки Excel', 'Excel structure and rows'), 'xlsx sheet'],
    ['report', l('Группировка, топ и диаграмма', 'Groups, ranking and chart'), 'xlsx sheet group metric top']]],
  [l('Видео, фото и субтитры', 'Video, photo and subtitles'), [
    ['video-info', l('Сведения о ролике YouTube', 'YouTube video details'), 'url'],
    ['youtube', l('Субтитры YouTube в TXT и SRT', 'YouTube subtitles as TXT and SRT'), 'url'],
    ['subtitles', l('Правка и переразбивка SRT', 'Edit and reflow SRT'), 'srt text width'],
    ['probe', l('Сведения о медиафайле', 'Media file details'), 'media'],
    ['track', l('Заменить, добавить или смешать звук', 'Replace, add or mix sound'), 'video audio mix'],
    ['dub', l('Перевести видео с озвучкой', 'Dub a video in Russian'), 'video url startSec length mix'],
    ['face', l('Заменить лицо', 'Replace face'), 'portrait photo']]],
  [l('База знаний', 'Knowledge bases'), [
    ['person', l('Сводка по сотруднику', 'Employee summary'), 'person'],
    ['connections', l('Связи человека', 'Person connections'), 'person'],
    ['meetings', l('Последние встречи', 'Recent meetings'), 'filter start end'],
    ['deadlines', l('Сроки и личные отметки', 'Deadlines and personal status'), 'filter start end line_only']]],
  [l('Поиск и справка', 'Search and reference'), [
    ['books', l('Книги Project Gutenberg', 'Project Gutenberg books'), 'query'],
    ['torrents', l('Торренты Internet Archive', 'Internet Archive torrents'), 'query'],
    ['rates', l('Курс ЦБ РФ', 'Bank of Russia exchange rates'), 'currency start'],
    ['calendar', l('Производственный календарь России', 'Russian working calendar'), 'start end hours'],
    ['help', tr("Что умеет Studio"), '']]],
  [l('МТС Бизнес', 'MTS Business'), [
    ['balance', l('Баланс', 'Balance'), 'number'],
    ['packages', l('Остатки пакетов', 'Allowances'), 'number'],
    ['charges', l('Начисления', 'Current charges'), 'number'],
    ['payments', l('Платежи', 'Payments'), 'number start end'],
    ['statement', l('Детализация', 'Statement'), 'number start end excel'],
    ['plan', l('Тариф', 'Plan'), 'number'],
    ['services', l('Подключённые услуги', 'Active services'), 'number'],
    ['structure', l('Договоры и счета', 'Contracts and accounts'), ''],
    ['delivery', l('Доставка счетов', 'Bill delivery'), 'account'],
    ['promise', l('Доступные обещанные платежи', 'Available promised payments'), 'account'],
    ['status', l('Статус заявки', 'Request status'), 'event start end'],
    ['blocks', l('Блокировки номера', 'Line restrictions'), 'number'],
    ['codes', l('Коды ошибок', 'Error codes'), 'code'],
  ].map(([key, title, keys]) => ['mts-' + key, title, key === 'codes' ? keys : (keys + ' token').trim()])],
];

export const toolTitles = new Map(tools.flatMap(([, ops]) => ops.map(([key, title]) => [key, title])));
const external = new Set(['books', 'torrents', 'calendar', 'rates', 'youtube', 'video-info', 'dub']);

export function toolAllowed(key, restricted) {
  return toolTitles.has(key) && !(restricted && (key.startsWith('mts-') || external.has(key)));
}

const labels = {
  line_only: l('Только строка поручения', 'Task line only'), delimiter: l('Разделитель', 'Delimiter'),
  doc: l('Документ', 'Document'), second: l('Новая версия', 'New version'), template: l('Шаблон DOCX', 'DOCX template'),
  sheet: l('Имя листа (по умолчанию первый)', 'Sheet name (first by default)'), group: l('Группировать по столбцу', 'Group by column'),
  metric: l('Столбец суммы (пусто для количества)', 'Sum column (blank to count)'), top: l('Первые строки', 'Top rows'),
  width: l('Знаков в строке', 'Characters per line'), text: l('Текст', 'Text'), target: l('Формат результата', 'Output format'),
  url: 'YouTube URL', query: l('Название или автор', 'Title or author'), person: l('Фамилия', 'Last name'),
  filter: l('Содержит', 'Contains'), start: l('С даты', 'From date'), end: l('По дату', 'Through date'),
  hours: l('Часов в неделю', 'Hours per week'), currency: l('Валюта (например, USD)', 'Currency (e.g. USD)'),
  token: 'MTS Business API · access_token', number: l('Телефон (7…)', 'Phone (7…)'), account: l('Лицевой счёт', 'Account number'),
  code: l('Код ошибки', 'Error code'), event: 'EventID / messageId', excel: l('Скачать Excel', 'Download Excel'),
  media: l('Медиафайл', 'Media file'), video: l('Видео', 'Video'), audio: l('Новая дорожка', 'New track'),
  startSec: l('Начало в секундах', 'Start in seconds'), length: l('Длительность в секундах', 'Duration in seconds'),
  mix: l('Звуковая дорожка', 'Audio track'), portrait: l('Своё лицо', 'Your portrait'), photo: l('Целевое фото', 'Target photo'),
  print: 'PDF, JPG, PNG, TXT', archive: 'ZIP, TAR, 7z', mail: 'EML, MSG',
};
const accept = { doc: '', second: '', template: '.docx', xlsx: '.xlsx', mail: '.eml,.msg', srt: '.srt',
  archive: '.zip,.tar,.7z,.tgz,.tar.gz', print: '.pdf,.jpg,.jpeg,.png,.txt', video: 'video/*', audio: 'audio/*',
  media: 'video/*,audio/*', portrait: 'image/*', photo: 'image/*' };
const initial = { width: 42, top: 10, startSec: 0, length: '', hours: 40 };
const options = { target: 'pdf docx xlsx pptx txt odt ods odp csv rtf epub fb2 mobi azw3'.split(' '),
  mix: ['replace', 'mix', 'add'] };
const hints = {
  slides: l('Загрузите файл или введите текст. Начните заголовки с #.', 'Upload a file or enter text. Start headings with #.'),
  table: l('Вставьте список или строки с разделителем (табуляция, запятая, точка с запятой).', 'Paste a list or tab, comma or semicolon separated rows.'),
  fill: l('Поля {{Дата}}, {{Решения}}, {{Задачи}}, {{Ответственные}}, {{Сроки}} заполняются по строкам «Поле: значение».',
          'Use one Field: value per line for Word placeholders such as {{Date}} and {{Decisions}}.'),
  merge: l('В первой строке листа укажите имена полей {{…}} без скобок.', 'First row contains {{…}} field names without braces.'),
  convert: l('Office внутри одного типа и в PDF, книги EPUB, FB2, MOBI, AZW3 и PDF. DjVu в PDF с распознаванием. Между типами переносится текст.',
    'Office within a format family and to PDF, EPUB, FB2, MOBI, AZW3 and PDF books. DjVu to searchable PDF. Cross-family conversion transfers text.'),
  print: l('Выберите принтер, страницы и число копий в окне печати. Для PDF нажмите «Печать» в просмотрщике.',
    'Select printer, pages and copies in the print dialog. For PDF use Print in the viewer.'),
  subtitles: l('Загрузите SRT, поправьте текст ниже. Для перевода с исходными таймингами откройте «Перевод».',
    'Load SRT and edit below. Use Translate to keep original timestamps.'),
  dub: l('Выберите файл или укажите ссылку. Будут использованы подключения по умолчанию для расшифровки, перевода и чтения. Оставьте окно открытым.',
    'Select a file or enter a URL. Uses default transcription, translation and speech services. Keep this window open.'),
  connections: l('Совместные упоминания в соседних строках. Сверяйте имена, встречи и объекты с источником.',
    'Co-occurrences on adjacent lines. Verify names, meetings and sites in the source.'),
  deadlines: l('Поиск по строкам со словом «срок», «до» или «дедлайн» и датой ДД.ММ.ГГГГ или ГГГГ-ММ-ДД.',
    'Searches for due dates on lines with a deadline keyword and DD.MM.YYYY or YYYY-MM-DD.'),
  meetings: l('Поиск по датам встреч, протоколов и совещаний в тексте и именах файлов.', 'Looks for dated meetings in text and filenames.'),
  face: l('Загрузите две фотографии с согласия изображённых людей. Дальше отметьте глаза и рот.', 'Use photos with consent. Then mark eyes and mouth.'),
};

const BASE = '/api/my-files/tools';
const small = (title, run) => button(title, { type: 'button', class: 'btn btn-sm' }, run);

function control(key) {
  if (key === 'delimiter') return el('select', { class: 'input' },
    ...[['', l('Авто', 'Auto')], ['\t', l('Табуляция', 'Tab')], [',', ','], [';', ';'], ['|', '|']]
      .map(([value, name]) => el('option', { value }, name)));
  if (key in accept) return el('input', { type: 'file', class: 'input', accept: accept[key] });
  if (key === 'text') return el('textarea', { class: 'input', rows: 5 });
  if (key in options) return el('select', { class: 'input' }, ...options[key].map(value =>
    el('option', { value }, ({ replace: l('Заменить', 'Replace'), mix: l('Смешать', 'Mix'), add: l('Добавить', 'Add') })[value] || value.toUpperCase())));
  const type = key in initial ? 'number' : ['start', 'end'].includes(key) ? 'date'
    : key === 'token' ? 'password' : ['excel', 'line_only'].includes(key) ? 'checkbox' : 'text';
  return el('input', { type, class: ['excel', 'line_only'].includes(key) ? '' : 'input', value: initial[key], autocomplete: 'off' });
}

function prefill(inputs, files) {
  const remaining = files.slice();
  for (const input of Object.values(inputs)) {
    if (input.type !== 'file') continue;
    const index = remaining.findIndex(file => !input.accept || input.accept.split(',').some(type =>
      type.endsWith('/*') ? file.type.startsWith(type.slice(0, -1)) : file.name.toLowerCase().endsWith(type)));
    if (index < 0) continue;
    const transfer = new DataTransfer();
    transfer.items.add(remaining.splice(index, 1)[0]);
    input.files = transfer.files;
    input.dispatchEvent(new Event('change'));
  }
}

export function studioTools(host, { attach, start = 'slides', restricted = false, text = '', project,
  quick, files = [], ask, books, inline } = {}) {
  if (!inline && !toolAllowed(start, restricted)) return;
  const selector = el('select', { id: inline ? null : 'tool-operation', class: 'input' });
  if (inline) selector.append(el('option', { value: '' }, inline.label));
  const panels = new Map();
  for (const [label, ops] of tools) {
    const group = el('optgroup', { label });
    for (const [key, title, fields] of ops) {
      if (!toolAllowed(key, restricted)) continue;
      if (inline && !inline.keys.includes(key)) continue;
      if (quick?.alternative && key !== start && key !== quick.alternative) continue;
      group.append(el('option', { value: key }, title));
      panels.set(key, fields.split(' ').filter(Boolean));
    }
    if (group.children.length) selector.append(group);
  }
  selector.value = start;
  const fields = el('div');
  const status = el('p', { role: 'status' });
  const result = el('div', { class: 'tool-result' });
  const run = button('', { class: 'btn btn-accent', id: inline ? null : 'tool-run' });
  const dialog = inline ? host : openDialog(host, { id: 'studio-tools', title: quick?.title || tr("Встроенные инструменты"),
    body: [field(l('Действие', 'Action'), selector), fields, status, result], actions: [run], cancelText: tr("Закрыть") });
  let inputs;
  let controller = new AbortController();
  let signal = controller.signal;
  const urls = [];
  let version = 0;
  fields.addEventListener('input', () => { version++; clear(); });
  function clear() {
    urls.splice(0).forEach(url => URL.revokeObjectURL(url));
    result.replaceChildren();
    status.textContent = '';
  }
  const dispose = () => { controller.abort(); clear(); fields.replaceChildren(); };
  const stop = small(tr("Остановить"), () => controller.abort());
  stop.hidden = true;
  if (inline) {
    host.append(field(l('Действие', 'Action'), selector), fields, status, result, stop);
    inline.signal.addEventListener('abort', dispose, { once: true });
  } else dialog.onclose = dispose;
  selector.onchange = () => {
    version++;
    clear();
    const key = selector.value;
    if (quick) dialog.querySelector('h2').textContent = key === start || quick.alternative ? quick.title : toolTitles.get(key);
    run.textContent = key === 'extract' ? tr("Показать текст") : key === 'inspect' ? tr("Показать структуру")
      : ['books', 'torrents', 'person', 'connections', 'meetings', 'deadlines'].includes(key) ? tr("Найти") : l('Выполнить', 'Run');
    inputs = {};
    fields.replaceChildren();
    if (inline) {
      inline.change(key);
      if (!key) return;
    }
    const hint = key.startsWith('mts-') ? l('МТС Бизнес API. Только чтение. Токен действует в этом окне, Studio его не сохраняет.',
      'Read-only MTS Business API. Studio does not store the token.') : hints[key];
    if (hint) fields.append(el('p', { class: 'muted small' }, hint));
    if (key === 'books' || key === 'torrents') fields.append(el('p', { class: 'muted small' },
      l('Запрос будет отправлен в открытый каталог', 'Query will be sent to the public catalog') +
        ' · ' + (key === 'books' ? 'Gutendex' : 'Internet Archive')));
    for (const name of panels.get(key)) {
      if (name === 'url' && inline) {
        inputs.url = inline.url;
        continue;
      }
      const input = inputs[name] = key === 'report' && ['sheet', 'group', 'metric'].includes(name)
        ? el('select', { class: 'input' }) : control(name);
      const label = name === 'start' && key === 'rates' ? l('На дату', 'As of')
        : name === 'text' && key === 'fill' ? l('Черновик протокола', 'Minutes draft') : labels[name] || name.toUpperCase();
      fields.append(field(label, input));
    }
    if (inputs.text) inputs.text.value = text;
    if (inputs.srt) inputs.srt.onchange = async () => {
      const target = inputs.text;
      const file = inputs.srt.files[0];
      if (file) {
        const content = await file.text();
        if (target === inputs.text && inputs.srt.files[0] === file) target.value = content;
      }
    };
    if (key === start && quick) {
      if (quick.id === 'convert-book') {
        inputs.doc.accept = '.epub,.fb2,.mobi,.azw3,.pdf';
        inputs.target.value = 'epub';
        inputs.doc.onchange = () => {
          const suffix = inputs.doc.files[0]?.name.split('.').pop().toLowerCase();
          if (suffix === inputs.target.value) inputs.target.value = suffix === 'epub' ? 'azw3' : 'epub';
        };
      } else if (quick.id === 'djvu') {
        inputs.doc.accept = '.djvu';
        inputs.target.value = 'pdf';
        inputs.target.disabled = true;
      }
      if (key === 'books' && quick.id === 'get-book') {
        if (books?.results) showBooks(books.results);
        else fields.append(el('p', { class: 'muted small' },
          tr("Сначала найдите книгу, затем выберите «Получить EPUB» у нужного номера.")));
      }
      if (key === 'deadlines' && quick.id === 'mark-deadline') fields.append(el('p', { class: 'muted small' },
        tr("Найдите срок. Поставьте отметку о выполнении или снимите её, чтобы вернуть задачу в работу.")));
      if (ask && (key === 'extract' || key === 'inspect')) {
        const input = inputs.doc || inputs.xlsx;
        const prepare = small(key === 'extract' ? tr("Подготовить пересказ в чате") : tr("Подготовить анализ в чате"), () => {
          ask(input.files[0], key === 'extract' ? tr("Кратко изложи документ. Выдели главное и выводы.")
            : tr("Проанализируй таблицу. Опиши структуру, итоги и выводы."));
          dialog.close();
        });
        prepare.disabled = true;
        input.onchange = () => { prepare.disabled = !input.files.length; };
        fields.append(prepare);
      }
      if (files.length && typeof DataTransfer === 'function') prefill(inputs, files);
    }
    if (key === 'report') {
      const { xlsx, sheet, group, metric } = inputs;
      const choices = (control, names) => control.replaceChildren(...names.map(name => el('option', { value: name }, name)));
      async function inspect(reload) {
        const mine = ++version;
        const file = xlsx.files[0];
        if (reload) choices(sheet, []);
        choices(group, []);
        choices(metric, []);
        if (!file) return;
        try {
          if (reload) {
            const data = await fileRequest('sheets', [file], {});
            if (version !== mine) return;
            choices(sheet, data.sheets);
          }
          const data = await fileRequest('inspect', [file], { sheet: sheet.value });
          if (version !== mine) return;
          choices(group, data.columns);
          choices(metric, ['', ...data.columns]);
          status.textContent = l('Строк данных', 'Data rows') + ' · ' + data.rows;
        } catch (e) { if (version === mine) status.textContent = words(e); }
      }
      xlsx.onchange = () => inspect(true);
      sheet.onchange = () => inspect(false);
      if (xlsx.files.length) inspect(true);
    }
    if (['table', 'report', 'fill'].includes(key)) {
      const preview = small(l('Предпросмотр', 'Preview'), async () => {
        if (run.disabled) return;
        clear();
        preview.disabled = true;
        const mine = ++version;
        try { await process(key, true); }
        catch (e) { if (version === mine) status.textContent = words(e); }
        finally { preview.disabled = false; }
      });
      fields.append(preview);
    }
    run.hidden = key === 'help';
    if (run.hidden) {
      fields.append(el('p', {}, l('Выберите действие в списке. Доступ к файлам и базам знаний зависит от вашей учётной записи.',
        'Choose an action from the list. Access to files and knowledge bases depends on your account.')));
      fields.append(el('p', {}, l('Папки, результаты и ссылки доступны в «Моих файлах», задания — в панели «В работе», базы — в «Знаниях». Доступ к файлу по ссылке не даёт прав на базу знаний.',
        'Open My files for folders, results and links, In progress for jobs, and Knowledge for available bases. A file link gives no access to the knowledge base.')));
      fields.append(el('p', {}, l('Расшифровка, озвучка, перевод, сканы, изображения и видео открываются в своих разделах. Для моделей нужны подключения. В защищённом чате внешние запросы ограничены.',
        'Transcription, speech, translation, scans, images and video have dedicated sections. Models require connections. Protected chats restrict external queries.')));
      for (const [label, ops] of tools) fields.append(el('details', {}, el('summary', {}, label),
        ...ops.filter(([id]) => panels.has(id)).map(([id, title]) => small(title, () => { selector.value = id; selector.onchange(); }))));
    }
  };
  function offer(blob, name) {
    if (signal.aborted) return;
    const url = URL.createObjectURL(blob);
    urls.push(url);
    const file = new File([blob], name.split('/').pop(), { type: blob.type });
    const row = el('div', { class: 'row' }, el('a', { class: 'btn btn-sm', download: file.name, href: url }, name));
    if (attach && /\.(txt|csv|tsv|pdf|docx|xlsx|pptx|epub|fb2|eml|msg|srt|md|png|jpe?g|webp)$/i.test(file.name)) {
      row.append(small(l('В чат', 'Attach'), () => { attach([file]); dialog.close(); }));
    }
    if (project) row.append(small(l('В проект', 'Save to project'), async () => {
        try {
          const report = await project([{ name, file }]);
          if (report) status.textContent = report.saved.length ? tr("Сохранено")
            : [...report.failed, ...report.unsent].join(', ');
        }
      catch (err) { status.textContent = words(err); }
    }));
    if (!restricted) row.append(small(tr("На ПК"), () => computer(dialog, [{ name, blob }])));
    result.append(row);
    return { name, file };
  }

  function show(data) {
    result.append(el('pre', { class: 'kb-source-text' }, typeof data === 'string' ? data : JSON.stringify(data, null, 2)));
  }

  function grid(header, rows) {
    const table = el('table', {}, el('thead', {}, el('tr', {}, ...header.map(label => el('th', {}, label)))));
    const body = el('tbody');
    for (const row of rows) body.append(el('tr', {}, ...row.map(value => el('td', {}, String(value ?? '—')))));
    table.append(body);
    result.append(el('div', { class: 'tool-table', tabindex: 0 }, table));
  }

  function present(key, data) {
    if (key === 'calendar') {
      grid([l('Рабочих дней', 'Work days'), l('Выходных', 'Days off'), l('Норма часов', 'Working hours')],
        [[data.working_days, data.days_off.length, data.hours]]);
      for (const [title, list] of [[l('Сокращённые', 'Short days'), data.short_days], [l('Выходные', 'Days off'), data.days_off]]) {
        result.append(el('details', {}, el('summary', {}, title), el('p', {}, list.join(', ') || '—')));
      }
    } else if (key === 'rates') {
      result.append(el('p', {}, l('Банк России', 'Bank of Russia') + ' · ' + data.date));
      grid([l('Валюта', 'Currency'), l('Номинал', 'Units'), 'RUB'],
        Object.entries(data.rates).map(([code, rate]) => [code, rate.nominal, rate.rub]));
    } else if (key === 'inspect') {
      result.append(el('p', {}, l('Строк данных', 'Data rows') + ' · ' + data.rows));
      grid(data.columns, data.preview.map(row => data.columns.map(key => row[key])));
    } else if (key === 'video-info') {
      result.append(el('p', {}, data.title), el('p', {}, [data.channel, (data.duration ?? '—') + ' s',
        data.quality.map(n => n + 'p').join(', ')].join(' · ')));
    } else if (key === 'probe') {
      const format = data.format;
      result.append(el('p', {}, [format.format_name, (format.duration ?? '—') + ' s', (format.size ?? '—') + ' B'].join(' · ')));
      grid([l('Поток', 'Stream'), l('Кодек', 'Codec'), l('Размер или частота', 'Size or rate')], data.streams.map(s =>
        [s.codec_type, s.codec_name, s.width ? s.width + ' × ' + s.height : s.sample_rate ? s.sample_rate + ' Hz' : null]));
    } else if (key === 'mts-codes') {
      result.append(el('p', {}, data.code + ' · ' + data.description),
        el('a', { href: data.url, target: '_blank', rel: 'noreferrer' }, l('Справочник МТС', 'MTS documentation')));
    } else if (key.startsWith('mts-')) {
      const rows = [];
      function collect(value, path) {
        if (rows.length >= 300) return;
        if (value != null && typeof value === 'object') {
          for (const [name, next] of Object.entries(value)) collect(next, [...path, name]);
        } else rows.push([path.join(' · '), value]);
      }
      collect(data.result, []);
      grid([l('Параметр', 'Field'), l('Значение', 'Value')], rows);
      if (rows.length >= 300 || !rows.length) show(data.result);
    } else show(data);
  }

  const lookup = (action, params) => api('POST', `${BASE}/reference/${action}`, params, { signal });

  function showBooks(items) {
    if (!items.length) show(l('Совпадений нет', 'No matches'));
    for (const [i, item] of items.entries()) {
      const get = small(l('Получить EPUB', 'Get EPUB'), async () => {
        get.disabled = true;
        try {
          const book = await lookup('book', { number: String(item.id) });
          offer(await book.blob(), `${item.id}.epub`);
        } catch (e) { status.textContent = words(e); }
        finally { get.disabled = false; }
      });
      result.append(el('p', {}, el('a', { href: item.url, rel: 'noreferrer', target: '_blank' }, `${i+1}. ${item.title}`),
        ' ' + (item.authors || []).join(', ') + ' ', item.torrent ? el('a', { href: item.torrent, rel: 'noreferrer' }, '.torrent') : get));
    }
  }

  selector.onchange();

  function fileRequest(key, files, opts) {
    const form = new FormData();
    for (const file of files) form.append('file', file);
    form.append('file', new Blob([JSON.stringify(opts)]), 'options.json');
    return api('POST', BASE + '/files/' + key, form, { signal });
  }

  async function process(key, preview = false) {
    const mine = version;
    const files = [];
    const opts = {};
    for (const [name, input] of Object.entries(inputs)) {
      if (input.type === 'file') {
        if (input.files.length && name !== 'srt') files.push(input.files[0]);
      } else if (input.value && name !== 'text') {
        const prop = ['event', 'person', 'currency', 'filter', 'url', 'code'].includes(name) ? 'query' : name === 'account' ? 'number' : name;
        opts[prop] = input.type === 'checkbox' ? input.checked : input.type === 'number' ? Number(input.value) : input.value;
      }
    }
    if (key === 'print') return files.length ? printFile(files[0]) : printText(inputs.text.value);
    if (key === 'face') return faceEditor(result, files, offer);
    if (['person', 'meetings', 'connections', 'deadlines'].includes(key)) return records(result, key, opts);
    if (['dub', 'track', 'probe'].includes(key)) {
      const media = await mediaTask(key, files, opts, signal, message => { status.textContent = message; });
      if (key === 'probe') present(key, await media.json());
      else offer(await media.blob(), 'video.mp4');
      return;
    }
    let response;
    if (key.startsWith('mts-') || ['books', 'torrents', 'rates', 'calendar', 'youtube', 'video-info'].includes(key)) {
      response = await lookup(key, opts);
    } else {
      if (inputs.text && (!files.length || key === 'fill')) {
        files.push(new File([inputs.text.value], key === 'subtitles' ? 'cues.srt' : 'source.txt'));
      }
      if (!files.length) throw new Error(l('Выберите файл', 'Choose a file'));
      response = await fileRequest(key, files, { ...opts, preview });
      if (version !== mine) return;
      if (preview) {
        if (key === 'fill') {
          for (const [label, names] of [[l('Поля', 'Fields'), response.fields], [l('Заполните', 'Missing'), response.missing],
            [l('Объедините повторяющиеся строки', 'Combine duplicate lines'), response.duplicates]]) {
            if (names.length) result.append(el('p', {}, label + ' · ' + names.join(', ')));
          }
        } else {
          result.append(el('p', {}, l('Строк данных', 'Data rows') + ' · ' + response.rows));
          grid(response.columns, response.preview);
        }
        return;
      }
    }
    if (response instanceof Response) {
      const ext = response.headers.get('x-studio-extension');
      return offer(await response.blob(), `${key}.${ext}`);
    }
    if (response.results) {
      if (books && key === 'books') books.results = response.results;
      showBooks(response.results);
    } else if ('text' in response) {
      show(response.text);
      if (response.srt) {
        offer(new Blob([response.srt]), 'subtitles.srt');
        offer(new Blob([response.text]), 'subtitles.txt');
      }
      const list = (response.files || []).map(({ name, data }) => offer(new Blob([Uint8Array.from(atob(data), c => c.charCodeAt(0))]), name));
      if (project && list.length > 1) {
        let pending = list;
        const all = small(l('Всё в проект', 'Save all to project'), async () => {
          all.disabled = true;
          try {
            const report = await project(pending);
            if (!report) return;
            pending = pending.filter(item => !report.saved.includes(item.name));
            const summary = [[tr("Сохранено"), report.saved], [tr("Не отправлено"), report.unsent],
              [tr("Ошибки"), report.failed]].filter(([, items]) => items.length);
            result.prepend(...summary.map(([name, paths]) => el('details', {}, el('summary', {}, name + ' · ' + paths.length),
              ...paths.map(path => el('p', {}, path)))));
            all.textContent = l('Повторить оставшиеся', 'Retry remaining files');
            all.hidden = !pending.length;
          } catch (e) { status.textContent = words(e); }
          finally { all.disabled = false; }
        });
        result.prepend(all);
      }
    } else present(key, response);
  }

  run.onclick = async () => {
    if (run.disabled || !selector.value) return;
    if (inline) {
      controller = new AbortController();
      signal = controller.signal;
      stop.hidden = false;
    }
    version++;
    clear();
    run.disabled = selector.disabled = true;
    status.textContent = l('Обработка…', 'Working…');
    try { await process(selector.value); status.textContent = ''; }
    catch (e) { status.textContent = signal.aborted ? tr("Остановлено") : words(e); }
    finally { run.disabled = selector.disabled = false; stop.hidden = true; inline?.done(); }
  };
  if (inline) return { selector, submit: () => run.click(), select(key, file) {
    selector.value = inline.keys.includes(key) ? key : '';
    selector.onchange();
    if (file) prefill(inputs, [file]);
  } };
}
