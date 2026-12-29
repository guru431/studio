/* Short, explicit user actions. No model or MCP receives the selected files or service credentials. */
import { grid as makeGrid, reportFields } from './table-analysis.js';
import { api } from './api.js';
import { minutesKind } from './minutes.js';
import { button, el, field, openDialog, words } from './ui.js';
import { language, tr } from './i18n.js';
import { computer, printFile, printText, records } from './document-actions.js';
import { mediaTask, faceEditor } from './tool-media.js';
import { calendarRange } from './time.js';

const knowledgeTasks = [
  [tr("Досье с источниками"),
    tr("Подготовь досье по документам базы знаний и создай PDF. Для каждого факта укажи источник, дату и цитату. Раздели людей с разными инициалами.")],
  [tr("Связи по документам"),
    tr("Покажи связи по общим документам, даты и участников. Проверь каждую связь по источнику. Не приписывай подчинённость по совместному упоминанию.")],
  [tr("Встречи и свежие документы"),
    tr("Найди свежие документы и встречи через knowledge_search с recent=true. Перечисли присутствовавших отдельно от упомянутых. Укажи темы, решения и даты.")],
  [tr("Сроки и ответственные"),
    tr("По документам базы знаний составь список поручений с датами, исполнителями, объектами и дословными подтверждениями. Отдельно укажи неизвестные сроки.")],
  [tr("Цитаты из документа"),
    tr("Найди документ в базе знаний и прочитай его последовательно через knowledge_search с document_id и part. Укажи, какие части прочитаны, и приведи подтверждающие цитаты.")],
  [tr("Проверка ответственности"),
    tr("Проверь, кому в документах явно поручено действие. Для каждого вывода укажи основание и источник, отметь противоречия и пробелы.")],
  [tr("Сравнительная таблица"),
    tr("Сопоставь документы базы знаний в таблице по одинаковым признакам. В каждой строке укажи документы и цитаты, отметь расхождения и недостающие данные.")],
];

