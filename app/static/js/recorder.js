import { tr } from './i18n.js';
/* Запись встречи для «Расшифровки» (спека 2026-11-21-studio-source-capabilities-design, п. 38): длинная запись с
 * микрофона с паузой и защитой от потери.
 *
 * startMeeting({ onTick }) → { id, started, pause(), resume(), stop(): Promise<Blob>, cancel(), paused, seconds, safe }
 * или null (шторка или блокировка пришли, пока браузер спрашивал разрешение). Отказ — Error со словами.
 * - MediaRecorder: TYPES по порядку (`audio/webm;codecs=opus`, иначе `audio/mp4` — iPhone), BITS бит/с; кусок — каждые CHUNK_MS
 *   в IndexedDB DB (`chunks` по `[id, n]`, сводка — `recordings` по id: начало, секунды, тип). Звук не уходит
 *   никуда, пока его не загрузит «Расшифровка»; перезагрузка, закрытая вкладка, сбой — теряется не больше куска.
 *   На паузе и при уходе вкладки с экрана записанное дописывается сразу (requestData).
 * - Микрофон — владелец через mic.js `holdMic` с `pause`: диктовка в это время не стартует, шторка и блокировка
 *   (`cancelRecording()`) ставят паузу, смену раздела запись переживает. На паузе дорожка выключена (`enabled`).
 * - Wake Lock экрана, пока идёт запись (на паузе отпущен; вернулась на экран — снова). На iPhone (SCREEN_STOPS)
 *   запись всё равно встаёт, когда экран гаснет, — «Расшифровка» говорит это словами.
 * - Время — только записанное (без пауз); onTick(seconds, paused) и событие `studio-meeting` документа
 *   (`detail` — { id, seconds, paused }, конец записи — null: точка у рельса, app.js) — каждые TICK_MS.
 * - stop() — Blob всей записи: записанные куски — из IndexedDB (в памяти их не держим), остальные — из памяти;
 *   куска не хватает — отказ словами. Куски в IndexedDB остаются до discard: загрузку подтверждает «Расшифровка»;
 *   cancel() — запись стёрта.
 *
 * pendingRecordings({ inactiveOnly }) → [{ id, started, seconds }] — записи в IndexedDB; с inactiveOnly — без идущих.
 * restore(id) → Blob, discard(id). Запись держит Web Lock до сохранения последнего куска. */
import { me } from './api.js';
import { holdMic } from './mic.js';

export const CHUNK_MS = 10000;
export const TYPES = ['audio/webm;codecs=opus', 'audio/mp4'];
export const SCREEN_STOPS = /iP(hone|ad|od)/.test(navigator.userAgent)
  || (/Macintosh/.test(navigator.userAgent) && navigator.maxTouchPoints > 1);
const DB = 'studio-rec';
const TICK_MS = 250;
const BITS = 32000;
const BUSY = tr("Микрофон занят: идёт запись встречи");
const LOCK_PREFIX = 'studio-recording:';

const volatile = new Map();
document.addEventListener('studio-before-auto-refresh', event => {
  if (current || [...volatile.values()].some(item => item.owner === me?.recording_owner)) {
    event.detail?.add('transcribe', tr("Запись встречи"));
    event.preventDefault();
  }
});

let current = null;              // идущая запись встречи студии
let starting = false;            // браузер спрашивает разрешение
let opened = null;               // Promise<IDBDatabase>

function openDb() {
  if (!opened) {
    opened = new Promise((resolve, reject) => {
      const request = indexedDB.open(DB, 1);
      request.onupgradeneeded = () => {
        request.result.createObjectStore('chunks', { keyPath: ['id', 'n'] });
        request.result.createObjectStore('recordings', { keyPath: 'id' });
      };
      request.onsuccess = () => resolve(request.result);
      request.onerror = () => reject(request.error);
    }).catch((err) => {
      opened = null;
      throw err;
    });
  }
  return opened;
}

