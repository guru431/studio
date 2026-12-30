import { tr } from './i18n.js';
import { AUDIO_TASKS } from './sections-meta.js';
import { PDF_ACTIONS } from './pdf-tools.js';
import { button, el } from './ui.js';
import { toolAllowed, toolTitles } from './studio-tools.js';

const DOWNLOAD = 'media/download?action=download';
const tool = (start, title, keywords = '', options = {}) =>
  ({ id: start, title: title || toolTitles.get(start), start, keywords, ...options });

const GROUPS = [
  ['download', tr("Скачивание и перевод роликов"), [
    { id: 'download', title: tr("Скачать ролик"), route: DOWNLOAD, keywords: 'YouTube' },
    { id: 'download-site', title: tr("Скачать видео с другого сайта"), route: DOWNLOAD },
    { id: 'download-range', title: tr("Скачать отрывок или часть плейлиста"), route: 'media/download?action=range' },
    tool('youtube', tr("Субтитры ролика"), 'YouTube TXT SRT', { route: 'media/download?action=youtube' }),
    { id: 'video-summary', title: tr("О чём ролик"), keywords: 'YouTube',
      prompt: tr("Кратко перескажи ролик по его субтитрам. Ссылка на YouTube: ") },
    tool('video-info', tr("Сведения о ролике"), 'YouTube', { route: 'media/download?action=video-info' }),
    tool('dub', tr("Перевести ролик с озвучкой"), 'YouTube MP4', { route: 'media/download?action=dub' }),
  ]],
  ['files', tr("Чат и файлы"), [
    tool('help'),
    { id: 'files', title: tr("Мои файлы"), route: 'myfiles' },
    { id: 'jobs', title: tr("Мои задания") },
    { id: 'attach', title: tr("Прикрепить файл") },
    { id: 'results', title: tr("Скачать готовый файл") },
    { id: 'project-file', title: tr("Прикрепить файл проекта") },
    { id: 'share', title: tr("Поделиться файлом или папкой по ссылке") },
  ]],
  ['transcribe', tr("Расшифровка и протоколы"), [
    { id: 'transcribe', title: AUDIO_TASKS.transcribe, route: 'transcribe', keywords: 'MP3 audio' },
    { id: 'speakers', title: tr("Стенограмма по говорящим"), route: 'transcribe?action=speakers' },
    { id: 'minutes', title: tr("Протокол по стенограмме"), route: 'transcribe?action=minutes' },
    tool('fill', tr("Заполнить шаблон протокола Word"), 'DOCX'),
  ]],
  ['speech', tr("Озвучка"), [
    { id: 'speech', title: AUDIO_TASKS.speech, route: 'speech', keywords: 'MP3 audio' },
    { id: 'voices', title: tr("Голоса для озвучки"), route: 'speech?action=voices' },
    { id: 'own-voice', title: tr("Озвучить своим голосом"), route: 'speech?action=own-voice' },
  ]],
  ['subtitles', tr("Субтитры"), [
    { id: 'translate-srt', title: tr("Перевести субтитры"), route: 'translate?action=subtitles', keywords: 'SRT' },
    tool('subtitles', tr("Поправить субтитры"), 'SRT', { route: 'media/edit?action=subtitles' }),
    { id: 'burn', title: tr("Вшить субтитры"), route: 'media/edit?action=burn', keywords: 'SRT' },
  ]],
  ['edit', tr("Монтаж и обработка медиа"), [
    { id: 'trim', title: tr("Нарезать видео"), route: 'media/edit?action=trim' },
    { id: 'merge', title: tr("Склеить видео"), route: 'media/edit?action=merge' },
    tool('track', tr("Заменить звук в видео"), 'MP3 MP4', { route: 'media/edit?action=track' }),
    { id: 'frame', title: tr("Кадр из видео"), route: 'media/edit?action=frame' },
    { id: 'compress', title: tr("Сжать видео"), route: 'media/edit?action=compress' },
    { id: 'audio', title: AUDIO_TASKS.media, route: 'media/edit?action=audio', keywords: 'MP3 audio' },
    tool('probe', null, 'FFprobe MP4', { route: 'media/edit?action=probe' }),
  ]],
  ['documents', tr("Документы и почта"), [
    tool('extract', tr("Кратко о документе"), 'DOCX PDF PPTX EPUB FB2'),
    { id: 'translate-document', title: tr("Перевести документ"), route: 'translate?action=document',
      keywords: 'DOCX XLSX PDF Word Excel' },
    tool('compare', tr("Сравнить версии"), 'DOCX Word'),
    { id: 'document', title: tr("Составить документ"), keywords: 'PDF' },
    tool('document', null, 'DOCX PDF MD', { id: 'markdown-file' }),
    tool('write', null, 'TXT'),
    tool('slides', tr("Сделать презентацию"), 'PPTX PowerPoint'),
    tool('merge', tr("Документы по шаблону"), 'DOCX XLSX Word Excel CSV', { id: 'word-merge' }),
    tool('convert', tr("Конвертировать документ"), 'PDF Word Excel PowerPoint DOCX XLSX PPTX'),
    tool('mail', tr("Прочитать письмо"), 'EML MSG'),
  ]],
  ['print', tr("Печать и отправка на ПК"), [
    tool('print', tr("Распечатать файл или текст"), 'PDF JPG PNG TXT'),
    { id: 'computer', title: tr("Отправить файл или плейлист на ПК") },
  ]],
  ['tables', tr("Таблицы"), [
    tool('table', tr("Сделать таблицу Excel"), 'XLSX CSV TSV JSON'),
    tool('inspect', tr("Анализ таблицы"), 'XLSX Excel CSV TSV'),
    tool('report', tr("Итоги по таблице"), 'XLSX Excel CSV TSV'),
  ]],
  ['archives', tr("Архивы"), [
    tool('unpack', null, 'ZIP 7z TAR'),
    tool('pack', null, 'ZIP'),
    { id: 'zip', title: tr("Упаковать в ZIP") },
  ]],
  ['pdf', tr("Сканы и PDF"), [
    { id: 'scan', title: tr("Распознать скан"), route: 'ocr' },
    { id: 'handwriting', title: tr("Рукописная запись"), route: 'ocr?action=handwriting' },
    { id: 'pdf-layer', title: tr("PDF с поиском"), route: 'ocr?action=pdf' },
    { id: 'pdf-tables', title: tr("Таблицы из PDF"), route: 'ocr?action=xlsx', keywords: 'XLSX Excel' },
    { id: 'pdf-text', title: tr("Текст из PDF"), route: 'ocr?action=txt', keywords: 'OCR TXT' },
    ...[...PDF_ACTIONS].map(([operation, title]) => ({ id: `pdf-tool-${operation}`, title, route: `ocr?pdf=${operation}` })),
  ]],
  ['books', tr("Книги и торренты"), [
    tool('convert', tr("Книга в другой формат"), 'EPUB FB2 MOBI AZW3 Kindle PDF', { id: 'convert-book' }),
    tool('convert', 'DjVu → PDF', 'DjVu в PDF', { id: 'djvu' }),
    tool('books', tr("Найти книгу"), 'EPUB'),
    tool('books', tr("Получить книгу из результатов"), 'EPUB', { id: 'get-book' }),
    tool('torrents', tr("Найти на торрентах")),
  ]],
  ['web', tr("Веб-поиск и справочные данные"), [
    { id: 'work-research', title: tr("Справка из интернета"), work: 'research' },
    { id: 'work-monitor', title: tr("Ежедневные новости"), work: 'monitor' },
    { id: 'web-search', title: tr("Найти в интернете"), prompt: tr("Найди в интернете и приведи ссылки на источники. Что найти: ") },
    { id: 'web-page', title: tr("Прочитать страницу"), prompt: tr("Прочитай страницу и кратко перескажи её. Адрес: ") },
    tool('rates', null, 'USD EUR RUB'),
    tool('calendar', tr("Производственный календарь")),
  ]],
  ['images', tr("Фото и видео"), [
    { id: 'draw', title: tr("Нарисовать картинку"), route: 'photo' },
    { id: 'animate', title: tr("Оживить картинку"), route: 'video' },
    { id: 'image-edit', title: tr("Изменить картинку"), route: 'photo?action=edit' },
    { id: 'upscale', title: tr("Улучшить фото"), route: 'photo?action=upscale' },
    tool('face'),
  ]],
  ['knowledge', tr("База знаний"), [
    { id: 'work', title: tr("Рабочие записи"), work: 'list', keywords: tr("Поручение, регламент, чек-лист") },
    { id: 'work-meeting', title: tr("Подготовить встречу"), work: 'meeting' },
    { id: 'work-trip', title: tr("Собрать пакет в поездку"), work: 'trip' },
    { id: 'work-review', title: tr("Проверить письмо или презентацию"), work: 'material' },
    { id: 'work-note', title: tr("Записать заметку"), work: 'note' },
    { id: 'knowledge', title: tr("Спросить базу знаний") },
    { id: 'kb-source', title: tr("Сверить ответ с источником"), keywords: 'XLSX Excel' },
    { id: 'kb-password', title: tr("Временно показать скрытый пароль") },
    tool('mentions'),
    tool('person'), tool('connections'), tool('meetings'), tool('deadlines', tr("Сроки")),
    tool('deadlines', tr("Отметить срок"), '', { id: 'mark-deadline' }),
    { id: 'kb-file', title: tr("Файл из базы знаний") },
    { id: 'kb-document', title: tr("Документ из базы целиком") },
  ]],
  ['mts', tr("МТС Бизнес"), [
    tool('mts-balance'), tool('mts-packages'), tool('mts-charges'), tool('mts-payments'),
    tool('mts-statement', null, 'XLSX Excel'),
    tool('mts-plan', tr("Тариф и услуги"), '', { alternative: 'mts-services' }),
    tool('mts-structure'),
    tool('mts-delivery', tr("Настройки счёта"), '', { alternative: 'mts-promise' }),
    tool('mts-status', tr("Заявки и операции"), 'EventID messageId'),
    tool('mts-codes', tr("Коды ошибок и блокировок"), '', { alternative: 'mts-blocks' }),
  ]],
];

