/* Short, explicit user actions. No model or MCP receives the selected files or service credentials. */
import { grid as makeGrid, reportFields } from './table-analysis.js';
import { api } from './api.js';
import { button, el, field, openDialog, words } from './ui.js';
import { language, tr } from './i18n.js';
import { computer, printFile, printText, records } from './document-actions.js';
import { mediaTask, faceEditor } from './tool-media.js';

const tools = [
  [tr("Документы и почта"), [
    ['slides', tr("Презентация из текста или документа"), 'doc text title pictures filename'],
    ['document', tr("Создать Word или PDF из Markdown"), 'text format filename'],
    ['write', tr("Создать или дополнить TXT"), 'plain text filename'],
    ['fill', tr("Протокол по шаблону Word"), 'template text'],
    ['merge', tr("Word по строкам Excel"), 'template xlsx sheet pattern'],
    ['compare', tr("Сравнить версии с правками Word"), 'doc second'],
    ['convert', tr("Конвертировать документ или книгу"), 'doc target'],
    ['mail', tr("Письмо и вложения"), 'mail'],
    ['unpack', tr("Распаковать архив"), 'archive'],
    ['pack', tr("Собрать ZIP из файлов"), 'bundle filename'],
    ['extract', tr("Прочитать документ или книгу"), 'doc'],
    ['print', tr("Печать файла или текста"), 'print text']]],
  [tr("Таблицы"), [
    ['table', tr("Excel из списка или текста"), 'doc text delimiter sheet filename'],
    ['inspect', tr("Структура и строки Excel"), 'xlsx sheet'],
    ['report', tr("Группировка, топ и диаграмма"), 'xlsx sheet group metric top']]],
  [tr("Видео, фото и субтитры"), [
    ['video-info', tr("Сведения о ролике YouTube"), 'url'],
    ['youtube', tr("Субтитры YouTube в TXT и SRT"), 'url language'],
    ['subtitles', tr("Правка и переразбивка SRT"), 'srt text width'],
    ['probe', tr("Сведения о медиафайле"), 'media'],
    ['track', tr("Заменить, добавить или смешать звук"), 'video audio mix original_volume track_language'],
    ['dub', tr("Перевести видео с озвучкой"), 'video url startSec length mix original_volume'],
    ['face', tr("Заменить лицо"), 'portrait photo']]],
  [tr("База знаний"), [
    ['mentions', tr("Все упоминания в документах"), 'term source kind start end recent limit'],
    ['person', tr("Сводка по сотруднику"), 'person'],
    ['connections', tr("Связи человека"), 'person'],
    ['meetings', tr("Последние встречи"), 'filter source who subject start end limit export'],
    ['deadlines', tr("Сроки и личные отметки"), 'filter source who subject start end days line_only status limit export']]],
  [tr("Поиск и справка"), [
    ['books', tr("Книги Project Gutenberg"), 'query book_format results_limit'],
    ['torrents', tr("Торренты Internet Archive"), 'query category results_limit'],
    ['rates', tr("Курс ЦБ РФ"), 'currency start end'],
    ['calendar', tr("Производственный календарь России"), 'start end hours'],
    ['help', tr("Что умеет Studio"), '']]],
  [tr("МТС Бизнес"), [
    ['balance', tr("Баланс"), 'number'],
    ['packages', tr("Остатки пакетов"), 'number'],
    ['charges', tr("Начисления"), 'number'],
    ['payments', tr("Платежи"), 'number start end'],
    ['statement', tr("Детализация"), 'number start end excel'],
    ['plan', tr("Тариф"), 'number'],
    ['services', tr("Подключённые услуги"), 'number'],
    ['structure', tr("Договоры и счета"), ''],
    ['delivery', tr("Доставка счетов"), 'account'],
    ['promise', tr("Доступные обещанные платежи"), 'account'],
    ['status', tr("Статус заявки"), 'event start end'],
    ['blocks', tr("Блокировки номера"), 'number'],
    ['codes', tr("Коды ошибок"), 'code'],
  ].map(([key, title, keys]) => ['mts-' + key, title, key === 'codes' ? keys : (keys + ' token').trim()])],
];

