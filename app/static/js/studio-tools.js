/* Short, explicit user actions. No model or MCP receives the selected files or service credentials. */
import { api } from './api.js';
import { button, el, field, openDialog, words } from './ui.js';
import { tr } from './i18n.js';
import { computer, printFile, printText, records } from './document-actions.js';
import { mediaTask, faceEditor } from './tool-media.js';

const tools = [
  [tr("Документы и почта"), [
    ['slides', tr("Презентация из текста или документа"), 'doc text'],
    ['fill', tr("Протокол по шаблону Word"), 'template text'],
    ['merge', tr("Word по строкам Excel"), 'template xlsx sheet'],
    ['compare', tr("Сравнить версии с правками Word"), 'doc second'],
    ['convert', tr("Конвертировать документ или книгу"), 'doc target'],
    ['mail', tr("Письмо и вложения"), 'mail'],
    ['unpack', tr("Распаковать архив"), 'archive'],
    ['extract', tr("Прочитать документ или книгу"), 'doc'],
    ['print', tr("Печать файла или текста"), 'print text']]],
  [tr("Таблицы"), [
    ['table', tr("Excel из списка или текста"), 'doc text delimiter'],
    ['inspect', tr("Структура и строки Excel"), 'xlsx sheet'],
    ['report', tr("Группировка, топ и диаграмма"), 'xlsx sheet group metric top']]],
  [tr("Видео, фото и субтитры"), [
    ['video-info', tr("Сведения о ролике YouTube"), 'url'],
    ['youtube', tr("Субтитры YouTube в TXT и SRT"), 'url'],
    ['subtitles', tr("Правка и переразбивка SRT"), 'srt text width'],
    ['probe', tr("Сведения о медиафайле"), 'media'],
    ['track', tr("Заменить, добавить или смешать звук"), 'video audio mix'],
    ['dub', tr("Перевести видео с озвучкой"), 'video url startSec length mix'],
    ['face', tr("Заменить лицо"), 'portrait photo']]],
  [tr("База знаний"), [
    ['person', tr("Сводка по сотруднику"), 'person'],
    ['connections', tr("Связи человека"), 'person'],
    ['meetings', tr("Последние встречи"), 'filter start end'],
    ['deadlines', tr("Сроки и личные отметки"), 'filter start end line_only']]],
  [tr("Поиск и справка"), [
    ['books', tr("Книги Project Gutenberg"), 'query'],
    ['torrents', tr("Торренты Internet Archive"), 'query'],
    ['rates', tr("Курс ЦБ РФ"), 'currency start'],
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
  line_only: tr("Только строка поручения"), delimiter: tr("Разделитель"),
  doc: tr("Документ"), second: tr("Новая версия"), template: tr("Шаблон DOCX"),
  sheet: tr("Имя листа (по умолчанию первый)"), group: tr("Группировать по столбцу"),
  metric: tr("Столбец суммы (пусто для количества)"), top: tr("Первые строки"),
  width: tr("Знаков в строке"), text: tr("Текст"), target: tr("Формат результата"),
  url: 'YouTube URL', query: tr("Название или автор"), person: tr("Фамилия"),
  filter: tr("Содержит"), start: tr("С даты"), end: tr("По дату"),
  hours: tr("Часов в неделю"), currency: tr("Валюта (например, USD)"),
  token: 'MTS Business API · access_token', number: tr("Телефон (7…)"), account: tr("Лицевой счёт"),
  code: tr("Код ошибки"), event: 'EventID / messageId', excel: tr("Скачать Excel"),
  media: tr("Медиафайл"), video: tr("Видео"), audio: tr("Новая дорожка"),
  startSec: tr("Начало в секундах"), length: tr("Длительность в секундах"),
  mix: tr("Звуковая дорожка"), portrait: tr("Своё лицо"), photo: tr("Целевое фото"),
  print: 'PDF, JPG, PNG, TXT', archive: 'ZIP, TAR, 7z', mail: 'EML, MSG',
};
const accept = { doc: '', second: '', template: '.docx', xlsx: '.xlsx', mail: '.eml,.msg', srt: '.srt',
  archive: '.zip,.tar,.7z,.tgz,.tar.gz', print: '.pdf,.jpg,.jpeg,.png,.txt', video: 'video/*', audio: 'audio/*',
  media: 'video/*,audio/*', portrait: 'image/*', photo: 'image/*' };
const initial = { width: 42, top: 10, startSec: 0, length: '', hours: 40 };
const options = { target: 'pdf docx xlsx pptx txt odt ods odp csv rtf epub fb2 mobi azw3'.split(' '),
  mix: ['replace', 'mix', 'add'] };
const hints = {
  slides: tr("Загрузите файл или введите текст. Начните заголовки с #."),
  table: tr("Вставьте список или строки с разделителем (табуляция, запятая, точка с запятой)."),
  fill: tr("Поля {{Дата}}, {{Решения}}, {{Задачи}}, {{Ответственные}}, {{Сроки}} заполняются по строкам «Поле: значение»."),
  merge: tr("В первой строке листа укажите имена полей {{…}} без скобок."),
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
  if (key === 'delimiter') return el('select', { class: 'input' },
    ...[['', tr("Авто")], ['\t', tr("Табуляция")], [',', ','], [';', ';'], ['|', '|']]
      .map(([value, name]) => el('option', { value }, name)));
  if (key in accept) return el('input', { type: 'file', class: 'input', accept: accept[key] });
  if (key === 'text') return el('textarea', { class: 'input', rows: 5 });
  if (key in options) return el('select', { class: 'input' }, ...options[key].map(value =>
    el('option', { value }, ({ replace: tr("Заменить"), mix: tr("Смешать"), add: tr("Добавить") })[value] || value.toUpperCase())));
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
    body: [field(tr("Действие"), selector), fields, status, result], actions: [run], cancelText: tr("Закрыть") });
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
    host.append(field(tr("Действие"), selector), fields, status, result, stop);
    inline.signal.addEventListener('abort', dispose, { once: true });
  } else dialog.onclose = dispose;
  selector.onchange = () => {
    version++;
    clear();
    const key = selector.value;
    if (quick) dialog.querySelector('h2').textContent = key === start || quick.alternative ? quick.title : toolTitles.get(key);
    run.textContent = key === 'extract' ? tr("Показать текст") : key === 'inspect' ? tr("Показать структуру")
      : ['books', 'torrents', 'person', 'connections', 'meetings', 'deadlines'].includes(key) ? tr("Найти") : tr("Выполнить");
    inputs = {};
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
      const label = name === 'start' && key === 'rates' ? tr("На дату")
        : name === 'text' && key === 'fill' ? tr("Черновик протокола") : labels[name] || name.toUpperCase();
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
      row.append(small(tr("В чат"), () => { attach([file]); dialog.close(); }));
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

  function grid(header, rows) {
    const table = el('table', {}, el('thead', {}, el('tr', {}, ...header.map(label => el('th', {}, label)))));
    const body = el('tbody');
    for (const row of rows) body.append(el('tr', {}, ...row.map(value => el('td', {}, String(value ?? '—')))));
    table.append(body);
    result.append(el('div', { class: 'tool-table', tabindex: 0 }, table));
  }

  function present(key, data) {
    if (key === 'calendar') {
      grid([tr("Рабочих дней"), tr("Выходных"), tr("Норма часов")],
        [[data.working_days, data.days_off.length, data.hours]]);
      for (const [title, list] of [[tr("Сокращённые"), data.short_days], [tr("Выходные"), data.days_off]]) {
        result.append(el('details', {}, el('summary', {}, title), el('p', {}, list.join(', ') || '—')));
      }
    } else if (key === 'rates') {
      result.append(el('p', {}, tr("Банк России") + ' · ' + data.date));
      grid([tr("Валюта"), tr("Номинал"), 'RUB'],
        Object.entries(data.rates).map(([code, rate]) => [code, rate.nominal, rate.rub]));
    } else if (key === 'inspect') {
      result.append(el('p', {}, tr("Строк данных") + ' · ' + data.rows));
      grid(data.columns, data.preview.map(row => data.columns.map(key => row[key])));
    } else if (key === 'video-info') {
      result.append(el('p', {}, data.title), el('p', {}, [data.channel, (data.duration ?? '—') + ' s',
        data.quality.map(n => n + 'p').join(', ')].join(' · ')));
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
    if (!items.length) show(tr("Совпадений нет"));
    for (const [i, item] of items.entries()) {
      const get = small(tr("Получить EPUB"), async () => {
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