const tools = [
  [tr("Действия по шагам"), [
    ['path-translate', tr("Перевод по пути в проекте"), 'project_path'],
    ['record-minutes', tr("Расшифровать и составить протокол"), 'media minutes_kind'],
    ['plan-slides', tr("Презентация с предварительным планом"), 'topic']]],
  [tr("Документы и почта"), [
    ['slides', tr("Презентация из текста или документа"), 'doc text title pictures filename'],
    ['document', tr("Создать Word или PDF из Markdown"), 'text format filename'],
    ['write', tr("Создать или дополнить TXT"), 'plain text filename'],
    ['minutes', tr("Протокол из текста или документа"), 'doc text minutes_kind mark'],
    ['fill', tr("Протокол по шаблону Word"), 'template text'],
    ['merge', tr("Word по строкам Excel"), 'template xlsx sheet pattern'],
    ['compare', tr("Сравнить версии с правками Word"), 'doc second'],
    ['convert', tr("Конвертировать документ или книгу"), 'doc target'],
    ['mail', tr("Письмо и вложения"), 'mail'],
    ['unpack', tr("Распаковать архив"), 'archive'],
    ['pack', tr("Собрать ZIP из файлов"), 'bundle filename'],
    ['python', tr("Обработать файлы на Python"), 'bundle text timeout'],
    ['extract', tr("Прочитать документ или книгу"), 'doc annotations max_chars first_rows'],
    ['searchable', tr("Архивный PDF/A с поиском и TXT"), 'doc ocr_languages'],
    ['print', tr("Печать файла или текста"), 'print text']]],
  [tr("Таблицы"), [
    ['table', tr("Excel из списка или текста"), 'doc text delimiter sheet filename'],
    ['inspect', tr("Структура и строки Excel"), 'xlsx sheet all_sheets'],
    ['report', tr("Группировка, топ и диаграмма"), 'xlsx sheet group metric top']]],
  [tr("Видео, фото и субтитры"), [
    ['video-info', tr("Сведения о ролике YouTube"), 'url playlist other_site'],
    ['youtube', tr("Субтитры YouTube в TXT и SRT"), 'url language fallback include_video'],
    ['subtitles', tr("Правка и переразбивка SRT"), 'srt text width'],
    ['probe', tr("Сведения о медиафайле"), 'media'],
    ['track', tr("Заменить, добавить или смешать звук"), 'video audio mix original_volume track_language'],
    ['dub', tr("Перевести видео с озвучкой"), 'video url startSec length mix original_volume dubbing spoken'],
    ['voice-sample', tr("Озвучить по образцу WAV"), 'sample text voice_language filename'],
    ['face-service', tr("Замена и восстановление лица"), 'portrait photo face_index target_indices restore filename'],
    ['face', tr("Заменить лицо"), 'portrait photo']]],
  [tr("База знаний"), [
    ['kb-task', tr("Запрос по базе знаний"), 'scenario text'],
    ['mentions', tr("Все упоминания в документах"), 'term source kind start end recent limit'],
    ['person', tr("Сводка по сотруднику"), 'person'],
    ['connections', tr("Связи человека"), 'person start end'],
    ['meetings', tr("Последние встречи"), 'filter source who subject start end limit export'],
    ['deadlines', tr("Сроки и личные отметки"), 'filter source who subject start end days line_only shared status limit export']]],
  [tr("Поиск и справка"), [
    ['books', tr("Книги Project Gutenberg"), 'query book_format results_limit catalogues search_id'],
    ['torrents', tr("Торренты Internet Archive"), 'query category results_limit catalogues trackers search_id'],
    ['rates', tr("Курс ЦБ РФ"), 'currency start end when'],
    ['calendar', tr("Производственный календарь России"), 'start end hours when'],
    ['jobs', tr("История заданий"), 'job_id page'],
    ['help', tr("Что умеет Studio"), '']]],
  [tr("МТС Бизнес"), [
    ['balance', tr("Баланс"), 'number'],
    ['packages', tr("Остатки пакетов"), 'number'],
    ['charges', tr("Начисления"), 'numbers'],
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
    ['balance-account', tr("Баланс и лимит счёта"), 'account'],
    ['bulk', tr("Балансы номеров"), 'numbers'],
    ['statement-account', tr("Детализация счёта"), 'account start end excel'],
    ['extended', tr("Расширенная детализация номера"), 'number start end excel'],
    ['extended-account', tr("Расширенная детализация счёта"), 'account start end excel'],
    ['unpaid', tr("Неоплаченные счета"), 'accounts'],
    ['payments-account', tr("Платежи по счёту"), 'account start end'],
    ['prices', tr("Подключённые услуги с ценами"), 'number'],
    ['available-services', tr("Доступные услуги"), 'number'],
    ['available-blocks', tr("Доступные блокировки"), 'number'],
    ['comments', tr("Комментарии к номерам"), 'numbers'],
    ['comments-account', tr("Комментарии к счетам"), 'accounts'],
    ['forwarding', tr("Переадресации"), 'number'],
    ['tariffs', tr("Доступные тарифы"), 'number'],
    ['rental', tr("Абонентская плата"), 'number'],
    ['request', tr("Статус заявки по номеру"), 'number event start'],
    ['requests', tr("Заявки номера за сутки"), 'number start'],
    ['operation', tr("Статус операции"), 'event'],
    ['structure-inn', tr("Структура по ИНН"), 'inn page page_size'],
    ['structure-contract', tr("Структура по договору"), 'contract page page_size'],
    ['structure-account', tr("Структура по счёту"), 'account page page_size'],
    ['structure-msisdn', tr("Структура по телефону"), 'number'],
    ['delivery-phone', tr("Доставка счетов по номеру"), 'number'],
    ['sim-type', tr("Тип SIM"), 'number'],
    ['rules-account', tr("Правила списания по счёту"), 'account'],
    ['rules', tr("Правила списания по номеру"), 'number'],
    ['available-rules-account', tr("Доступные правила для счёта"), 'account'],
    ['available-rules', tr("Доступные правила для номера"), 'number'],
    ['country', tr("Коды стран МТС"), 'country'],
    ['http', tr("Статусы HTTP МТС"), 'code'],
    ['block-codes', tr("Справочник блокировок"), ''],
    ['location', tr("Международный роуминг · местоположение"), 'number'],
    ['structure-sim', tr("Структура по ICCID"), 'iccid'],
    ['personal-status', tr("Заявка на изменение персональных данных"), 'event number'],
    ['personal', tr("Подтверждение персональных данных"), 'number'],
    ['sim-list', tr("Доступные SIM-карты"), 'number page_size'],
  ].map(([key, title, keys]) => ['mts-' + key, title,
    ['codes', 'block-codes', 'country', 'http'].includes(key) ? keys : (keys + ' token').trim()])],
];

export const toolTitles = new Map(tools.flatMap(([, ops]) => ops.map(([key, title]) => [key, title])));
const mtsAdmin = new Set(['mts-location', 'mts-structure-sim', 'mts-personal-status', 'mts-personal', 'mts-sim-list']);
const external = new Set(['voice-sample', 'face-service', 'python', 'books', 'torrents', 'calendar', 'rates', 'youtube', 'video-info', 'dub']);

export function toolAllowed(key, restricted) {
  return toolTitles.has(key) && !(restricted && (key.startsWith('mts-') || external.has(key)));
}

