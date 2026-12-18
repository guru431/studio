import { tr } from './i18n.js';
/* Принятое системным листом «Поделиться» установленной студии (share_target манифеста). POST /receive до сервера не
 * идёт: sw.js кладёт файлы, текст и ссылку в кэш устройства RECEIVED и открывает Studio с id передачи. Оболочка после первого раздела
 * (app.js enter — и после входа: кэш переживает /login) спрашивает, куда отправить, по типу принятого: запись —
 * «Расшифровка», фото — «Сканы», «Фото» или «Чат», PDF — «Сканы», «Перевод» или «Чат», другой документ — «Перевод» или
 * «Чат», текст и ссылка — «Чат» или «Перевод». Выбор кладёт принятое в поле раздела, как выбор файла или набор текста:
 * дальше — обычный путь раздела. Принятое недоверенное: POST /receive работнику может прислать и чужой сайт (форма с
 * `form.submit()`), а надёжного признака отправителя у работника нет (`Sec-Fetch-Site` ему не виден, referrer пуст и у
 * системного листа). Поэтому окно говорит, откуда это, а «Расшифровка» и «Сканы», где выбор файла сразу начинает
 * загрузку, спрашивают ещё раз своей кнопкой (UPLOAD). Принятое уходит из кэша после приёма разделом или явной отмены и не живёт дольше RECEIVED_MS. Показанное хоть раз помечается `offered`: выход, аварийный выход, конец
 * сессии и страница входа (login.js) его стирают — следующей учётке устройства оно не достаётся; принятое без сессии
 * (ещё не показанное) ждёт входа. На сервер — только запросом выбранного раздела. */
import { button, el, openDialog } from './ui.js';
import { sectionName } from './sections-meta.js';

const RECEIVED = 'studio-received';             // то же имя — в sw.js
const RECEIVED_MS = 3600 * 1000;
const receivedCaches = async () => (await caches.keys()).filter((name) =>
  name === RECEIVED || name.startsWith(`${RECEIVED}-`));
/** Поле файлов раздела (у «Перевода» — одно поле на один документ). */
const FILES = { transcribe: '#transcribe-file', ocr: '#ocr-file', photo: '#photo-file', chat: '#attach',
  translate: '#tl-file-input' };
/** Поле текста раздела. */
const TEXT = { chat: '#chat-input', translate: '#tl-input' };
/** Разделы, где поле файла берёт один файл. */
const SINGLE = new Set(['photo', 'translate']);
/** Разделы, где выбор файла сразу загружает его: кнопка подтверждения — как кнопка загрузки раздела. */
const UPLOAD = { transcribe: () => tr("Загрузить запись"), ocr: () => tr("Загрузить скан") };
const UNTRUSTED = () => tr("Получено из другого приложения или сайта. Отправляйте, только если делились этим сами.");
const EXPIRED = () => tr("Срок передачи истёк. Поделитесь файлами или текстом ещё раз.");
const FAILED = () => tr("Не удалось принять передачу. Поделитесь файлами или текстом ещё раз.");
const isFresh = (at) => Date.now() - at < RECEIVED_MS;

function showReceiveError(message) {
  openDialog(document.body, { id: 'received-error', lockSection: '*', title: tr("Системная передача"),
    body: [el('p', { role: 'alert' }, message)] });
}