export const toolTitles = new Map(tools.flatMap(([, ops]) => ops.map(([key, title]) => [key, title])));
const external = new Set(['books', 'torrents', 'calendar', 'rates', 'youtube', 'video-info', 'dub']);

export function toolAllowed(key, restricted) {
  return toolTitles.has(key) && !(restricted && (key.startsWith('mts-') || external.has(key)));
}

const labels = {
  bundle: tr("Файлы для архива"), plain: tr("Исходный TXT для дополнения (необязательно)"),
  pictures: tr("Иллюстрации для слайдов"), title: tr("Заголовок"), filename: tr("Имя файла без расширения"),
  pattern: tr("Шаблон имени без расширения"), format: tr("Формат результата"),
  line_only: tr("Только строка поручения"), delimiter: tr("Разделитель"),
  doc: tr("Документ"), second: tr("Новая версия"), template: tr("Шаблон DOCX"),
  sheet: tr("Имя листа (по умолчанию первый)"), group: tr("Группировать по столбцу"),
  metric: tr("Показатели (пусто для количества)"), top: tr("Первые строки"), xlsx: 'XLSX, XLS, ODS, CSV, TSV',
  width: tr("Знаков в строке"), text: tr("Текст"), target: tr("Формат результата"),
  url: 'YouTube URL', query: tr("Название или автор"), person: tr("Фамилия"),
  filter: tr("Содержит"), start: tr("С даты"), end: tr("По дату"),
  term: tr("Слово или фраза"), source: tr("Название базы"), kind: tr("Расширение файла"),
  subject: tr("Объект или проект"), who: tr("Участник или исполнитель"), recent: tr("Сначала новые"),
  category: tr("Категория"), book_format: tr("Формат книги"), results_limit: tr("Результатов (1–25)"),
  limit: tr("Строк на странице (1–100)"), status: tr("Статус"), export: tr("Результат"),
  days: tr("Дней вперёд без заданного периода (с просрочкой за 30 дней)"),
  hours: tr("Часов в неделю"), currency: tr("Валюта (например, USD)"),
  token: 'MTS Business API · access_token', number: tr("Телефон (7…)"), account: tr("Лицевой счёт"),
  code: tr("Код ошибки"), event: 'EventID / messageId', excel: tr("Скачать Excel"),
  media: tr("Медиафайл"), video: tr("Видео"), audio: tr("Новая дорожка"),
  language: tr("Язык субтитров (ru, en, пусто — авто)"), track_language: tr("Язык дорожки (rus, eng)"),
  original_volume: tr("Громкость оригинала (0–1)"),
  startSec: tr("Начало в секундах"), length: tr("Длительность в секундах"),
  mix: tr("Звуковая дорожка"), portrait: tr("Своё лицо"), photo: tr("Целевое фото"),
  print: 'PDF, JPG, PNG, TXT', archive: 'ZIP, TAR, 7z', mail: 'EML, MSG',
};
const accept = { doc: '', second: '', template: '.docx', xlsx: '.xlsx,.csv,.tsv,.xls,.ods', mail: '.eml,.msg', srt: '.srt',
  bundle: '', plain: '.txt', pictures: '.png,.jpg,.jpeg,.webp',
  archive: '.zip,.tar,.7z,.tgz,.tar.gz,.tar.xz,.tar.bz2', print: '.pdf,.jpg,.jpeg,.png,.txt', video: 'video/*', audio: 'audio/*',
  media: 'video/*,audio/*', portrait: 'image/*', photo: 'image/*' };
const initial = { width: 42, top: 10, startSec: 0, length: '', hours: 40, original_volume: 0.3, limit: 100, days: '', results_limit: 25 };
const options = { target: 'pdf docx xlsx pptx txt odt ods odp csv rtf html epub fb2 mobi azw3'.split(' '),
  format: ['docx', 'pdf'],
  book_format: ['epub', 'fb2', 'mobi', 'azw3', 'pdf', 'txt', 'docx', 'rtf'],
  mix: ['replace', 'mix', 'add'] };
