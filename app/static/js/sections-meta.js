import { tr } from './i18n.js';
/* Реестр разделов — один источник имён, значков и порядка для рельса и нижней панели (app.js,
 * mobile-navigation.js), заголовков вкладки браузера, «Поиска», «В работе», блокировки, настроек и формы
 * подключения. `group` — пункт навигации, внутри которого разделы открываются вкладками.
 * id — адрес (#/<id>) и раздел API, не меняется при смене имени. Имена совпадают с sections.NAMES сервера —
 * сверяет tests/test_sections_meta.py; словарь — docs/glossary.md.
 * `history: false` — история раздела не в Студии (чаты — на компьютерах или на сервере Open WebUI): раздела нет в
 * «Поиске» (search.TITLES), в «Удалить всю историю» и в разделах подключений (моделей подключений у него нет);
 * `eraseRemote: true` — удаление всей истории также ставит внешние диалоги в очередь удаления;
 * `settings: false` — у раздела нет страницы настроек. */

export const AUDIO_TASKS = {
  speech: tr("Озвучить текст"), transcribe: tr("Расшифровать запись"), media: tr("Извлечь звук из видео"),
};

export const SECTIONS = [
  { id: 'chat', name: tr("Проекты"), hint: tr("Чтобы писать в чат, выберите модель в настройках раздела «Проекты»") },
  { id: 'photo', name: tr("Фото"), group: 'generation', hint: tr("Чтобы генерировать фото, выберите модель в настройках раздела «Фото»") },
  { id: 'video', name: tr("Видео"), group: 'generation', hint: tr("Чтобы делать видео, выберите модель в настройках раздела «Видео»") },
  { id: 'speech', name: tr("Аудио"), group: 'generation', hint: tr("Чтобы озвучивать текст, выберите модель в настройках раздела «Аудио»") },
  { id: 'transcribe', name: tr("Звук"), group: 'recognition',
    hint: tr("Чтобы расшифровывать записи, выберите модель в настройках раздела «Звук»") },
  { id: 'ocr', name: tr("Сканы"), group: 'recognition', hint: tr("Чтобы распознавать сканы, выберите модель в настройках раздела «Сканы»") },
  { id: 'media', name: tr("Медиа"), history: false, settings: false, shortcut: false },
  { id: 'translate', name: tr("Перевод"), hint: tr("Чтобы переводить, выберите модель в настройках раздела «Перевод»") },
  { id: 'cleaner', name: tr("Очистка"), history: false, eraseRemote: true, settings: false, shortcut: 0 },
  { id: 'owui', name: tr("Open WebUI"), history: false, settings: false },
  { id: 'code', name: tr("Агенты"), history: false },
];

export const GROUPS = {
  generation: tr("Генерация"),
  recognition: tr("Распознавание"),
};

// В полной нижней панели восемь кнопок. Доступное имя и подсказка остаются полными.
export const SHORT_NAV_NAMES = {
  chat: [tr("Проект"), tr("Пр.")], generation: [tr("Генер."), tr("Ген.")],
  recognition: [tr("Распозн."), tr("Расп.")], media: [tr("Мед.")],
  translate: [tr("Перев."), tr("Пер.")], cleaner: [tr("Очист."), tr("Оч.")],
  owui: ['WebUI', 'Web'], code: [tr("Аг.")],
};

const parents = new Map(SECTIONS.map(({ id, group }) => [id, group]));

export function navigationId(section) {
  return parents.get(section) || section;
}

/** Пункт верхнего уровня и разделы, которые он открывает. */
export const NAVIGATION = [...new Set(SECTIONS.map(({ id }) => navigationId(id)))].map((id) => {
  const sections = SECTIONS.filter((s) => navigationId(s.id) === id);
  return { id, name: GROUPS[id] || sections[0].name, sections };
});

/** Имена разделов и служебных экранов. */
export const NAMES = {
  ...Object.fromEntries(SECTIONS.map((s) => [s.id, s.name])),
  dictation: tr("Голосовой ввод"),
  search: tr("Поиск"),
  settings: tr("Настройки"),
  help: tr("Справка"),
  trash: tr("Корзина"),
  myfiles: tr("Мои файлы"),
  admin: tr("Администрирование"),
};

/** Имя раздела по id; неизвестный id — сам id. */
export function sectionName(id) {
  return NAMES[id] || id;
}

/** [id, имя] разделов в порядке рельса; `only` — оставить только эти id. */
export function sectionPairs(only = null) {
  return SECTIONS.filter((s) => !only || only.includes(s.id)).map((s) => [s.id, s.name]);
}

/** [id, имя] разделов с историей в Студии (без `history: false`) в порядке рельса. */
export function historyPairs() {
  return SECTIONS.filter((s) => s.history !== false).map((s) => [s.id, s.name]);
}

export function parseRoute(hash) {
  const match = /^#\/([a-z]+)(?:\/([^?]+))?(?:\?(.*))?$/.exec(hash);
  const query = new URLSearchParams(match?.[3] || '');
  try {
    if (match) return { section: match[1], id: match[2] ? decodeURIComponent(match[2]) : null, query };
  } catch { /* Битый %-код в адресе ведёт на раздел по умолчанию. */ }
  return { section: '', id: null, query };
}

export function lockSection({ section, id, query }) {
  if (section === 'trash' || (section === 'myfiles' && query.has('trash'))) return 'trash';
  if (section === 'profile') return 'settings';
  if (section === 'settings') {
    if (id === 'cleaner') return 'security';
    if (SECTIONS.some((item) => item.id === id) || ['search', 'help', 'myfiles', 'admin'].includes(id)) return id;
  }
  return section || 'chat';
}
