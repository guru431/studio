import { locale, tr } from './i18n.js';
import { el } from './ui.js';

const SAMPLE_MS = 1000;
const CHARS_PER_TOKEN = 3;  // общая оценка Студии для текста без токенизатора (chat.DEFAULT_RATIO)

export function turnMetrics(id) {
  const node = el('div', { id, class: 'turn-metrics', hidden: true });
  let chars = 0;
  let sampled = 0;
  let sampledAt = 0;
  let confirmed = null;
  let speed = null;
  let timer = null;
  const number = (value) => value.toLocaleString(locale());

  function paint() {
    const count = confirmed !== null ? tr("Учтено {0} ток.", number(confirmed))
      : chars ? tr("≈{0} ток. текста", number(Math.ceil(chars / CHARS_PER_TOKEN))) : '';
    const rate = speed === null ? '' : `≈${tr("{0} ток/с", number(speed))}`;
    const value = [rate, count].filter(Boolean).join(' · ');
    if (node.textContent !== value) node.textContent = value;
    node.hidden = !value;
  }

  function sample() {
    const now = performance.now();
    const elapsed = now - sampledAt;
    if (elapsed <= 0) return;
    speed = Math.round((chars - sampled) / CHARS_PER_TOKEN * 1000 / elapsed);
    sampled = chars;
    sampledAt = now;
    paint();
  }

  function pause() {
    clearInterval(timer);
    timer = speed = null;
    paint();
  }

  function report(tokens) {
    if (Number.isSafeInteger(tokens) && tokens >= (confirmed ?? 0)) {
      confirmed = tokens;
      paint();
    }
  }

  function update(length, live = true) {
    if (length === chars) return;
    if (!live || length < chars) {
      chars = length;
      pause();
      return;
    }
    const first = timer === null;
    if (first) {
      sampled = chars;
      sampledAt = performance.now();
      timer = setInterval(sample, SAMPLE_MS);
    }
    chars = length;
    if (first) paint();
  }

  return {
    node, pause, report,
    start(text, tokens) {
      chars = typeof text === 'string' ? text.length : 0;
      confirmed = null;
      pause();
      report(tokens);
    },
    update,
    append(text) { update(chars + text.length); },
  };
}
