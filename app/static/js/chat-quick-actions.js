import { tr } from './i18n.js';
import { PDF_ACTIONS } from './pdf-tools.js';
import { button, el } from './ui.js';

const DOWNLOAD = 'media/download?action=download';

const GROUPS = [
  [tr("Скачивание и монтаж"), [
    ['download', tr("Скачать ролик"), DOWNLOAD],
    ['download-site', tr("Скачать видео с другого сайта"), DOWNLOAD],
    ['download-range', tr("Скачать отрывок или часть плейлиста"), 'media/download?action=range'],
    ['trim', tr("Нарезать видео"), 'media/edit?action=trim'],
    ['merge', tr("Склеить видео"), 'media/edit?action=merge'],
    ['burn', tr("Вшить субтитры"), 'media/edit?action=burn'],
    ['frame', tr("Кадр из видео"), 'media/edit?action=frame'],
    ['compress', tr("Сжать видео"), 'media/edit?action=compress'],
    ['audio', tr("Звук из видео"), 'media/edit?action=audio'],
  ]],
  [tr("Чат и файлы"), [
    ['files', tr("Мои файлы"), 'myfiles'],
    ['jobs', tr("Мои задания")],
    ['attach', tr("Прикрепить файл")],
    ['results', tr("Скачать готовый файл")],
    ['project-file', tr("Прикрепить файл проекта")],
    ['zip', tr("Упаковать в ZIP")],
    ['document', tr("Составить документ")],
  ]],
  [tr("Расшифровка и озвучка"), [
    ['transcribe', tr("Расшифровать запись"), 'transcribe'],
    ['speakers', tr("Стенограмма по говорящим"), 'transcribe?action=speakers'],
    ['minutes', tr("Протокол по стенограмме"), 'transcribe?action=minutes'],
    ['speech', tr("Озвучить текст"), 'speech'],
    ['voices', tr("Голоса для озвучки"), 'speech?action=voices'],
    ['own-voice', tr("Озвучить своим голосом"), 'speech?action=own-voice'],
  ]],
  [tr("Сканы и PDF"), [
    ['scan', tr("Распознать скан"), 'ocr'],
    ['pdf-layer', tr("PDF с поиском"), 'ocr?action=pdf'],
    ['pdf-tables', tr("Таблицы из PDF"), 'ocr?action=xlsx'],
    ['pdf-text', tr("Текст из PDF"), 'ocr?action=txt'],
    ...[...PDF_ACTIONS].map(([operation, title]) => [`pdf-tool-${operation}`, title, `ocr?pdf=${operation}`]),
  ]],
  [tr("Фото и видео"), [
    ['draw', tr("Нарисовать картинку"), 'photo'],
    ['animate', tr("Оживить картинку"), 'video'],
    ['image-edit', tr("Изменить картинку"), 'photo?action=edit'],
    ['upscale', tr("Улучшить фото"), 'photo?action=upscale'],
  ]],
  [tr("Интернет и знания"), [
    ['video-summary', tr("О чём ролик"), null, tr("Кратко перескажи ролик по его субтитрам. Ссылка на YouTube: ")],
    ['web-search', tr("Найти в интернете"), null, tr("Найди в интернете и приведи ссылки на источники. Что найти: ")],
    ['web-page', tr("Прочитать страницу"), null, tr("Прочитай страницу и кратко перескажи её. Адрес: ")],
    ['knowledge', tr("Спросить базу знаний")],
  ]],
];

/** Встроенные действия открывают раздел или готовят инструмент для следующего сообщения. */
export function quickActions({ navigate, run }) {
  const groups = GROUPS.map(([label, actions]) => {
    const controls = actions.map(([id, title, route, prompt]) =>
      button(el('span', { class: 'chat-quick-label' }, title),
        { class: 'chip chat-quick-action', 'data-quick-action': id, title },
        () => route ? navigate(route) : run(id, prompt)));
    return el('section', { class: 'chat-quick-group' },
      el('h3', {}, label), el('div', { class: 'chat-quick-grid' }, ...controls));
  });
  return el('div', { class: 'chat-quick', role: 'group', 'aria-label': tr("Быстрые действия") }, ...groups);
}