const hints = {
  mentions: tr("Точное совпадение без учёта регистра. Дата берётся из названия, начала текста или даты загрузки."),
  rates: tr("Укажите коды или названия валют через запятую. Для динамики курса задайте обе даты."),
  slides: tr("Загрузите документ или введите текст. Начните заголовки с #. Добавьте изображения и вставьте в текст строки вида ![Фото](photo.png)."),
  write: tr("Текст добавляется в конец копии. При необходимости начните с новой строки."),
  table: tr("Вставьте список, таблицу с разделителем или массив объектов JSON."),
  report: tr("Можно выбрать несколько групп и показателей. Чтобы отобрать строки без итогов, оставьте оба списка пустыми. Для всех строк укажите 0."),
  fill: tr("Поля {{Дата}}, {{Решения}}, {{Задачи}}, {{Ответственные}}, {{Сроки}} заполняются по строкам «Поле: значение»."),
  merge: tr("В первой строке укажите имена полей без скобок. Для имени файла используйте поля, например «{{ФИО}} договор»."),
  convert: tr("Office внутри одного типа и в PDF, книги EPUB, FB2, MOBI, AZW3 и PDF. DjVu в PDF с распознаванием. Между типами переносится текст."),
  print: tr("Выберите принтер, страницы и число копий в окне печати. Для PDF нажмите «Печать» в просмотрщике."),
  subtitles: tr("Загрузите SRT, поправьте текст ниже. Для перевода с исходными таймингами откройте «Перевод»."),
  dub: tr("Выберите файл или укажите ссылку. Будут использованы подключения по умолчанию для расшифровки, перевода и чтения. Оставьте окно открытым."),
  connections: tr("Совместные упоминания в соседних строках. Сверяйте имена, встречи и объекты с источником."),
  deadlines: tr("Поиск по строкам со словом «срок», «до» или «дедлайн» и датой ДД.ММ.ГГГГ или ГГГГ-ММ-ДД."),
  meetings: tr("Поиск по датам встреч, протоколов и совещаний в тексте и именах файлов."),
  face: tr("Загрузите две фотографии с согласия изображённых людей. Дальше отметьте глаза и рот."),
};

const BASE = '/api/my-files/tools';
const small = (title, run) => button(title, { type: 'button', class: 'btn btn-sm' }, run);

function control(key) {
  if (key === 'category') return el('select', { class: 'input' },
    ...[['all', tr("Все")], ['books', tr("Книги")], ['movies', tr("Фильмы")], ['series', tr("Телепередачи")]]
      .map(([value, name]) => el('option', { value }, name)));
  if (key === 'status' || key === 'export') {
    const items = key === 'status' ? [['all', tr("Все")], ['open', tr("В работе")], ['overdue', tr("Просрочено")],
      ['done', tr("Выполнено")]] : [['', tr("На экране")], ['xlsx', 'Excel · XLSX'], ['pdf', 'PDF']];
    return el('select', { class: 'input' }, ...items.map(([value, name]) => el('option', { value }, name)));
  }
  if (key === 'delimiter') return el('select', { class: 'input' },
    ...[['', tr("Авто")], ['\t', tr("Табуляция")], [',', ','], [';', ';'], ['|', '|']]
      .map(([value, name]) => el('option', { value }, name)));
  if (key in accept) return el('input', { type: 'file', class: 'input', accept: accept[key], multiple: ['bundle', 'pictures'].includes(key) });
  if (key === 'text') return el('textarea', { class: 'input', rows: 5 });
  if (key in options) return el('select', { class: 'input' }, ...options[key].map(value =>
    el('option', { value }, ({ replace: tr("Заменить"), mix: tr("Смешать"), add: tr("Добавить") })[value] || value.toUpperCase())));
  const type = key in initial ? 'number' : ['start', 'end'].includes(key) ? 'date'
    : key === 'token' ? 'password' : ['excel', 'line_only', 'recent'].includes(key) ? 'checkbox' : 'text';
  return el('input', { type, class: type === 'checkbox' ? '' : 'input', value: initial[key], autocomplete: 'off' });
}

