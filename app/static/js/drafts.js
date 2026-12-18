/* Черновики основных полей «Чата», «Фото», «Видео», «Озвучки» и «Перевода»: раздел → текст, только память вкладки
 * (как черновики «Агентов» в code-chat.js). Смена раздела пересоздаёт поле — набранное возвращается. Не сервер и не
 * хранилище браузера: выход и аварийный выход уводят со страницы (память гаснет), блокировка экрана (событие
 * `studio-locked`, lock.js) стирает сохранённые черновики. Файлы живут только в памяти страницы. Перезагрузка стёрла бы
 * их: автоматическую (refresh.js) черновик или неотправленный текст поля запрещают. */
import { tr } from './i18n.js';
import { isSectionLocked, onSectionClear } from './section-clear.js';

const texts = new Map();
const live = new Set();          // поля на экране: { field, sent(), own() } — текст в них ещё не черновик
function forgetTexts(event) {
  const sections = event.detail?.sections || ['*'];
  if (sections.includes('*')) texts.clear();
  else for (const section of sections) texts.delete(section);
}
document.addEventListener('studio-locked', forgetTexts);
document.addEventListener('studio-sections-locked', forgetTexts);
document.addEventListener('studio-before-auto-refresh', (event) => {
  const sections = new Set(texts.keys());
  for (const { key, field, sent, own } of live) {
    if (field.isConnected && field.value.trim() && field.value !== sent() && own()) sections.add(key);
  }
  if (sections.size) {
    for (const section of sections) event.detail?.add(section, tr("Неотправленный текст"));
    event.preventDefault();
  }
});

/** Черновики файлов и правок не попадают в sessionStorage. */
export function memoryDrafts(section, reason, clear) {
  const saved = new Map();
  const reset = () => { clear?.(); saved.clear(); };
  onSectionClear(section, reset);
  document.addEventListener('submit', event => { if (event.target.matches('form[action="/logout"]')) reset(); });
  document.addEventListener('studio-before-auto-refresh', event => {
    if (!saved.size) return;
    event.detail?.add(section, reason);
    event.preventDefault();
  });
  return saved;
}

export function guardFiles(section, pending) {
  function check(event) {
    if (!pending()) return;
    event.detail?.add(section, tr("Неотправленные вложения"));
    event.preventDefault();
  }
  document.addEventListener('studio-before-auto-refresh', check);
  return () => document.removeEventListener('studio-before-auto-refresh', check);
}

/** Черновик поля раздела `key`: пустое поле при сборке получает его. `sent(value)` — текст ушёл (успешная
 * отправка) и черновиком не станет; `save(keep)` — при уходе из раздела: непустое, не отправленное и `keep` —
 * в черновик, иначе черновика нет. `own()` — текст поля набран человеком (у «Перевода» — не исходник открытой записи).
 * `stash()` — поле сейчас займёт другое (запись истории «Перевода»): непустой неотправленный текст — в черновик, поле
 * остаётся на экране; `take()` — черновик (или '') и его больше нет. */
export function sectionDraft(key, field, own = () => true) {
  const saved = texts.get(key);
  if (saved && !field.value) field.value = saved;
  let sent = null;
  const shown = { key, field, sent: () => sent, own };
  live.add(shown);
  return {
    sent(value = field.value) {
      sent = value;
      if (texts.get(key) === value) texts.delete(key);
    },
    save(keep = true) {
      live.delete(shown);
      const value = field.value;
      if (!isSectionLocked(key) && keep && value.trim() && value !== sent) texts.set(key, value);
      else texts.delete(key);
    },
    stash() {
      const value = field.value;
      if (!isSectionLocked(key) && value.trim() && value !== sent) texts.set(key, value);
    },
    take() {
      const value = texts.get(key) || '';
      texts.delete(key);
      return value;
    },
  };
}
