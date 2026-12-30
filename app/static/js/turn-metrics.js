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
  let session = null;
  let speed = null;
  let reportedSpeed = null;
  let timer = null;
  let cacheAge = null;
  const number = (value) => value.toLocaleString(locale());
  const tokens = (value) => value === null ? '—' : number(value);

  function paint() {
    const used = confirmed ?? (chars ? Math.ceil(chars / CHARS_PER_TOKEN) : null);
    const prefix = confirmed === null && used !== null ? '≈' : '';
    const count = used === null && session === null ? ''
      : tr("Токены: {0} ({1})", prefix + tokens(used), tokens(session));
    const rateValue = reportedSpeed ?? speed;
    const rate = rateValue === null ? '' : `${reportedSpeed === null ? '≈' : ''}${tr("{0} т/с",
      rateValue < 0.1 ? `<${number(0.1)}` : rateValue.toLocaleString(locale(), { maximumFractionDigits: rateValue < 10 ? 1 : 0 }))}`;
    const cache = rate || count || cacheAge ? tr("Таймер кэша: {0}", cacheAge?.text || '—') : '';
    const value = [rate, count, cache].filter(Boolean).join(' · ');
    if (node.textContent !== value) node.textContent = value;
    node.hidden = !value;
    const detail = reportedSpeed === null ? tr("Скорость поступления видимого текста. Токены ответа (сессии).")
      : tr("Средняя скорость по выходным токенам. Токены ответа (сессии).");
    node.title = [count, detail, cache && (cacheAge?.title || tr("Кэш: время не сообщается"))].filter(Boolean).join('\n');
  }

  function sample() {
    const now = performance.now();
    const elapsed = now - sampledAt;
    if (elapsed <= 0) return;
    if (chars > sampled) speed = (chars - sampled) / CHARS_PER_TOKEN * 1000 / elapsed;
    sampled = chars;
    sampledAt = now;
    paint();
  }

  function pause() {
    clearInterval(timer);
    timer = null;
    paint();
  }

  function report({ tokens, sessionTokens, output, elapsed, final = false } = {}) {
    if (Number.isSafeInteger(tokens) && tokens >= 0 && (final || tokens >= (confirmed ?? 0))) confirmed = tokens;
    if (Number.isSafeInteger(sessionTokens) && sessionTokens >= 0) session = sessionTokens;
    if (Number.isSafeInteger(output) && output > 0 && Number.isFinite(elapsed) && elapsed > 0) {
      reportedSpeed = output * 1000 / elapsed;
    }
    paint();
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
    cache(value) { cacheAge = value; paint(); },
    start(text, usage) {
      chars = typeof text === 'string' ? text.length : 0;
      confirmed = session = reportedSpeed = speed = null;
      pause();
      report(usage);
    },
    update,
    append(text) { update(chars + text.length); },
  };
}