/** Разделы для одного файла по типу. */
function targetsOf(file) {
  const type = file.type || '';
  if (/^(audio|video)\//.test(type)) return ['transcribe'];
  if (/^image\//.test(type)) return ['ocr', 'photo', 'chat'];
  if (type === 'application/pdf' || /\.pdf$/i.test(file.name)) return ['ocr', 'translate', 'chat'];
  return ['translate', 'chat'];
}

/** Разделы для всего принятого: общие для всех файлов; без файлов — по тексту. */
export function targets(files, text) {
  if (!files.length) return text ? ['chat', 'translate'] : [];
  return files.map(targetsOf).reduce((all, one) => all.filter((id) => one.includes(id)))
    .filter(id => files.length === 1 || !SINGLE.has(id) && !(id === 'ocr' && files.some(isPdf)));
}

function isPdf(file) {
  return file.type === 'application/pdf' || /\.pdf$/i.test(file.name);
}

/** Текст листа: заголовок, текст и ссылка без повторов (ссылку браузер часто кладёт и в текст). */
export function sharedText({ title = '', text = '', url = '' }) {
  const parts = [title.trim(), text.trim()];
  if (url.trim() && !text.includes(url.trim())) parts.push(url.trim());
  return [...new Set(parts.filter(Boolean))].join('\n');
}

/** Принятое из кэша: { files: [File], text } или null (нет, устарело, кэш закрыт). Устаревшее — стирается. */
async function take(transfer) {
  if (!('caches' in window)) return null;
  try {
    for (const name of (await receivedCaches()).reverse()) {
      const hit = await caches.match('/received/meta', { cacheName: name });
      if (!hit) continue;
      const meta = await hit.json();
      if (!isFresh(meta.at)) {
        await caches.delete(name);
        if (name === `${RECEIVED}-${transfer}`) return { expired: true };
        continue;
      }
      if (transfer && name !== `${RECEIVED}-${transfer}`) continue;
      const cache = await caches.open(name);
      const files = [], positions = new Map();
      const accepted = new Set(meta.accepted || []);
      for (const [i, info] of (meta.files || []).entries()) {
        if (accepted.has(i)) continue;
        const body = await cache.match(`/received/${i}`);
        if (!body) return null;
        const file = new File([await body.blob()], info.name || 'file', { type: info.type || '' });
        files.push(file);
        positions.set(file, i);
      }
      const text = sharedText(meta);
      if (files.length || text) {
        if (!meta.offered) await cache.put('/received/meta', new Response(JSON.stringify({ ...meta, offered: true })));
        const markAccepted = async file => {
          accepted.add(positions.get(file));
          await cache.put('/received/meta', new Response(JSON.stringify({ ...meta, offered: true, accepted: [...accepted] })));
        };
        return { files, text, name, at: meta.at, total: (meta.total ?? meta.files?.length ?? 0) - accepted.size, markAccepted };
      }
      await caches.delete(name);
    }
    return null;
  } catch {
    return null;
  }
}

const sectionOf = () => (/^#\/([a-z]+)/.exec(location.hash) || [])[1];

/** Поле раздела, когда раздел открыт и показан (app.js снимает inert с #view); ушли в другой раздел — null. */
function fieldOf(section, selector) {
  const view = document.getElementById('view');
  return new Promise((resolve) => {
    const check = () => {
      if (sectionOf() !== section) return done(null);
      const field = !view.inert && view.querySelector(selector);
      if (field && !field.closest('.project-conversation[hidden]')) done(field);
    };
    const observer = new MutationObserver(check);
    function done(value) {
      observer.disconnect();
      window.removeEventListener('hashchange', check);
      resolve(value);
    }
    observer.observe(view, { childList: true, subtree: true, attributes: true, attributeFilter: ['inert', 'hidden'] });
    window.addEventListener('hashchange', check);
    check();
  });
}

/** Явная кнопка загрузки принятого в разделе, где выбор файла сразу начинает загрузку: true — нажата. */
function confirmUpload(section, files) {
  return new Promise((resolve) => {
    let yes = false;
    const go = button(UPLOAD[section](), { class: 'btn btn-accent', id: 'received-upload' });
    const dialog = openDialog(document.body, { id: 'received-confirm', lockSection: section, title: sectionName(section), actions: [go],
      cancelText: tr("Не отправлять"), body: [el('p', { class: 'received-what' }, files.map((f) => f.name).join(', ')),
        el('p', { class: 'muted small' }, UNTRUSTED())] });
    go.addEventListener('click', () => {
      yes = true;
      dialog.close();
    });
    dialog.addEventListener('close', () => resolve(yes));
  });
}

/** Стереть принятое; onlyOffered — только уже показанное какой-то сессии (принятое без сессии ждёт входа). */
async function forgetReceived(onlyOffered) {
  if (!('caches' in window)) return;
  try {
    await Promise.all((await receivedCaches()).map(async (name) => {
      const hit = onlyOffered && await caches.match('/received/meta', { cacheName: name });
      if (!onlyOffered || (hit && (await hit.json()).offered)) await caches.delete(name);
    }));
  } catch {
    // кэш закрыт — стирать нечего
  }
}

// явный выход — всё, до POST /logout; аварийный выход и конец сессии (api.js toLogin) — только показанное: конец
// сессии в другой вкладке не должен съесть то, что лист только что принёс без сессии (login.js — то же правило)
document.addEventListener('submit', async (event) => {
  const form = event.target;
  if (!form.matches('form[action="/logout"]')) return;
  event.preventDefault();
  if (form.dataset.signingOut) return;
  form.dataset.signingOut = '1';
  await forgetReceived(false);
  HTMLFormElement.prototype.submit.call(form);
});
document.addEventListener('studio-signed-out', () => forgetReceived(true));

/** В поле раздела: файлы — как выбор файла (change), текст — как набор (input), к уже набранному. */
function retryTransfer(section, message, retry, discard) {
  const again = button(tr("Повторить"), { class: 'btn btn-accent' });
  const busy = openDialog(document.body, { id: 'received-busy', lockSection: section, title: sectionName(section), actions: [again], cancelText: tr("Не отправлять"),
    body: [el('p', {}, message)] });
  let retrying = false;
  again.onclick = () => { retrying = true; busy.close(); retry(); };
  busy.addEventListener('close', () => { if (!retrying) discard(); });
  return false;
}

async function deliver(section, { files, text, at, markAccepted }, retry, discard) {
  if (!isFresh(at)) return showReceiveError(EXPIRED());
  const draft = section === 'chat' ? new URLSearchParams(location.hash.split('?')[1]).has('new') : true;
  if (sectionOf() !== section || location.hash.includes('/', 2) || !draft) {
    const moved = new Promise((resolve) => window.addEventListener('hashchange', resolve, { once: true }));
    location.hash = section === 'chat' ? '#/chat?new=1' : `#/${section}`;
    await moved;
  }
  if (files.length) {
    const input = await fieldOf(section, FILES[section]);
    if (!input) return false;
    if (UPLOAD[section] && !await confirmUpload(section, files)) return true;
    if (!input.isConnected || input.disabled) {
      return retryTransfer(section, tr("Раздел занят. Файл сохранён для повторной передачи."), retry, discard);
    }
    if (!isFresh(at)) return showReceiveError(EXPIRED());
    if (UPLOAD[section]) {
      try {
        if (await input.acceptSharedFiles(files, markAccepted)) return true;
      } catch { /* The transfer stays in the device cache for the next attempt. */ }
      return retryTransfer(section, tr("Раздел не принял передачу. Можно повторить."), retry, discard);
    }
    const list = new DataTransfer();
    for (const file of files) list.items.add(file);
    input.files = list.files;
    input.dispatchEvent(new Event('change', { bubbles: true }));
  }
  if (text && TEXT[section] && (!files.length || section === 'chat')) {
    const area = await fieldOf(section, TEXT[section]);
    if (!area) return;
    if (!files.length && !isFresh(at)) return showReceiveError(EXPIRED());
    area.value = area.value ? `${area.value}\n${text}` : text;
    area.dispatchEvent(new Event('input', { bubbles: true }));
    area.focus();
  }
  return true;
}

/** Оболочка зовёт после первого раздела: есть принятое — окно выбора раздела. */
export async function offerReceived(again = null) {
  const [route, search] = location.hash.split('?');
  const params = new URLSearchParams(search);
  const transfer = params.get('received');
  if (transfer !== null) {
    params.delete('received');
    const remaining = params.toString();
    history.replaceState(history.state, '', route + (remaining ? '?' + remaining : ''));
  }
  const got = await take(again ?? transfer);
  if (got?.expired) return showReceiveError(EXPIRED());
  if (!got) {
    if (transfer !== null) showReceiveError(FAILED());
    return;
  }
  const checks = got.files.length > 1 ? got.files.map(() => el('input', { type: 'checkbox', checked: true })) : [];
  const what = checks.length ? el('fieldset', { class: 'received-what' },
    el('legend', {}, tr("Выберите файлы")),
    ...checks.map((check, i) => el('label', { class: 'row' }, check, el('span', {}, got.files[i].name))))
    : el('p', { class: 'received-what' }, got.files[0]?.name || got.text);
  const body = [what, el('p', { class: 'muted small' }, UNTRUSTED())];
  const caption = el('input', { type: 'checkbox', checked: true });
  if (got.files.length && got.text) body.push(el('p', { class: 'received-caption' }, got.text),
    el('label', { class: 'check' }, caption, tr("Добавить подпись в чат")));
  if (got.total > got.files.length) body.push(el('p', { class: 'muted small' },
    tr("Принято {0} из {1} файлов. Остальные можно отправить отдельно.", got.files.length, got.total)));
  const hint = el('p', { class: 'muted', role: 'status' });
  body.push(hint);
  const choices = el('div', { class: 'row' });
  let chosen = null;
  const dialog = openDialog(document.body, { id: 'received', lockSection: '*', title: tr("Куда отправить?"), body, actions: [choices],
    cancelText: tr("Не отправлять") });
  function update() {
    const files = checks.length ? got.files.filter((_, i) => checks[i].checked) : got.files;
    const ids = checks.length && !files.length ? [] : targets(files, got.text);
    const mixed = files.length > 1 && files.some(isPdf);
    hint.hidden = !!ids.length && !mixed;
    hint.textContent = mixed ? tr("Для сканов оставьте один PDF или только фотографии.")
      : files.length ? tr("Эти файлы вместе не принимает ни один раздел. Измените выбор.")
      : tr("Отметьте хотя бы один файл.");
    choices.replaceChildren(...ids.map((id) => button(sectionName(id), { class: 'btn btn-accent', 'data-section': id }, () => {
      chosen = { id, files };
      dialog.close();
    })));
  }
  for (const check of checks) check.addEventListener('change', update);
  update();
  dialog.addEventListener('close', async () => {
    const retry = () => offerReceived(got.name.slice(RECEIVED.length + 1));
    if (!chosen || await deliver(chosen.id, { ...got, files: chosen.files,
      text: chosen.files.length && !caption.checked ? '' : got.text }, retry, () => caches.delete(got.name))) {
      await caches.delete(got.name).catch(() => {});
    }
  });
}