const labels = {
  topic: tr("Тема презентации"), project_path: tr("Путь к файлу в этом проекте"),
  scenario: tr("Сценарий"), minutes_kind: tr("Форма протокола"), mark: tr("Водяной знак Word"),
  timeout: tr("Тайм-аут в секундах (10–600)"), bundle: tr("Файлы для архива"), plain: tr("Исходный TXT для дополнения (необязательно)"),
  pictures: tr("Иллюстрации для слайдов"), title: tr("Заголовок"), filename: tr("Имя файла без расширения"),
  pattern: tr("Шаблон имени без расширения"), format: tr("Формат результата"),
  annotations: tr("Сноски, комментарии, правки и термины Word"), max_chars: tr("Предел знаков"),
  first_rows: tr("Первые строки таблицы"), all_sheets: tr("Все заполненные листы"),
  shared: tr("Общие отметки баз (изменяет администратор)"), line_only: tr("Только строка поручения"), delimiter: tr("Разделитель"),
  doc: tr("Документ"), second: tr("Новая версия"), template: tr("Шаблон DOCX"),
  sheet: tr("Имя листа (по умолчанию первый)"), group: tr("Группировать по столбцу"),
  metric: tr("Показатели (пусто для количества)"), top: tr("Первые строки"), xlsx: 'XLSX, XLS, ODS, CSV, TSV',
  width: tr("Знаков в строке"), text: tr("Текст"), target: tr("Формат результата"),
  url: 'URL', query: tr("Название или автор"), person: tr("Фамилия"),
  filter: tr("Содержит"), start: tr("С даты"), end: tr("По дату"),
  term: tr("Слово или фраза"), source: tr("Название базы"), kind: tr("Расширение файла"),
  subject: tr("Объект или проект"), who: tr("Участник или исполнитель"), recent: tr("Сначала новые"),
  search_id: tr("Код предыдущего поиска"), trackers: tr("Трекеры Jackett через запятую"), category: tr("Категория"), book_format: tr("Формат книги"), results_limit: tr("Результатов (1–25)"),
  limit: tr("Строк на странице (1–100)"), status: tr("Статус"), export: tr("Результат"),
  days: tr("Дней вперёд без заданного периода (с просрочкой за 30 дней)"),
  hours: tr("Часов в неделю"), currency: tr("Валюта (например, USD)"),
  job_id: tr("Номер задания (необязательно)"), inn: tr("ИНН"), contract: tr("Номер договора"), page: tr("Номер страницы"), page_size: tr("Записей на странице"),
  numbers: tr("Номера с 7 через запятую"), accounts: tr("Лицевые счета через запятую"), country: tr("Страна или код"),
  token: 'MTS Business API · access_token', number: tr("Телефон (7…)"), account: tr("Лицевой счёт"),
  code: tr("Код ошибки"), event: 'EventID / messageId', excel: tr("Скачать Excel"),
  ocr_languages: tr("Языки распознавания"), media: tr("Медиафайл"), video: tr("Видео"), audio: tr("Новая дорожка"),
  other_site: tr("Другой сайт через обработчик Медиа"), include_video: tr("Скачать также видео"),
  playlist: tr("Показать плейлист (первые 30 роликов)"),
  fallback: tr("Если дорожки нет, взять оригинал или скачать звук и распознать его"),
  language: tr("Язык субтитров (ru, en, пусто — авто)"), track_language: tr("Язык дорожки (rus, eng)"),
  original_volume: tr("Громкость оригинала (0–1)"),
  spoken: tr("Язык записи для фоновой озвучки"), dubbing: tr("Режим озвучки"), startSec: tr("Начало в секундах"), length: tr("Длительность в секундах"),
  voice_language: tr("Язык озвучки"), sample: tr("Образец WAV от 0,5 до 15 секунд"),
  face_index: tr("Номер лица на первом фото (0 — самое крупное)"),
  target_indices: tr("Номера лиц на втором фото через запятую"), restore: tr("Восстановление лица"),
  mix: tr("Звуковая дорожка"), portrait: tr("Своё лицо"), photo: tr("Целевое фото"),
  print: 'PDF, JPG, PNG, TXT', archive: 'ZIP, TAR, 7z', mail: 'EML, MSG',
};
const accept = { sample: '.wav,audio/wav', doc: '', second: '', template: '.docx', xlsx: '.xlsx,.csv,.tsv,.xls,.ods', mail: '.eml,.msg', srt: '.srt,.vtt',
  bundle: '', plain: '.txt', pictures: '.png,.jpg,.jpeg,.webp',
  archive: '.zip,.tar,.7z,.tgz,.tar.gz,.tar.xz,.tar.bz2', print: '.pdf,.jpg,.jpeg,.png,.txt', video: 'video/*', audio: 'audio/*',
  media: 'video/*,audio/*', portrait: 'image/*', photo: 'image/*' };