function prefill(inputs, files) {
  const remaining = files.slice();
  for (const input of Object.values(inputs)) {
    if (input.type !== 'file') continue;
    const transfer = new DataTransfer();
    for (const file of remaining.slice()) {
      if (input === inputs.doc && inputs.pictures && /\.(png|jpe?g|webp)$/i.test(file.name)) continue;
      if (input.accept && !input.accept.split(',').some(type =>
        type.endsWith('/*') ? file.type.startsWith(type.slice(0, -1)) : file.name.toLowerCase().endsWith(type))) continue;
      transfer.items.add(file);
      remaining.splice(remaining.indexOf(file), 1);
      if (!input.multiple) break;
    }
    if (!transfer.files.length) continue;
    input.files = transfer.files;
    input.dispatchEvent(new Event('change'));
  }
}

export function studioTools(host, { attach, start = 'slides', restricted = false, text = '', project,
  quick, files = [], ask, books = {}, inline } = {}) {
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
    body: [field(tr("Действие"), selector), fields, status, result], actions: [run], cancelText: tr("Закрыть") });
  const finish = () => inline ? inline.done() : dialog.close();
  let inputs, analysis;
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
    host.append(field(tr("Действие"), selector), fields, status, result, stop);
    inline.signal.addEventListener('abort', dispose, { once: true });
  } else dialog.onclose = dispose;
  selector.onchange = () => {
    version++;
    clear();
    const key = selector.value;
    if (quick) dialog.querySelector('h2').textContent = key === start || quick.alternative ? quick.title : toolTitles.get(key);
    run.textContent = key === 'extract' ? tr("Показать текст") : key === 'inspect' ? tr("Показать структуру")
      : ['books', 'torrents', 'person', 'mentions', 'connections', 'meetings', 'deadlines'].includes(key) ? tr("Найти") : tr("Выполнить");
    inputs = {};
    analysis = null;
    fields.replaceChildren();
    if (inline) {
      inline.change(key);
      if (!key) return;
    }
    const hint = key.startsWith('mts-') ? tr("МТС Бизнес API. Только чтение. Токен действует в этом окне, Studio его не сохраняет.") : hints[key];
    if (hint) fields.append(el('p', { class: 'muted small' }, hint));
    if (key === 'books' || key === 'torrents') fields.append(el('p', { class: 'muted small' },
      tr("Запрос будет отправлен в открытый каталог") +
        ' · ' + (key === 'books' ? 'Gutendex' : 'Internet Archive')));
    for (const name of panels.get(key)) {
      if (name === 'url' && inline) {
        inputs.url = inline.url;
        continue;
      }
      const input = inputs[name] = key === 'report' && ['sheet', 'group', 'metric'].includes(name)
        ? el('select', { class: 'input' }) : control(name);
      const label = name === 'sheet' && key === 'table' ? tr("Имя нового листа") : name === 'start' && key === 'rates' ? tr("На дату или с даты")
        : name === 'text' && key === 'fill' ? tr("Черновик протокола") : labels[name] || name.toUpperCase();
      fields.append(field(label, input));
    }
    if (inputs.text) inputs.text.value = text;
    if (inputs.book_format) inputs.book_format.onchange = () => {
      if (books?.results) showBooks(books.results);
    };
    if (inputs.original_volume) {
      Object.assign(inputs.original_volume, { min: 0, max: 1, step: 0.05 });
      inputs.mix.onchange = () => { inputs.original_volume.closest('.field').hidden = inputs.mix.value !== 'mix'; };
      inputs.mix.onchange();
    }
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
        inputs.doc.accept = '.epub,.fb2,.fb2.zip,.mobi,.azw3,.pdf,.docx,.odt,.rtf,.txt,.md,.html';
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
          tr("Сначала найдите книгу, затем выберите формат и нужный номер в списке.")));
      }
      if (key === 'deadlines' && quick.id === 'mark-deadline') fields.append(el('p', { class: 'muted small' },
        tr("Найдите срок. Поставьте отметку о выполнении или снимите её, чтобы вернуть задачу в работу.")));
      if (ask && (key === 'extract' || key === 'inspect')) {
        const input = inputs.doc || inputs.xlsx;
        const prepare = small(key === 'extract' ? tr("Подготовить пересказ в чате") : tr("Подготовить анализ в чате"), () => {
          ask(input.files[0], key === 'extract' ? tr("Кратко изложи документ. Выдели главное и выводы.")
            : tr("Проанализируй таблицу. Опиши структуру, итоги и выводы."));
          finish();
        });
        prepare.disabled = true;
        input.onchange = () => { prepare.disabled = !input.files.length; };
        fields.append(prepare);
      }
      if (files.length && typeof DataTransfer === 'function') prefill(inputs, files);
    }
    if (key === 'report') {
      const { xlsx, sheet } = inputs;
      const panel = analysis = reportFields(fields, inputs);
      async function inspect(reload) {
        const mine = ++version;
        const file = xlsx.files[0];
        if (reload) sheet.replaceChildren();
        panel.reset([]);
        if (!file) return;
        try {
          if (reload) {
            const data = await fileRequest('sheets', [file], {});
            if (version !== mine) return;
            sheet.replaceChildren(...data.sheets.map(name => el('option', { value: name }, name)));
          }
          const data = await fileRequest('inspect', [file], { sheet: sheet.value });
          if (version !== mine) return;
          panel.reset(data.columns);
          status.textContent = tr("Строк данных") + ' · ' + data.rows;
        } catch (e) { if (version === mine) status.textContent = words(e); }
      }
      xlsx.onchange = () => inspect(true);
      sheet.onchange = () => inspect(false);
      if (xlsx.files.length) inspect(true);
    }
    if (['table', 'report', 'fill'].includes(key)) {
      const preview = small(tr("Предпросмотр"), async () => {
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
      fields.append(el('p', {}, tr("Выберите действие в списке. Доступ к файлам и базам знаний зависит от вашей учётной записи.")));
      fields.append(el('p', {}, tr("Папки, результаты и ссылки доступны в «Моих файлах», задания — в панели «В работе», базы — в «Знаниях». Доступ к файлу по ссылке не даёт прав на базу знаний.")));
      fields.append(el('p', {}, tr("Расшифровка, озвучка, перевод, сканы, изображения и видео открываются в своих разделах. Для моделей нужны подключения. В защищённом чате внешние запросы ограничены.")));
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
      row.append(small(tr("В чат"), () => { attach([file]); finish(); }));
    }
    if (project) row.append(small(tr("В проект"), async () => {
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

  const grid = (header, rows) => makeGrid(result, header, rows);

  function present(key, data) {
    if (key === 'calendar') {
      grid([tr("Рабочих дней"), tr("Выходных"), tr("Норма часов")],
        [[data.working_days, data.days_off.length, data.hours]]);
      if (data.months.length > 1) grid([tr("Месяц"), tr("Рабочих дней"), tr("Выходных"), tr("Сокращённые"), tr("Норма часов")],
        data.months.map(m => [m.month, m.work, m.off, m.short, m.hours]));
      for (const [title, list] of [[tr("Сокращённые"), data.short_days], [tr("Выходные"), data.days_off]]) {
        result.append(el('details', {}, el('summary', {}, title), el('p', {}, list.join(', ') || '—')));
      }
    } else if (key === 'rates' && data.series) {
      result.append(el('p', {}, tr("Банк России") + ' · ' + tr("За единицу валюты")));
      grid([tr("Валюта"), tr("Минимум"), tr("Максимум"), tr("Изменение")],
        Object.entries(data.series).map(([code, rate]) => [code, rate.min, rate.max, rate.change]));
      for (const [code, rate] of Object.entries(data.series)) {
        const detail = el('details', {}, el('summary', {}, code + ' · ' + rate.rows.length));
        makeGrid(detail, [tr("Дата"), tr("Номинал"), 'RUB'], rate.rows.map(r => [r.date, r.nominal, r.rub]));
        result.append(detail);
      }
    } else if (key === 'rates') {
      result.append(el('p', {}, tr("Банк России") + ' · ' + data.date));
      grid([tr("Валюта"), tr("Номинал"), 'RUB'],
        Object.entries(data.rates).map(([code, rate]) => [code, rate.nominal, rate.rub]));
    } else if (key === 'inspect') {
      result.append(el('p', {}, tr("Строк данных") + ' · ' + data.rows));
      grid(data.columns, data.preview.map(row => data.columns.map(key => row[key])));
      const types = { number: tr("Число"), text: tr("Текст"), date: tr("Дата") };
      grid([tr("Столбец"), tr("Тип"), tr("Пропуски"), tr("Минимум"), tr("Среднее значение"),
        tr("Медиана"), tr("Максимум"), tr("Сумма")], data.stats.map((s, i) =>
        [data.columns[i], types[s.type], s.missing, s.min, s.mean, s.median, s.max, s.sum]));
    } else if (key === 'video-info') {
      result.append(el('p', {}, data.title), el('p', {}, [data.channel, (data.duration ?? '—') + ' s',
        data.quality.map(n => n + 'p').join(', ')].join(' · ')));
      for (const [label, tracks] of [[tr("Субтитры"), data.subtitles], [tr("Автоматические субтитры"), data.automatic]]) {
        if (tracks?.length) result.append(el('details', {}, el('summary', {}, label), tracks.join(', ')));
      }
    } else if (key === 'probe') {
      const format = data.format;
      result.append(el('p', {}, [format.format_name, (format.duration ?? '—') + ' s', (format.size ?? '—') + ' B'].join(' · ')));
      grid([tr("Поток"), tr("Кодек"), tr("Размер или частота")], data.streams.map(s =>
        [s.codec_type, s.codec_name, s.width ? s.width + ' × ' + s.height : s.sample_rate ? s.sample_rate + ' Hz' : null]));
    } else if (key === 'mts-codes') {
      result.append(el('p', {}, data.code + ' · ' + data.description),
        el('a', { href: data.url, target: '_blank', rel: 'noreferrer' }, tr("Справочник МТС")));
    } else if (key.startsWith('mts-')) {
      const rows = [];
      function collect(value, path) {
        if (rows.length >= 300) return;
        if (value != null && typeof value === 'object') {
          for (const [name, next] of Object.entries(value)) collect(next, [...path, name]);
        } else rows.push([path.join(' · '), value]);
      }
      collect(data.result, []);
      grid([tr("Параметр"), tr("Значение")], rows);
      if (rows.length >= 300 || !rows.length) show(data.result);
    } else show(data);
  }

  const lookup = (action, params) => api('POST', `${BASE}/reference/${action}`, params, { signal });

  function showBooks(items) {
    result.replaceChildren();
    const format = inputs.book_format?.value || 'epub';
    if (!items.length) show(tr("Совпадений нет"));
    for (const [i, item] of items.entries()) {
      const get = small(tr("Получить {0}", format.toUpperCase()), async () => {
        get.disabled = true;
        const mine = version;
        try {
          const book = await lookup('book', { number: String(item.id), book_format: format });
          const content = await book.blob();
          if (mine === version) offer(content, item.id + '.' + format);
        } catch (e) { if (mine === version) status.textContent = words(e); }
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
        if (input.files.length && !['srt', 'pictures'].includes(name)) files.push(...input.files);
      } else if (input.value && name !== 'text' && name !== 'filename') {
        const prop = ['event', 'person', 'term', 'currency', 'filter', 'url', 'code'].includes(name) ? 'query'
          : name === 'account' ? 'number' : name === 'results_limit' ? 'limit' : name;
        opts[prop] = input.type === 'checkbox' ? input.checked : input.type === 'number' ? Number(input.value) : input.value;
      }
    }
    if (analysis) Object.assign(opts, analysis.read());
    if (key === 'print') return files.length ? printFile(files[0]) : printText(inputs.text.value);
    if (key === 'face') return faceEditor(result, files, offer);
    if (['person', 'mentions', 'meetings', 'connections', 'deadlines'].includes(key)) {
      if (!opts.export) return records(result, key, opts);
      const file = await api('POST', '/api/knowledge/records', { ...opts, mode: key, lang: language(), stable_order: true }, { signal });
      if (mine === version) offer(await file.blob(), key + '.' + opts.export);
      return;
    }
    if (['dub', 'track', 'probe'].includes(key)) {
      const media = await mediaTask(key, files, opts, signal, message => { status.textContent = message; });
      if (key === 'probe') present(key, await media.json());
      else offer(await media.blob(), 'video.mp4');
      return;
    }
    let response;
    if (key.startsWith('mts-') || ['books', 'torrents', 'rates', 'calendar', 'youtube', 'video-info'].includes(key)) {
      response = await lookup(key, opts);
      if (mine !== version) return;
    } else {
      if (inputs.text && (!files.length || key === 'fill' || key === 'write')) {
        files.push(new File([inputs.text.value], key === 'subtitles' ? 'cues.srt' : 'source.txt'));
      }
      if (inputs.pictures) files.push(...inputs.pictures.files);
      if (!files.length) throw new Error(tr("Выберите файл"));
      response = await fileRequest(key, files, { ...opts, preview });
      if (version !== mine) return;
      if (preview) {
        if (key === 'fill') {
          for (const [label, names] of [[tr("Поля"), response.fields], [tr("Заполните"), response.missing],
            [tr("Объедините повторяющиеся строки"), response.duplicates]]) {
            if (names.length) result.append(el('p', {}, label + ' · ' + names.join(', ')));
          }
        } else {
          result.append(el('p', {}, tr("Строк данных") + ' · ' + response.rows));
          grid(response.columns, response.preview);
        }
        return;
      }
    }
    if (response instanceof Response) {
      const ext = response.headers.get('x-studio-extension');
      const base = inputs.filename?.value.trim().replace(/[\\/:*?"<>|\x00-\x1f]/g, '_').slice(0, 120) || key;
      return offer(await response.blob(), base + '.' + ext);
    }
    if (response.results) {
      if (books && key === 'books') books.results = response.results;
      showBooks(response.results);
    } else if ('text' in response) {
      show(response.text);
      if (response.srt) {
        result.append(el('p', {}, response.language + ' · ' + (response.automatic ? tr("Автоматические субтитры") : tr("Субтитры"))));
        offer(new Blob([response.srt]), 'subtitles.srt');
        offer(new Blob([response.text]), 'subtitles.txt');
      }
      const list = (response.files || []).map(({ name, data }) => offer(new Blob([Uint8Array.from(atob(data), c => c.charCodeAt(0))]), name));
      if (project && list.length > 1) {
        let pending = list;
        const all = small(tr("Всё в проект"), async () => {
          all.disabled = true;
          try {
            const report = await project(pending);
            if (!report) return;
            pending = pending.filter(item => !report.saved.includes(item.name));
            const summary = [[tr("Сохранено"), report.saved], [tr("Не отправлено"), report.unsent],
              [tr("Ошибки"), report.failed]].filter(([, items]) => items.length);
            result.prepend(...summary.map(([name, paths]) => el('details', {}, el('summary', {}, name + ' · ' + paths.length),
              ...paths.map(path => el('p', {}, path)))));
            all.textContent = tr("Повторить оставшиеся");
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
    status.textContent = tr("Обработка…");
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
