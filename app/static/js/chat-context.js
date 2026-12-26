import { contextMeter } from './context-meter.js';

const DELAY_MS = 800;

/** Кольцо: `available()` — можно ли оценить контекст до отправки запроса, `open()` — окно по нажатию.
 * `request()` — Promise оценки {tokens, limit} или null, если диалог уже закрыт.
 * → { node, schedule, hide } */
export function contextRing(request, { open, available = () => true } = {}) {
  const { node, set } = contextMeter('ctx-meter', { estimated: true });
  node.hidden = true;
  if (open) node.addEventListener('click', () => open());
  let timer = null;
  let seq = 0;

  function paint(out) {
    if (!out) {
      node.hidden = true;
      return;
    }
    node.hidden = false;
    set(out.tokens, out.limit);
  }

  async function run(mine) {
    let out = null;
    try {
      out = await request();
    } catch {
      out = { tokens: null, limit: null };         // оценка — подсказка: отказ — «нет данных», а не слова ошибки
    }
    if (mine === seq) paint(out);
  }

  return {
    node,
    /** Оценить заново через DELAY_MS (прежний отложенный запрос отменяется); `now` — сразу (открыли диалог). */
    schedule(now = false) {
      clearTimeout(timer);
      const mine = ++seq;
      if (!available()) return paint(null);
      // Занимаем место сразу, чтобы ответ /estimate не сдвинул действия под пальцем.
      if (node.hidden) paint({ tokens: null, limit: null });
      if (now) run(mine);
      else timer = setTimeout(() => run(mine), DELAY_MS);
    },
    hide() {
      clearTimeout(timer);
      seq++;
      node.hidden = true;
    },
  };
}