const initial = { face_index: 0, timeout: 60, max_chars: '', first_rows: '', page: 1, page_size: 100, width: 42, top: 10, startSec: 0, length: '', hours: 40, original_volume: 0.3, limit: 100, days: '', results_limit: 25 };
const options = { target: 'pdf docx xlsx pptx txt odt ods odp csv rtf html epub fb2 mobi azw3'.split(' '),
  format: ['docx', 'pdf'],
  book_format: ['epub', 'fb2', 'mobi', 'azw3', 'pdf', 'txt', 'docx', 'rtf'],
  mix: ['replace', 'mix', 'add'] };
const hints = {
  'voice-sample': tr("До 500 знаков. Временный образец получает внутренний сервис. В библиотеке голосов он не сохраняется."),
  'face-service': tr("ReActor в ComfyUI. Нумерация с нуля, до 10 лиц. Сервис может сохранять исходные фото и результат."),
  'path-translate': tr("Укажите путь своего документа, например Отчёты/Итог.docx. Перед отправкой выберите языки и модель."),
  'plan-slides': tr("Запрос появится в поле чата. Согласуйте план и откройте «Презентация из текста или документа» в меню готового ответа."),
  'record-minutes': tr("В «Звуке» проверьте модель и форму протокола, затем нажмите «Расшифровать»."),
  minutes: tr("Черновик MD и DOCX из выдержек. Проверьте, все ли решения и поручения вошли."),
  python: tr("Нужен изолированный Python на сервере. Читайте файлы из input, сохраняйте результаты в output. Сеть выключена."),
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
  subtitles: tr("Загрузите SRT или VTT. Для перевода с исходными интервалами откройте «Перевод»."),
  dub: tr("Фоновые режимы используют внутренние подключения распознавания, перевода и чтения. До 600 секунд и 80 реплик. После передачи в «Звук» окно можно закрыть."),
  searchable: tr("PDF до 16 МиБ и 50 страниц. Текстовые страницы пропускаются. Для сканов исправляются поворот и наклон."),
  connections: tr("Совместные упоминания в соседних строках. Сверяйте имена, встречи и объекты с источником."),
  deadlines: tr("Поиск по строкам со словом «срок», «до» или «дедлайн» и датой ДД.ММ.ГГГГ или ГГГГ-ММ-ДД."),
  meetings: tr("Поиск по датам встреч, протоколов и совещаний в тексте и именах файлов."),
  face: tr("Загрузите две фотографии с согласия изображённых людей. Дальше отметьте глаза и рот."),
};

const BASE = '/api/my-files/tools';
const small = (title, run) => button(title, { type: 'button', class: 'btn btn-sm' }, run);

function recordPeriods(inputs, deadlines) {
  const choose = (label, days, status) => {
    const option = small(label, () => {
      const range = days && calendarRange(days, undefined, deadlines);
      inputs.start.value = range?.since || '';
      inputs.end.value = range?.until || '';
      if (deadlines) {
        inputs.days.value = '';
        inputs.status.value = status;
      }
      inputs.start.dispatchEvent(new Event('input', { bubbles: true }));
    });
    option.dataset.period = status === 'overdue' ? status : days;
    return option;
  };
  return el('div', { class: 'row record-periods' },
    deadlines ? choose(tr("Просрочено"), 0, 'overdue') : null,
    choose(tr("Сегодня"), 1, 'open'),
    choose(deadlines ? tr("Ближайшие 7 дней") : tr("Последние 7 дней"), 7, 'open'),
    choose(deadlines ? tr("Ближайшие 30 дней") : tr("Последние 30 дней"), 30, 'open'),
    choose(deadlines ? tr("Все сроки") : tr("Все даты"), 0, 'all'));
}

