/* Уведомления браузера и подписка push. */
import { language, tr } from './i18n.js';
import { api } from './api.js';
import { pushFlag } from './push-sync.js';
import { notifyEnabled, notifySupported, setNotify } from './jobs.js';
import { el, words } from './ui.js';
import { say, status } from './settings-fields.js';

/* Push раздела «Claude Code» (спека 2026-10-28-studio-claude-code-design, 6.8): подписка этого устройства —
 * строка сервера у сессии (GET/POST/DELETE /api/me/push), флаг устройства localStorage `studio-push:<id учётки>`
 * (push-sync.js `pushFlag`) — только '1'; ключи и адрес подписки знают браузер и сервер, в localStorage их нет.
 * Разрешение спрашивается первым в обработчике нажатия (Safari без нажатия его не покажет), подписка — после него. */
const DENIED = tr("Браузер запретил уведомления — разрешите их в настройках сайта");

const NO_WORKER = tr("Фоновая служба студии в этом браузере не запустилась (частный режим?) — push здесь недоступен");

const PUSH_READY_SEC = 10;       // служебный работник не зарегистрирован — ready не разрешится никогда

/** Регистрация служебного работника — не дольше PUSH_READY_SEC, иначе отказ словами NO_WORKER. */
function ready() {
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error(NO_WORKER)), PUSH_READY_SEC * 1000);
    navigator.serviceWorker.ready.then((registration) => {
      clearTimeout(timer);
      resolve(registration);
    }, reject);
  });
}

function pushSupported() {
  return 'serviceWorker' in navigator && 'PushManager' in window && 'Notification' in window;
}

function permission() {
  if (Notification.permission === 'granted') return Promise.resolve('granted');
  return new Promise((resolve) => {              // старый Safari отвечает в обратный вызов, а не обещанием
    const pending = Notification.requestPermission(resolve);
    if (pending) pending.then(resolve, () => resolve('denied'));
  });
}

/** Публичный ключ VAPID (base64url) — байтами для applicationServerKey. */
function keyBytes(text) {
  const b64 = text.replace(/-/g, '+').replace(/_/g, '/') + '='.repeat((4 - (text.length % 4)) % 4);
  return Uint8Array.from(atob(b64), (c) => c.charCodeAt(0));
}

async function subscribePush() {
  const registration = await ready();
  const { key } = await api('GET', '/api/me/push');
  const options = { userVisibleOnly: true, applicationServerKey: keyBytes(key) };
  if ('caches' in window) {
    await caches.open('studio-push').then(cache => cache.put('/vapid', new Response(options.applicationServerKey)))
      .catch(() => {});
  }
  let sub;
  try {
    sub = await registration.pushManager.subscribe(options);
  } catch (err) {
    // подписка прежним ключом VAPID (сменился STUDIO_DATA_KEY): снять её и подписаться заново
    const old = err && err.name === 'InvalidStateError' ? await registration.pushManager.getSubscription() : null;
    if (!old) throw err;
    await old.unsubscribe();
    sub = await registration.pushManager.subscribe(options);
  }
  await api('POST', '/api/me/push', { ...sub.toJSON(), lang: language() });
}

async function unsubscribePush() {
  await api('DELETE', '/api/me/push');
  // сервер уже не шлёт: подписку браузера — как выйдет, флажок «вкл» её сбой не вернёт
  const registration = await ready().catch(() => null);
  const sub = registration ? await registration.pushManager.getSubscription().catch(() => null) : null;
  if (sub) await sub.unsubscribe().catch(() => false);
}

function pushBox() {
  const note = status('push-status');
  const box = el('input', { type: 'checkbox', id: 'push-enabled', disabled: true });
  box.addEventListener('change', async () => {
    say(note, '');
    const on = box.checked;
    box.disabled = true;
    try {
      if (on) {
        if (await permission() !== 'granted') {
          box.checked = false;
          say(note, DENIED, 'error');
          return;
        }
        await subscribePush();
        pushFlag(true);
        say(note, tr("Push включён на этом устройстве"), 'ok');
      } else {
        await unsubscribePush();
        pushFlag(false);
        say(note, tr("Push выключен на этом устройстве"));
      }
      document.getElementById('push-restore')?.remove();   // плашка push-sync.js: выбор уже сделан здесь
    } catch (err) {
      box.checked = !on;
      say(note, err && err.name === 'NotAllowedError' ? DENIED : words(err), 'error');
    } finally {
      box.disabled = false;
    }
  });
  if (pushSupported()) {
    api('GET', '/api/me/push').then(async (answer) => {
      if (!answer || typeof answer.subscribed !== 'boolean') {
        throw new Error(tr("Сервер вернул некорректные данные подписки push — обновите страницу"));
      }
      let on = pushFlag() && answer.subscribed;
      if (on) {
        // браузер мог снять подписку сам, а переподписка служебного работника (pushsubscriptionchange, sw.js) — не
        // дойти до сервера: тогда она снята и там — флажок по подписке браузера, флаг устройства прочь
        const sub = await ready().then((r) => r.pushManager.getSubscription(), () => null);
        if (!sub) {
          on = false;
          pushFlag(false);
        }
      }
      box.checked = on;
      box.disabled = false;
    }).catch((err) => say(note, words(err), 'error'));
  }
  return [el('label', { class: 'check push-check' }, box, tr("Push на этом устройстве")),
    el('p', { class: 'muted small', id: 'push-hint' }, tr("Приходят и при закрытой студии и погасшем экране: запрос разрешения, вопрос и конец хода Claude Code, Codex, OpenCode или DeepSeek Harness, готовность и ошибки фоновых заданий. Идут через службу браузера (Apple, Google или Mozilla) — содержимое зашифровано, но факт и время им видны. На iPhone — только у студии, добавленной на экран «Домой».")), note];
}

/* Локальные уведомления (jobs.js) — запасной вариант без подписки; Web Push — для всех фоновых заданий и «Агентов». */
export function notifyBlock() {
  const note = status('notify-status');
  const supported = notifySupported();
  const box = el('input', { type: 'checkbox', id: 'notify-enabled', checked: notifyEnabled(), disabled: !supported });
  box.addEventListener('change', async () => {
    say(note, '');
    if (!box.checked) {
      await setNotify(false);
      say(note, tr("Уведомления выключены на этом устройстве"));
      return;
    }
    const on = await setNotify(true);
    box.checked = on;
    if (on) say(note, tr("Уведомления включены на этом устройстве"), 'ok');
    else say(note, tr("Браузер запретил уведомления — разрешите их в настройках сайта"), 'error');
  });
  if (!supported) {
    say(note, tr("Этот браузер не показывает уведомления сайта: на iPhone — только у студии, добавленной на экран «Домой»"));
  }
  return el('section', { class: 'block notify-block' }, el('h2', {}, tr("Уведомления")),
    el('label', { class: 'check' }, box, tr("Сообщать о готовности, когда студия открыта в фоне")), note,
    el('p', { class: 'muted small' }, tr("Только на этом устройстве и пока студия открыта — свёрнутая вкладка или окно. При включённом push готовность сообщает сервер, без повторного локального уведомления. Промптов, текстов и имён файлов в уведомлении нет.")),
    ...pushBox());
}