function groupFor(name) {
  if (!name) return '';
  const ext = name.split('.').pop().toLowerCase();
  if (ext === 'pdf') return 'pdf';
  if (ext === 'srt') return 'subtitles';
  if (['xlsx', 'xls', 'ods', 'csv', 'tsv'].includes(ext)) return 'tables';
  if (['epub', 'fb2', 'mobi', 'azw3', 'djvu'].includes(ext)) return 'books';
  if (['docx', 'doc', 'pptx', 'txt', 'md', 'eml', 'msg'].includes(ext)) return 'documents';
  if (['zip', '7z', 'tar', 'tgz', 'gz'].includes(ext)) return 'archives';
  if (['wav', 'mp3', 'ogg', 'opus', 'm4a', 'aac', 'flac'].includes(ext)) return 'transcribe';
  if (['mp4', 'mkv', 'mov', 'avi', 'webm'].includes(ext)) return 'edit';
  if (['png', 'jpg', 'jpeg', 'webp'].includes(ext)) return 'images';
  return 'files';
}

const normalize = text => text.toLowerCase().replaceAll('ё', 'е');

/** A shortcut prepares an explicit operation. Only the form's submit button starts work. */
export function quickActions({ run, unavailable, file = '', restricted = false }) {
  const search = el('input', { type: 'search', class: 'input', placeholder: tr("Что сделать?"), 'aria-label': tr("Что сделать?") });
  const ready = el('input', { type: 'checkbox' });
  const all = el('option', { value: '' });
  const group = el('select', { class: 'input', 'aria-label': tr("Группа действий") }, all);
  const groups = GROUPS.map(([key, label, actions]) => {
    const option = el('option', { value: key }, label);
    group.append(option);
    const controls = actions.map(action => {
      const { id, title, keywords, start, alternative } = action;
      const terms = normalize([title, label, keywords, id, toolTitles.get(start), toolTitles.get(alternative)].join(' '));
      const node = button(el('span', { class: 'chat-quick-label' }, title),
        { class: 'chip chat-quick-action', 'data-quick-action': id, title }, () => run(action));
      return { node, action, terms };
    });
    const notes = el('div', { class: 'chat-quick-notes', hidden: true });
    const section = el('section', { class: 'chat-quick-group' },
      el('div', { class: 'chat-quick-heading' }, el('h3', {}, label), notes),
      el('div', { class: 'chat-quick-grid' }, ...controls.map(c => c.node)));
    return { key, option, section, controls, notes };
  });
  const none = el('p', { class: 'muted small', hidden: true, role: 'status' }, tr("Действий не найдено"));
  function filter() {
    const words = normalize(search.value).trim().split(/\s+/);
    let count = 0, matches = 0;
    for (const { option, controls, notes } of groups) {
      let enabled = 0;
      const links = new Map();
      for (const { node, action, terms } of controls) {
        const allowed = action.start ? toolAllowed(action.start, restricted)
          : !restricted || (!action.prompt && !action.work && !['computer', 'share'].includes(action.id));
        const needed = unavailable(action);
        node.title = needed ? action.title + ' · ' + needed.reason : action.title;
        const show = allowed && (!ready.checked || !needed);
        if (show) enabled++;
        node.hidden = !show || !words.every(word => terms.includes(word));
        if (!node.hidden && needed) links.set(`${needed.section}/${needed.reason}`, needed);
      }
      notes.replaceChildren(...Array.from(links.values(), ({ section, reason }) =>
        el('a', { class: 'small', href: '#/settings/' + section }, reason)));
      notes.hidden = !links.size;
      count += enabled;
      option.hidden = !enabled;
    }
    if (group.selectedOptions[0]?.hidden) group.value = '';
    for (const { key, section, controls } of groups) {
      section.hidden = (group.value !== '' && group.value !== key) || controls.every(c => c.node.hidden);
      if (!section.hidden) matches++;
    }
    all.textContent = tr("Все действия ({0})", count);
    none.hidden = matches > 0;
  }
  ready.onchange = filter;
  search.oninput = () => { group.value = ''; filter(); };
  group.onchange = () => { search.value = ''; filter(); };
  const root = el('div', { class: 'chat-quick', role: 'group', 'aria-label': tr("Быстрые действия") },
    el('div', { class: 'row quick-filter' }, search, group, el('label', { class: 'check' }, ready, tr("Доступно сейчас"))), none, ...groups.map(g => g.section));
  root.setRestricted = value => {
    restricted = value;
    filter();
  };
  // A restored draft keeps its file. Suggest a group only when the attachment changes.
  let current = file;
  root.suggestFor = name => {
    if (name === current || search.value) return;
    current = name;
    group.value = groupFor(name);
    filter();
  };
  filter();
  return root;
}
