import { tr } from './i18n.js';
import { api } from './api.js';
import { readSSE } from './sse.js';
import { words } from './ui.js';
import { CORS } from './settings.js';
import { REJECTED, usageBody, usageOf, usageRefused } from './chat-usage.js';
import { noteParts } from './chat-parts.js';

const BEAT_MS = 15000;           // признак жизни ответа из браузера; сервер ждёт его 90 с (ALIVE_SEC)

const CUT_LENGTH = '\n\n[ответ обрезан пределом длины модели]';   // как chat.CUT_LENGTH сервера
const CUT_SIZE = '\n\n[ответ обрезан: слишком длинный для студии]';   // как chat.CUT_SIZE сервера
const ANSWER_MAX = 2000000;      // как chat.ANSWER_MAX: длиннее PUT ответа не примет
const ERROR_MAX = 400;           // как chat.ERROR_MAX: слова ошибки ответа в PUT

/* Сколько итог сетевого обрыва ждёт `pagehide`: Chromium рвёт поток уходящей страницы при смене документа, за
 * миллисекунду до `pagehide`, как бы долго ни шла сама перезагрузка. */
const LEAVE_MS = 250;


export function chatTransport({ append, notify, thinkEnd, finish, clip, wellFormed, numbersOf, saveAnswer }) {
  function adoptIds(job, data) {
    if (job.user) job.user.id = data.user_message_id;
    job.message.id = data.assistant_message_id;
  }

  async function readServer(job, response) {
    job.message.via = 'server';
    let cut = true;
    try {
      for await (const { event, data } of readSSE(response)) {
        if (event === 'turn') adoptIds(job, data);
        else if (event === 'delta' && data && typeof data.text === 'string') append(job, data.text);
        else if (event === 'replace' && data && typeof data.text === 'string') {
          job.message.content = data.text;
          job.first = true;
          notify(job, false, true);
        } else if (event === 'cleaner' && data && typeof data.raw === 'string') job.message.cleaner_raw = data.raw;
        else if (event === 'pending' && data && typeof data.id === 'string') {   // пауза: карточка — после `done`
          job.message.pending = data;
          notify(job, false);
        }
        else if (event === 'todo' && data && Array.isArray(data.items)) {   // план ответа (todo_write) — блок над ним
          job.message.todo = data.items;
          notify(job, false);
        }
        else if (event === 'ocr' && data && Number.isFinite(data.page) && Number.isFinite(data.pages)) {
          job.scan = data;                           // ответ ждёт распознавания скана — плашка до первого текста
          notify(job, false);
        } else if (event === 'wait' && data) {       // {seconds} — ждём карту (503 шлюза), {} — шлюз принял запрос
          job.scan = null;
          job.wait = Number.isFinite(data.seconds) ? Date.now() - data.seconds * 1000 : null;
          job.card = data.card || null;              // очередь карты (card.py): кто на ней и сколько примерно ждать
          notify(job, false);
        } else if (event === 'recovery' && data) {
          thinkEnd(job);
          job.tool = null;
          job.message.recovery = data.stage;
          notify(job, false);
        } else if (event === 'part' && data) {       // часть ответа (run_part): запуск и итог — кнопке «Части»
          noteParts(job.message, data);
          notify(job, false);
        } else if (event === 'usage' && Number.isSafeInteger(data?.tokens) && data.tokens >= 0) {
          job.turnTokens = data.tokens;
          notify(job, false);
        } else if (event === 'closed') {             // сессия вышла или «Чат» заперт: перечитать через вход/блокировку
          break;
        } else if (event === 'tool' && data && typeof data.kind === 'string') {
          if (!data.skipped) {                       // skipped — MCP не ответил: шаг-ошибка без вызова, не крутить
            thinkEnd(job);                           // крутится одно: инструмент, а не «Думает…»
            job.scan = null;
            job.tool = data;
          }
          job.tooled = true;                         // по концу — перечитать: источники в ответе с сервера
          // плашка до перечитывания — без итогов шагов; запрос согласия на файлы MCP — сразу блоком под ответом
          (job.message.calls ||= []).push(data.consent ? { kind: data.kind, server: data.label, consent: data.consent }
            : data.kind === 'part' ? { kind: 'part', label: data.label } : { kind: data.kind });   // часть — с названием
          notify(job, false);
        } else if (event === 'source' && data) {
          (job.message.sources ||= []).push(data);
          notify(job, false);
        } else if (event === 'think' && data) {      // {text} — ход мысли виден, {} — модель только думает
          job.tool = null;                           // модель снова думает — инструмент кончился
          job.scan = null;
          if (!job.thinking) job.thinkFrom = Date.now();
          job.thinking = true;
          if (typeof data.text === 'string') job.message.reasoning = (job.message.reasoning || '') + data.text;
          notify(job, false);
        } else if (event === 'done' || event === 'error') {
          job.message.recovery = null;
          job.message.status = event === 'done' ? data.status : 'error';
          if (event === 'error') job.message.error = data.message;
          if (event === 'done') {
            if (Number.isFinite(data.reasoning_sec)) job.doneSec = data.reasoning_sec;
            Object.assign(job.message, { applied_parameters: data.applied_parameters, usage: data.usage, gen_ms: data.gen_ms, total_ms: data.total_ms });
          }
          cut = false;
          break;
        }
      }
    } catch {
      // связь оборвалась — ответ на сервере идёт дальше, диалог перечитается
    }
    if (cut) {
      job.lost = true;
      // A navigation can interrupt the stream just before pagehide. A genuine disconnect
      // still rereads the saved chat after the same short grace period as a direct turn.
      await new Promise(resolve => setTimeout(resolve, LEAVE_MS));
    }
    thinkEnd(job);
    // секунды, что записал сервер, — а не часы страницы: иначе «1 с» до перечитывания и «2 с» после
    if (job.doneSec !== undefined) job.thinkSum = job.message.reasoning_sec = job.doneSec;
    finish(job);
  }

  /* Токен — только тому адресу, для которого сервер его выдал: подключение сменило адрес (здесь,
   * в другой вкладке или у администратора) — прежний токен новому адресу не уходит. */
  async function tokenFor(connId, url) {
    const fresh = await api('GET', `/api/connections/${connId}/token`);
    if (fresh.chat_url !== url) throw new Error(tr("Адрес подключения сменился — отправьте сообщение ещё раз"));
    return fresh.token;
  }


  /* 400 с именем отправленного параметра профиля подключения и признаком отказа — слова profiles.REFUSED, как у хода
     через сервер (profiles.refusal): одного имени мало — ошибка длины контекста vLLM называет `max_tokens` */
  async function serviceRefusal(response, params, sampling = []) {
    let text = '';
    try {
      text = await response.text();
    } catch {
      // тело не прочиталось — без подробностей
    }
    const lowered = text.toLowerCase();
    const refused = response.status === 400 && REJECTED.some((marker) => lowered.includes(marker))
      && Object.keys(params || {}).find((name) => lowered.includes(name));
    // уровень рассуждения — выбор диалога, а не профиля (profiles.EFFORT_REFUSED)
    if (['reasoning_effort', 'reasoning'].includes(refused)) return tr("модель не принимает настройку рассуждения");
    if (sampling.includes(refused)) return tr("модель не принимает параметр «{0}» — сбросьте его в параметрах ответа", refused);
    if (refused) return tr("подключение не принимает параметр «{0}» — уберите его в профиле подключения", refused);
    let detail = '';
    try {
      const error = JSON.parse(text).error;
      detail = String((error && error.message) || error || '').slice(0, 300);
    } catch {
      // не JSON — без подробностей
    }
    return tr("Сервис ответил ошибкой ({0}){1}", response.status, detail ? `: ${detail}` : '');
  }

  async function readBrowser(job, turn) {
    job.message.via = 'browser';
    adoptIds(job, turn);
    // признак жизни; ответ уже не идёт (диалог удалили, историю стёрли) — читать его дальше незачем
    const beat = setInterval(() => {
      api('POST', `/api/chats/${job.chatId}/messages/${job.message.id}/alive`, undefined, { unlock: false }).catch((err) => {
        if (err.code === 'gone' || err.code === 'state') job.controller.abort();
      });
    }, BEAT_MS);
    let status = 'done';
    let cut = false;                                  // запрос оборвала сеть — или уход страницы (`LEAVE_MS`)
    try {
      const token = await tokenFor(job.connId, turn.url);
      let response;
      // `usage` в потоке (chat-usage.js): сервис отверг параметр — один повтор без него, подключение запомнено
      const ask = () => fetch(turn.url, { method: 'POST', signal: job.controller.signal,
        headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' },
        body: JSON.stringify({ ...(turn.params || {}), ...usageBody(job.connId), model: turn.model, messages: turn.messages,
          stream: true }),
        credentials: 'omit', referrerPolicy: 'no-referrer', cache: 'no-store' });
      try {
        response = await ask();
        if (response.status === 400 && usageRefused(job.connId, 400, await response.clone().text())) response = await ask();
      } catch (err) {
        cut = err instanceof TypeError;
        throw cut ? new Error(CORS) : err;
      }
      if (!response.ok) throw new Error(await serviceRefusal(response, turn.params, turn.sampling));
      // конец ответа — [DONE] или finish_reason; поток без них (обрыв, HTML вместо потока, пустой
      // ответ) — ошибка, а не готовый ответ; `length` — обрезан пределом длины модели
      let ending = null;
      try {
        for await (const { data } of readSSE(response)) {
          if (data === '[DONE]') {
            ending ||= 'stop';
            break;
          }
          if (!data || typeof data !== 'object') continue;
          if (data.error) throw new Error(tr("Модель прервала ответ: {0}", String(data.error.message || data.error).slice(0, 300)));
          if (data.applied_parameters && typeof data.applied_parameters === 'object') {
            const values = {};
            for (const [k, v] of Object.entries(data.applied_parameters)) {
              const probability = Number.isFinite(v) && v >= 0 && v <= 1;
              if (k === 'temperature' && Number.isFinite(v) && v >= 0 && v <= 2
                || k === 'min_p' && probability || k === 'top_p' && probability && v > 0
                || k === 'top_k' && Number.isSafeInteger(v) && v >= -1
                || k === 'thinking_token_budget' && Number.isSafeInteger(v) && v >= 0
                || k === 'reasoning_effort' && ['low', 'medium', 'high', 'none', 'minimal', 'xhigh', 'max'].includes(v)) values[k] = v;
            }
            job.applied = { ...job.applied, ...values };
          }
          const usage = usageOf(data.usage);
          if (usage) job.usage = { ...job.usage, ...usage };
          for (const choice of data.choices || []) {
            const text = choice && choice.delta && choice.delta.content;
            if (typeof text === 'string' && text) append(job, text);
            if (choice && typeof choice.finish_reason === 'string' && choice.finish_reason) ending = choice.finish_reason;
          }
          if (job.message.content.length > ANSWER_MAX) {     // как сервер: дальше не читать, прочитанное — ошибкой
            job.message.content = clip(job.message.content, ANSWER_MAX) + CUT_SIZE;
            throw new Error(tr("Ответ слишком длинный — обрезан"));
          }
        }
      } catch (err) {
        cut = err instanceof TypeError;
        throw cut ? new Error(tr("Связь с сервисом оборвалась")) : err;
      }
      if (!ending) throw new Error(tr("Модель оборвала ответ: поток кончился без признака конца"));
      if (ending === 'abort') throw new Error(tr("модель оборвала ответ"));
      if (ending === 'length') {
        job.message.content += CUT_LENGTH;
        throw new Error(tr("Ответ обрезан пределом длины модели"));
      }
    } catch (err) {
      if (err && err.name === 'AbortError') status = 'stopped';
      else {
        status = 'error';
        job.message.error = words(err);
      }
    }
    // Перезагрузка рвёт поток сетевой ошибкой за миг до `pagehide`: итог ошибки ждёт LEAVE_MS — успел `pagehide`,
    // и ответ сохранён «остановлен» с прочитанным (`job.parted`), а не ошибкой, которую сервер уже не сменил бы.
    if (cut) await new Promise((resolve) => { setTimeout(resolve, LEAVE_MS); });
    if (job.parted) {               // вкладку закрывали: итог уже ушёл keepalive — тот же итог сервер примет повторно
      status = 'stopped';
      job.message.content = job.parted.content;
    }
    job.message.status = status;
    job.message.content = wellFormed(job.message.content);
    // признак жизни — до конца сохранения: пока идут повторы PUT, другие вкладки не считают ответ брошенным
    // слова ошибки сервер хранит у ответа (`messages.error`): видны и после перечитывания диалога
    const error = status === 'error' ? clip(wellFormed(job.message.error || ''), ERROR_MAX) : '';
    // вкладку закрывали — итог тот же, что ушёл keepalive, с его числами: при закрытии дойдёт только он
    job.numbers = numbersOf(job);
    job.saving = job.parted || { content: job.message.content, status, ...(error ? { error } : {}), ...job.numbers };
    Object.assign(job.message, { applied_parameters: job.saving.applied_parameters, usage: job.saving.usage || null, gen_ms: job.saving.gen_ms ?? null,
      total_ms: job.saving.total_ms });
    await saveAnswer(job.chatId, job.message, job.saving);
    clearInterval(beat);
    finish(job);
  }

  return { readBrowser, readServer };
}