function control(key) {
  if (key === 'voice_language') return el('select', { class: 'input' },
    ...Object.entries({ auto: tr("Авто"), ru: 'Русский', en: 'English', zh: '中文', ja: '日本語', ko: '한국어',
      de: 'Deutsch', fr: 'Français', pt: 'Português', es: 'Español', it: 'Italiano' })
      .map(([value, name]) => el('option', { value }, name)));
  if (key === 'restore') return el('select', { class: 'input' },
    ...[['none', tr("Без восстановления")], ['codeformer', 'CodeFormer'], ['gfpgan', 'GFPGAN'], ['gpen', 'GPEN']]
      .map(([value, name]) => el('option', { value }, name)));
  if (key === 'spoken') return el('select', { class: 'input' },
    ...[['auto', tr("Авто")], ['ru', 'Русский'], ['en', 'English']].map(([value, name]) => el('option', { value }, name)));
  if (key === 'dubbing') return el('select', { class: 'input' },
    ...[['classic', tr("Одна дорожка, оставить форму открытой")], ['timed', tr("В фоне по репликам")],
      ['vot', tr("Публичный YouTube через Яндекс с местным резервом")],
      ['samples', tr("В фоне с временными образцами из видео")]].map(([value, name]) => el('option', { value }, name)));
  if (key === 'scenario') return el('select', { class: 'input' },
    ...knowledgeTasks.map(([label], index) => el('option', { value: String(index) }, label)));
  if (key === 'minutes_kind') return minutesKind();
  if (key === 'mark') return el('select', { class: 'input' },
    ...[['none', tr("Без водяного знака")], ['internal', tr("Для внутреннего пользования")],
      ['confidential', tr("Конфиденциально")], ['sample', tr("Образец")], ['draft', tr("Черновик")]]
      .map(([value, name]) => el('option', { value }, name)));
  if (key === 'ocr_languages') return el('select', { class: 'input' },
    ...[['both', 'RU + EN'], ['ru', 'RU'], ['en', 'EN']].map(([value, name]) => el('option', { value }, name)));
  if (key === 'category') return el('select', { class: 'input' },
    ...[['all', tr("Все")], ['books', tr("Книги")], ['movies', tr("Фильмы")], ['audiobooks', tr("Аудиокниги")], ['series', tr("Телепередачи")]]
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
    : key === 'token' ? 'password' : ['excel', 'line_only', 'recent', 'annotations', 'all_sheets', 'shared', 'playlist', 'fallback', 'catalogues', 'other_site', 'include_video'].includes(key) ? 'checkbox' : 'text';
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
  admin = false, quick, files = [], ask, books = {}, inline, pid, navigate } = {}) {
  if (!inline && !toolAllowed(start, restricted)) return;
  const selector = el('select', { id: inline ? null : 'tool-operation', class: 'input' });
  if (inline) selector.append(el('option', { value: '' }, inline.label));
  const panels = new Map();
  for (const [label, ops] of tools) {
    const group = el('optgroup', { label });
    for (const [key, title, fields] of ops) {
      if (!toolAllowed(key, restricted) || (mtsAdmin.has(key) && !admin)) continue;
      if (['path-translate', 'record-minutes'].includes(key) && (!navigate || restricted)) continue;
      if (key === 'path-translate' && !pid) continue;
      if (['kb-task', 'plan-slides'].includes(key) && !ask) continue;
      if (inline && !inline.keys.includes(key)) continue;
      if (quick?.alternative && key !== start && key !== quick.alternative) continue;
      group.append(el('option', { value: key }, title));
      panels.set(key, fields.split(' ').filter(Boolean));
    }
    if (group.children.length) selector.append(group);
  }
  selector.value = panels.has(start) ? start : inline ? '' : panels.keys().next().value || '';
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
    if (!panels.has(key)) { run.disabled = true; return; }
    const hint = key.startsWith('mts-') ? tr("МТС Бизнес API. Только чтение. Токен действует в этом окне, Studio его не сохраняет.") : hints[key];
    if (hint) fields.append(el('p', { class: 'muted small' }, hint));
    if (key === 'books' || key === 'torrents') fields.append(el('p', { class: 'muted small' },
      tr("Запрос будет отправлен в открытый каталог") + ' · ' + (key === 'books' ? 'Gutendex' : 'Internet Archive')));
    for (const name of panels.get(key)) {
      if (name === 'url' && inline) {
        inputs.url = inline.url;
        continue;
      }
      const input = inputs[name] = key === 'report' && ['sheet', 'group', 'metric'].includes(name)
        ? el('select', { class: 'input' }) : control(name);
      const label = key === 'python' && name === 'bundle' ? tr("Исходные файлы")
        : key === 'python' && name === 'text' ? 'Python'
        : name === 'catalogues' ? (key === 'torrents' ? tr("Искать через Jackett") :
        tr("Запросить настроенные Internet Archive, Флибусту, LibGen и Z-Library"))
        : name === 'when' ? (key === 'calendar' ? tr("Или месяц и год, например март 2026") : tr("Или сегодня, завтра"))
        : name === 'sheet' && key === 'table' ? tr("Имя нового листа") : name === 'start' && key === 'rates' ? tr("На дату или с даты")
        : name === 'text' && key === 'fill' ? tr("Черновик протокола") : labels[name] || name.toUpperCase();
      if (name === 'start' && (key === 'deadlines' || key === 'meetings')) {
        fields.append(recordPeriods(inputs, key === 'deadlines'));
      }
      fields.append(field(label, input));
    }
    if (inputs.text) inputs.text.value = text;
    if (key === 'kb-task') {
      run.textContent = tr("Вставить в чат");
      const drafts = new Map();
      let previous = null;
      inputs.scenario.onchange = () => {
        if (previous != null) drafts.set(previous, inputs.text.value);
        previous = inputs.scenario.selectedIndex;
        inputs.text.value = drafts.get(previous) ?? knowledgeTasks[previous][1];
      };
      inputs.scenario.onchange();
    }
    if (inputs.book_format) inputs.catalogues.onchange = () => {
      for (const fmt of ['djvu', 'doc']) {
        if (inputs.catalogues.checked) inputs.book_format.append(el('option', { value: fmt }, fmt.toUpperCase()));
        else inputs.book_format.querySelector('option[value="' + fmt + '"]')?.remove();
      }
    };
    if (inputs.book_format) inputs.book_format.onchange = () => {
      if (books?.results) showBooks(books.results);
    };
    if (inputs.dubbing) {
      inputs.dubbing.onchange = () => {
        inputs.spoken.closest('.field').hidden = inputs.spoken.disabled = ['classic', 'vot'].includes(inputs.dubbing.value);
      };
      inputs.dubbing.onchange();
    }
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
        inputs.doc.accept = '.epub,.fb2,.fb2.zip,.fbz,.mobi,.azw,.prc,.azw3,.pdf,.docx,.odt,.rtf,.txt,.md,.html';
        inputs.target.value = 'epub';
        inputs.doc.onchange = () => {
          const suffix = inputs.doc.files[0]?.name.split('.').pop().toLowerCase();
          if (suffix === inputs.target.value) inputs.target.value = suffix === 'epub' ? 'azw3' : 'epub';
        };
      } else if (quick.id === 'djvu') {
        inputs.doc.accept = '.djvu,.djv';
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
      result.append(el('p', { class: 'muted small' }, data.source));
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
    } else if (key === 'inspect' && data.reports) {
      for (const [sheet, report] of Object.entries(data.reports)) {
        result.append(el('h3', {}, sheet));
        present(key, report);
      }
    } else if (key === 'inspect') {
      result.append(el('p', {}, tr("Строк данных") + ' · ' + data.rows));
      grid(data.columns, data.preview.map(row => data.columns.map(key => row[key])));
      const types = { number: tr("Число"), text: tr("Текст"), date: tr("Дата") };
      grid([tr("Столбец"), tr("Тип"), tr("Пропуски"), tr("Минимум"), tr("Среднее значение"),
        tr("Медиана"), tr("Максимум"), tr("Сумма")], data.stats.map((s, i) =>
        [data.columns[i], types[s.type], s.missing, s.min, s.mean, s.median, s.max, s.sum]));
    } else if (key === 'video-info' && data.entries) {
      result.append(el('p', {}, data.title + ' · ' + (data.count ?? '≥ ' + data.entries.length)));
      grid(['№', tr("Заголовок"), 's'], data.entries.map((entry, i) => [i+1, entry.title, entry.duration]));
    } else if (key === 'video-info') {
      result.append(el('p', {}, data.title), el('p', {}, [data.channel, (data.duration ?? '—') + ' s',
        data.quality.map(n => n + 'p').join(', ')].join(' · ')));
      for (const [label, tracks] of [[tr("Субтитры"), data.subtitles], [tr("Автоматические субтитры"), data.automatic],
        [tr("Машинный перевод"), data.translated]]) {
        if (tracks?.length) result.append(el('details', {}, el('summary', {}, label), tracks.join(', ')));
      }
    } else if (key === 'probe') {
      const format = data.format;
      result.append(el('p', {}, [format.format_name, (format.duration ?? '—') + ' s', (format.size ?? '—') + ' B'].join(' · ')));
      grid([tr("Поток"), tr("Кодек"), tr("Размер или частота"), tr("Кадры/с"), 'bit/s', tr("Язык")], data.streams.map(s =>
        [s.codec_type, s.codec_name, s.width ? s.width + ' × ' + s.height : s.sample_rate ? s.sample_rate + ' Hz' : null,
          s.codec_type === 'video' ? s.avg_frame_rate || s.r_frame_rate : '', s.bit_rate, s.tags?.language]));
    } else if (key === 'mts-codes' && data.url) {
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

  function catalogLink(value, magnet = false) {
    if (typeof value !== "string") return false;
    try {
      const url = new URL(value);
      return magnet ? url.protocol === "magnet:" : ["http:", "https:"].includes(url.protocol) && !url.username && !url.password;
    } catch { return false; }
  }

  function showBooks(items, data = books) {
    result.replaceChildren();
    if (data.search_id) {
      result.append(el('p', {}, tr("Код поиска") + ' · ' + data.search_id));
      if (data.unavailable?.length) result.append(el('p', {}, tr("Недоступны") + ' · ' + data.unavailable.join(', ')));
      if (data.quota != null) result.append(el('p', {}, 'Z-Library · ' + tr("Осталось") + ' · ' + data.quota));
    }
    const format = inputs.book_format?.value || 'epub';
    if (!items.length) show(tr("Совпадений нет"));
    for (const [i, item] of items.entries()) {
      const ext = item.format || format;
      const get = small(tr("Получить {0}", ext.toUpperCase()), async () => {
        get.disabled = true;
        const mine = version;
        try {
          const book = item.available ? await lookup('catalogue-book', { search_id: data.search_id, row: i+1 })
            : await lookup('book', { number: String(item.id), book_format: format });
          const content = await book.blob();
          if (mine === version) offer(content, (item.id || 'book-' + (i+1)) + '.' + ext);
        } catch (e) { if (mine === version) status.textContent = words(e); }
        finally { get.disabled = false; }
      });
      const caption = (i+1) + '. ' + item.title;
      const meta = [...(item.authors || []), item.source, item.year || item.date, item.language, item.format,
        item.size, item.seeds != null ? tr("Сидов") + ' ' + item.seeds : '', item.private ? tr("Закрытая раздача") : ''];
      result.append(el('p', {}, catalogLink(item.url) ? el('a', { href: item.url, rel: 'noreferrer', target: '_blank' }, caption) : caption,
        ' ' + meta.filter(Boolean).join(' · ') + ' ', catalogLink(item.torrent) ? el('a', { href: item.torrent, rel: 'noreferrer' }, '.torrent')
          : catalogLink(item.magnet, true) ? el('a', { href: item.magnet, rel: 'noreferrer' }, 'magnet') : item.id || item.available ? get : null));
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
        const prop = ['event', 'person', 'term', 'currency', 'filter', 'url', 'code', 'country'].includes(name) ? 'query'
          : ['account', 'accounts', 'numbers', 'iccid', 'inn', 'contract'].includes(name) ? 'number' : name === 'results_limit' ? 'limit' : name;
        opts[prop] = input.type === 'checkbox' ? input.checked : input.type === 'number' ? Number(input.value) : input.value;
      }
    }
    if (analysis) Object.assign(opts, analysis.read());
    if (key === 'path-translate') {
      const path = (opts.project_path || '').replaceAll('\\', '/');
      const response = await api('POST', '/api/chat-projects/' + encodeURIComponent(pid) + '/files/translation-source',
        { path }, { signal });
      const file = new File([await response.blob()], path.split('/').pop());
      if (mine !== version || signal.aborted) return;
      finish();
      navigate('translate?action=document', file);
      return;
    }
    if (key === 'record-minutes') {
      if (!files.length) throw new Error(tr("Выберите файл"));
      finish();
      navigate('transcribe?action=minutes&form=' + opts.minutes_kind, files[0]);
      return;
    }
    if (key === 'plan-slides') {
      if (!opts.topic?.trim()) throw new Error(tr("Тема презентации"));
      ask(null, tr("Подготовь презентацию на тему «{0}». Сначала предложи план и дождись моего согласия. Затем выдай текст с титулом #, заголовками ##, списками и заметками докладчика с >.", opts.topic));
      finish();
      return;
    }
    if (key === 'kb-task') {
      if (inputs.text.value.trim()) ask(null, inputs.text.value.trim());
      finish();
      return;
    }
    if (key === 'jobs') {
      const data = await api('POST', '/api/jobs/history', { id: opts.job_id || '', page: opts.page || 1 }, { signal });
      if (mine !== version) return;
      if (!opts.job_id && data.queues) {
        grid([tr("Раздел"), tr("В очереди"), tr("В работе")], Object.entries(data.queues)
          .map(([section, q]) => [section, q.queued, q.running]));
      }
      if (!data.items.length) return show(tr("Совпадений нет"));
      for (const item of data.items) {
        const link = el('a', { href: '#/' + item.href, class: 'btn btn-sm' }, item.section + ' · ' + item.state);
        link.addEventListener('click', finish);
        result.append(link);
        if (!opts.job_id) result.append(small(tr("Результаты задания"), () => {
          inputs.job_id.value = item.id;
          inputs.page.value = '1';
          run.click();
        }));
        show([item.id, new Date(item.started * 1000).toLocaleString(language()),
          ...(item.finished ? [new Date(item.finished * 1000).toLocaleString(language())] : []),
          ...(item.log || [])].join('\n'));
        if (item.result_text) {
          show(item.result_text.length > 2000 ? item.result_text.slice(0, 2000) + '…' : item.result_text);
          const href = URL.createObjectURL(new Blob([item.result_text], { type: 'text/plain;charset=utf-8' }));
          urls.push(href);
          result.append(el('a', { class: 'btn btn-sm', href, download: item.section + '.txt' }, tr("Полный текст TXT")));
        }
        for (const file of item.results || []) {
          const href = (item.section === 'media' ? '/api/media-workbench/library/' : '/api/media/') + encodeURIComponent(file.id);
          result.append(el('a', { class: 'btn btn-sm', href: href + '?download=1', download: '' }, file.name));
        }
        if (!item.results?.length && item.files?.length) show(item.files.join('\n'));
      }
      if (data.more) result.append(small(tr("Далее"), () => { inputs.page.stepUp(); run.click(); }));
      return;
    }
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
      if (key === 'dub' && media.id) {
        const link = el('a', { class: 'btn btn-sm', href: '#/transcribe?id=' + encodeURIComponent(media.id) },
          tr("Открыть задание в «Звуке»"));
        link.addEventListener('click', finish);
        result.append(link);
        status.textContent = tr("Задание принято");
      } else if (key === 'probe') present(key, await media.json());
      else offer(await media.blob(), 'video.mp4');
      return;
    }
    let response;
    if (key.startsWith('mts-') || ['books', 'torrents', 'rates', 'calendar', 'youtube', 'video-info'].includes(key)) {
      const progress = message => { status.textContent = message; };
      if (key === 'video-info' && opts.other_site) {
        if (opts.playlist) throw new Error(tr("Список роликов доступен для YouTube"));
        response = await mediaTask('site-info', [], opts, signal, progress);
      } else response = await lookup(key, opts);
      if (mine !== version) return;
      if (key === 'youtube' && response.missing_track && opts.fallback) {
        response = await mediaTask('captions', [], opts, signal, progress);
        if (mine !== version) return;
      } else if (key === 'youtube' && opts.include_video && response.srt) {
        response.video = await mediaTask('with-video', [], opts, signal, progress);
        if (mine !== version) return;
      }
    } else {
      if (key === 'voice-sample' || key === 'face-service') {
        if (files.length !== (key === 'voice-sample' ? 1 : 2)) throw new Error(tr("Выберите файл"));
        if (!window.confirm(tr("У вас есть согласие на обработку? Передать выбранные файлы и текст внутреннему сервису?"))) return;
        opts.confirmed = true;
        if (key === 'voice-sample') files.push(new File([inputs.text.value], 'source.txt'));
      } else if (key === 'python') {
        if (!window.confirm(tr("Запустить этот код Python с выбранными файлами на сервере?"))) return;
        opts.confirmed = true;
        files.push(new File([inputs.text.value], 'main.py'));
      } else if (inputs.text && (!files.length || key === 'fill' || key === 'write')) {
        files.push(new File([inputs.text.value], key === 'subtitles' ? 'cues.srt' : 'source.txt'));
      }
      if (inputs.pictures) files.push(...inputs.pictures.files);
      if (!files.length) throw new Error(tr("Выберите файл"));
      response = await fileRequest(key, files, { ...opts, preview, summary: ['compare', 'report', 'subtitles'].includes(key) });
      if (version !== mine) return;
      if (key === 'report') {
        result.append(el('p', {}, tr("Строк до и после отбора") + ' · ' + response.before + ' → ' + response.rows));
        if (response.skipped) result.append(el('p', { class: 'error' },
          tr("Пропущено нечисловых значений") + ' · ' + response.skipped + ' · ' + response.examples.join(', ')));
        grid(response.columns, response.preview);
        if (preview) return;
      }
      if (key === 'subtitles') {
        const metrics = { cues: tr("Реплики"), fast: tr("Быстрее 17 знаков в секунду"), wide: tr("Длиннее 42 знаков"),
          lines: tr("Больше двух строк"), overlap: tr("Перекрытия"), short: '< 0.8 s', long: '> 6 s' };
        grid([tr("Параметр"), tr("Было"), tr("Стало")], Object.entries(metrics).map(([k, title]) =>
          [title, response.before[k], response.after[k]]));
      }
      if (key === 'compare') {
        result.append(el('p', {}, response.changes ? tr("Изменений") + ' · ' + response.changes : tr("Тексты совпадают")));
        if (response.changes) grid([tr("Было"), tr("Стало")], response.pairs);
      }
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
      if (books && key === 'books') Object.assign(books, response, { search_id: response.search_id || '' });
      showBooks(response.results, response);
    } else if ('text' in response) {
      if (response.text) show(response.text);
      if (response.video) result.append(el('a', { class: 'btn btn-sm', download: '', href: response.video }, tr("Скачать видео")));
      if (response.srt) {
        result.append(el('p', {}, response.language + ' · ' + (response.translated ? tr("Машинный перевод") : response.automatic ? tr("Автоматические субтитры") : tr("Субтитры"))));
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