const result = (request) => new Promise((resolve, reject) => {
  request.onsuccess = () => resolve(request.result);
  request.onerror = () => reject(request.error);
});
const finished = (tx) => new Promise((resolve, reject) => {
  tx.oncomplete = () => resolve();
  tx.onerror = tx.onabort = () => reject(tx.error);
});
const piecesOf = (id) => IDBKeyRange.bound([id, 0], [id, Infinity]);

function holdRecording(id) {
  if (!navigator.locks) return Promise.resolve(() => {});
  return new Promise((resolve, reject) => {
    const held = navigator.locks.request(LOCK_PREFIX + id, () => new Promise((release) => {
      resolve(() => { release(); return held; });
    }));
    held.catch(reject);
  });
}

async function useRecording(id, use) {
  if (current?.id === id) throw new Error(BUSY);
  if (!navigator.locks) return use();
  return navigator.locks.request(LOCK_PREFIX + id, { ifAvailable: true }, (lock) => {
    if (!lock) throw new Error(BUSY);
    return use();
  });
}

/** Идущая запись встречи или null. */
export function meeting() {
  return current;
}

/** Незаконченные записи учётки на диске и в памяти, старые первыми. */
export async function pendingRecordings({ inactiveOnly = false } = {}) {
  if (me?.recording_owner == null) return [];
  const items = new Map();
  try {
    const db = await openDb();
    const all = await result(db.transaction('recordings').objectStore('recordings').getAll());
    const locks = inactiveOnly && navigator.locks
      ? new Set((await navigator.locks.query()).held.map(lock => lock.name)) : new Set();
    for (const meta of all) {
      if (meta.owner !== me.recording_owner || locks.has(LOCK_PREFIX + meta.id)) continue;
      const keys = await result(db.transaction('chunks').objectStore('chunks').getAllKeys(piecesOf(meta.id)));
      const partial = keys.length !== meta.count || keys.some((key, i) => key[1] !== i);
      items.set(meta.id, { id: meta.id, started: meta.started, seconds: meta.seconds, partial });
    }
  } catch { /* Memory-only recordings remain available. */ }
  for (const { id, owner, started, seconds } of volatile.values()) {
    if (owner === me.recording_owner) items.set(id, { id, started, seconds, partial: false });
  }
  return [...items.values()].sort((a, b) => a.started - b.started);
}

export function restore(id, allowPartial = false) {
  return useRecording(id, async () => {
    const cached = volatile.get(id);
    if (cached && cached.owner === me?.recording_owner) return cached.blob;
    const tx = (await openDb()).transaction(['chunks', 'recordings']);
    const meta = await result(tx.objectStore('recordings').get(id));
    if (!me?.recording_owner || meta?.owner !== me.recording_owner) throw new Error(tr("Запись не найдена на этом устройстве"));
    const chunks = await result(tx.objectStore('chunks').getAll(piecesOf(id)));
    if (!chunks.length) throw new Error(tr("Запись не найдена на этом устройстве"));
    if (!allowPartial && (chunks.length !== meta.count || chunks.some((chunk, i) => chunk.n !== i))) {
      throw new Error(tr("В записи отсутствуют фрагменты"));
    }
    return new Blob(chunks.map(chunk => chunk.data), { type: meta.type });
  });
}

export function discard(id) {
  return useRecording(id, () => discardSaved(id, me?.recording_owner));
}

async function discardSaved(id, owner) {
  if (owner == null) return;
  const cached = volatile.get(id);
  if (cached?.owner === owner) volatile.delete(id);
  let db;
  try { db = await openDb(); } catch (err) { if (cached?.owner === owner) return; throw err; }
  const tx = db.transaction(['chunks', 'recordings'], 'readwrite');
  const records = tx.objectStore('recordings');
  const meta = await result(records.get(id));
  if (meta?.owner !== owner) return;
  tx.objectStore('chunks').delete(piecesOf(id));
  records.delete(id);
  await finished(tx);
}

export async function startMeeting({ onTick } = {}) {
  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia || typeof MediaRecorder === 'undefined') {
    throw new Error(tr("Браузер не умеет записывать звук"));
  }
  const owner = me?.recording_owner;
  if (owner == null) throw new Error(tr("Нужен вход"));
  if (current || starting) throw new Error(BUSY);
  let handle = null;
  let interrupted = false;       // шторка или блокировка — пока спрашивали разрешение
  const release = holdMic({ words: BUSY,
    cancel: () => { if (handle) handle.cancel(); else interrupted = true; },
    pause: () => { if (handle) handle.pause(); else interrupted = true; } });
  starting = true;
  let stream;
  try {
    stream = await navigator.mediaDevices.getUserMedia({ audio: true });
  } catch (err) {
    release();
    throw new Error(err && err.name === 'NotAllowedError'
      ? tr("Нет разрешения на микрофон — разрешите его в настройках браузера") : tr("Микрофон недоступен"));
  } finally {
    starting = false;
  }
  if (interrupted) {
    for (const track of stream.getTracks()) track.stop();
    release();
    return null;
  }
  const type = TYPES.find((t) => MediaRecorder.isTypeSupported && MediaRecorder.isTypeSupported(t));
  // Речь: 32 кбит/с — примерно 58 МБ за 4 ч. Меньше данных хранится локально и передаётся на сервер.
  const id = crypto.randomUUID ? crypto.randomUUID() : `${Date.now()}-${Math.random().toString(36).slice(2)}`;
  let recorder, releaseRecording;
  try {
    recorder = new MediaRecorder(stream, { ...(type ? { mimeType: type } : {}), audioBitsPerSecond: BITS });
    releaseRecording = await holdRecording(id);
  } catch (err) {
    for (const track of stream.getTracks()) track.stop();
    release();
    throw err;
  }
  if (interrupted) {
    for (const track of stream.getTracks()) track.stop();
    releaseRecording();
    release();
    return null;
  }
  const kind = (recorder.mimeType || type || 'audio/webm').split(';')[0];
  const started = Date.now();
  const kept = new Map();        // номер → кусок, ещё не записанный в IndexedDB: записанные в памяти не держатся
  let n = 0;
  let total = 0;                 // записанные мс до последней паузы
  let since = 0;                 // начало идущего отрезка (performance.now)
  let running = false;
  let safe = true;               // куски ложатся в IndexedDB
  let lock = null;               // Wake Lock экрана
  let dropping = false;          // cancel(): куски стираются до конца записи — «Восстановить» её не увидит
  let joining = false;           // stop(): блокировка держится, пока не собран Blob
  let writing = openDb().then(() => {}, () => { safe = false; });

  const elapsed = () => (total + (running ? performance.now() - since : 0)) / 1000;

  function save(data) {
    const at = elapsed();
    const number = n++;
    kept.set(number, data);
    writing = writing.then(async () => {
      const buffer = await data.arrayBuffer();
      const tx = (await openDb()).transaction(['chunks', 'recordings'], 'readwrite');
      tx.objectStore('chunks').put({ id, n: number, data: buffer });
      tx.objectStore('recordings').put({ id, owner, started, seconds: at, type: kind, count: number + 1 });
      await finished(tx);
      kept.delete(number);
    }).catch(() => { safe = false; });
  }

  /** Вся запись одним Blob: записанные куски — из IndexedDB, не записанные — из памяти. Не хватает куска (IndexedDB
   * не читается) — отказ: неполная запись ушла бы на сервер, а её куски стёрлись бы после приёма. */
  async function whole() {
    const all = new Map();
    if (kept.size < n) {
      const store = (await openDb()).transaction('chunks').objectStore('chunks');
      for (const chunk of await result(store.getAll(piecesOf(id)))) all.set(chunk.n, chunk.data);
    }
    for (const [number, data] of kept) all.set(number, data);
    if (all.size !== n) throw new Error(tr("Запись не прочиталась на устройстве — восстановите её позже"));
    return new Blob([...all.keys()].sort((a, b) => a - b).map((number) => all.get(number)), { type: kind });
  }

  async function wake() {
    if (!running || (lock && !lock.released) || document.visibilityState !== 'visible' || !navigator.wakeLock) return;
    try {
      const got = await navigator.wakeLock.request('screen');
      if (running && !(lock && !lock.released)) lock = got;
      else got.release().catch(() => {});
    } catch {
      // экономия заряда, нет разрешения — запись идёт и без него
    }
  }

  function sleep() {
    if (lock) lock.release().catch(() => {});
    lock = null;
  }

  function announce() {
    const seconds = elapsed();
    if (onTick) onTick(seconds, !running);
    document.dispatchEvent(new CustomEvent('studio-meeting', { detail: { id, seconds, paused: !running } }));
  }

  function onVisibility() {
    if (document.visibilityState === 'visible') wake();
    else if (recorder.state === 'recording') recorder.requestData();   // экран гаснет — записанное в IndexedDB
  }

  recorder.addEventListener('dataavailable', (event) => {
    if (!event.data || !event.data.size) return;
    save(event.data);
  });
  const timer = setInterval(announce, TICK_MS);
  // конец записи — stop(), cancel() или сам рекордер (дорожка кончилась): микрофон отпущен, куски дописаны
  const stopped = new Promise((resolve) => {
    recorder.addEventListener('stop', async () => {
      clearInterval(timer);
      if (running) total += performance.now() - since;
      running = false;
      sleep();
      document.removeEventListener('visibilitychange', onVisibility);
      for (const track of stream.getTracks()) track.stop();
      release();
      await writing;
      if (dropping) await discardSaved(id, owner).catch(() => {});
      else if (!safe) {
        try {
          const blob = await whole();
          volatile.set(id, { id, owner, started, seconds: elapsed(), blob });
        } catch { /* The surviving chunks are still on disk. */ }
        try {
          const tx = (await openDb()).transaction('recordings', 'readwrite');
          tx.objectStore('recordings').put({ id, owner, started, seconds: elapsed(), type: kind, count: n });
          await finished(tx);
        } catch { /* Device storage may be unavailable. */ }
      }
      if (!joining) await releaseRecording();
      if (current === handle) current = null;
      document.dispatchEvent(new CustomEvent('studio-meeting', { detail: null }));
      resolve();
    }, { once: true });
  });

  function pause() {
    if (!running || recorder.state !== 'recording') return;
    total += performance.now() - since;
    running = false;
    recorder.requestData();
    recorder.pause();
    for (const track of stream.getTracks()) track.enabled = false;
    sleep();
    announce();
  }

  function resume() {
    if (running || recorder.state !== 'paused') return;
    for (const track of stream.getTracks()) track.enabled = true;
    recorder.resume();
    since = performance.now();
    running = true;
    wake();
    announce();
  }

  handle = {
    id, started, pause, resume,
    async stop() {
      joining = true;
      try {
        if (recorder.state !== 'inactive') recorder.stop();
        await stopped;
        return volatile.get(id)?.blob ?? await whole();
      } finally {
        await releaseRecording();
      }
    },
    async cancel() {
      dropping = true;
      if (recorder.state !== 'inactive') recorder.stop();
      await stopped;
    },
    get paused() { return !running; },
    get seconds() { return elapsed(); },
    get safe() { return safe; },
  };
  current = handle;
  document.addEventListener('visibilitychange', onVisibility);
  try {
    recorder.start(CHUNK_MS);
  } catch (err) {
    clearInterval(timer);
    document.removeEventListener('visibilitychange', onVisibility);
    for (const track of stream.getTracks()) track.stop();
    current = null;
    releaseRecording();
    release();
    throw err;
  }
  since = performance.now();
  running = true;
  wake();
  announce();
  return handle;
}
