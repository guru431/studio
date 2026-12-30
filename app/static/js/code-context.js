import { locale, tr } from './i18n.js';
/* Подробности сессии: числа CLI и параметры чата, только память страницы. */
import { el } from './ui.js';
import { accessLabel, effortLabel, ENGINE_NAMES } from './code-options.js';
import { duration } from './time.js';
import { contextMeter } from './context-meter.js';

const number = (value) => Number.isFinite(value) ? value.toLocaleString(locale()) : tr("Не сообщается");
const NO_DATA = () => tr("нет данных");

export function contextView(host, { chat, engine, project, messages, onCache }) {
  let context = null;
  let settings = {};
  let cacheTimer = null;
  // Время хода и сессии — числа моста (мост 0.48.0); скорость считает страница по ходу, начатому при ней.
  let times = { turn: null, session: null };
  let speed = null;
  let startOutput;                   // usage.output при начале хода; undefined — ход начат не при этой странице
  const hasCache = ['codex', 'claude', 'studio'].includes(engine);
  const { node: button, set: setMeter } = contextMeter('code-context');
  const content = el('dl', { class: 'code-usage-summary code-session-summary', 'aria-live': 'polite' });
  const close = el('button', { type: 'button', class: 'btn' }, tr("Закрыть"));
  const dialog = el('dialog', { id: 'code-context-dialog', class: 'dialog code-usage-dialog',
    'aria-labelledby': 'code-context-title' }, el('h2', { id: 'code-context-title' }, tr("Сессия и контекст")), content,
  el('p', { class: 'muted small' }, engine === 'opencode'
    ? tr('Контекст — текущая заполненность окна. Токены накапливаются по завершённым запросам из Студии; запросы из других приложений в эту сумму не входят. Стоимость всей сессии сообщает OpenCode.')
    : engine === 'antigravity'
      ? tr("Токены основного агента за ход и сессию включают повторное чтение кэша. Расход субагентов показан в подзадачах. Заполнение контекста считается отдельно.")
    : engine === 'deepseek'
      ? tr("Контекст — текущая заполненность окна. Токены накапливаются по завершённым запросам из Студии; запросы из других приложений в эту сумму не входят.")
      : tr("Контекст — текущая заполненность окна. Расход токенов — накопленный за сессию, включая повторное чтение контекста. Данные сообщает помощник.")),
  el('p', { class: 'muted small' }, tr("Время хода — от принятия задания мостом до конца ответа, вместе с ожиданием ответов на карточки. Скорость — выходные токены хода, делённые на его время.")),
  el('div', { class: 'dialog-actions' }, close));
  host.append(dialog);

  function cacheStatus() {
    const cache = context?.cache;
    const model = /^gpt-(\d+)(?:\.(\d+))?(?:-|$)/.exec(settings.model || '');
    const modern = model && (+model[1] >= 6 || (+model[1] === 5 && +model[2] >= 6));
    const ttl = engine === 'codex' && modern ? 1800
      : ['claude', 'studio'].includes(engine) && [300, 3600].includes(cache?.ttl_seconds) ? cache.ttl_seconds : null;
    const now = Date.now() / 1000;
    if (!ttl || cache?.model !== settings.model || !Number.isFinite(cache?.updated_at)
        || cache.updated_at <= 0 || cache.updated_at > now) {
      return { state: 'unknown', text: '—', title: tr("Кэш: время не сообщается") };
    }
    const seconds = Math.max(0, Math.ceil(ttl - (now - cache.updated_at)));
    return { state: seconds ? 'estimated' : 'elapsed',
      text: `≈${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`,
      title: seconds ? tr("Кэш: ориентировочно осталось {0} мин {1} с", Math.floor(seconds / 60), seconds % 60)
        : tr("Кэш: расчётные {0} минут прошли; состояние серверного кэша неизвестно", ttl / 60) };
  }
  function paintCache() {
    if (!hasCache) return;
    const value = cacheStatus();
    onCache(value);
    if (value.state === 'estimated' && !document.hidden) {
      cacheTimer ??= setInterval(paintCache, 1000);
    } else {
      clearInterval(cacheTimer);
      cacheTimer = null;
    }
  }
  function paint() {
    const usage = context?.usage || {};
    const entries = [
      [tr("Помощник"), ENGINE_NAMES[engine]], [tr("Проект"), project?.name || '—'], [tr("Сессия"), chat],
      [tr("Модель"), settings.model || tr("Не сообщается")], [tr("Усилие"), effortLabel(settings.effort)],
      [tr("Права"), accessLabel(engine, settings.access)], [tr("Сообщений в ленте"), number(messages())],
      [tr("Общий размер контекста, токенов"), number(context?.limit)],
      [tr("Занято токенов"), number(context?.used)],
      [tr("Свободно токенов"), number(context ? Math.max(0, context.limit - context.used) : null)],
      [tr("Заполнено"), Number.isFinite(context?.percent) ? `${number(context.percent)}%` : tr("Не сообщается")],
      [engine === 'antigravity' ? tr("Токены основного агента в Студии")
        : ['opencode', 'deepseek', 'pi'].includes(engine) ? tr('Токены завершённых ходов Студии')
        : tr("Потрачено токенов за сессию"), number(usage.total)],
      [tr("Входные токены"), number(usage.input)], [tr("Выходные токены"), number(usage.output)],
      [tr("Рассуждения, токенов"), number(usage.reasoning)],
      ...(hasCache || Number.isFinite(usage.cached) || Number.isFinite(usage.cache_write) ? [
        [tr("Из кэша"), number(usage.cached), 'code-context-cache-read'],
        [tr("Запись в кэш"), number(usage.cache_write), 'code-context-cache-write'],
      ] : []),
      [tr("Время последнего хода"), duration(times.turn), 'code-turn-time'],
      [tr("Время ходов сессии"), duration(times.session), 'code-session-time'],
      [tr("Скорость последнего хода"), speed === null ? NO_DATA() : tr("{0} ток/с", speed.toLocaleString(locale())), 'code-turn-speed'],
      ...(engine === 'opencode' || Number.isFinite(context?.cost?.amount) ? [[tr('Стоимость сессии, USD'),
        Number.isFinite(context?.cost?.amount) ? context.cost.amount.toLocaleString(locale(), { maximumFractionDigits: 6 })
          : tr('Не сообщается')]] : []),
      ...(engine === 'opencode' ? [[tr('Основной агент'), settings.agent_mode || tr('Не сообщается')]] : []),
    ];
    content.replaceChildren(...entries.flatMap(([label, value, id]) => [el('dt', {}, label), el('dd', id ? { id } : {}, value)]));
  }
  function setTimes(data) {
    const ms = (value) => Number.isFinite(value) && value >= 0 ? value : null;
    times = { turn: ms(data?.turn_ms), session: ms(data?.session_ms) };
  }
  button.addEventListener('click', () => { paint(); dialog.showModal(); });
  close.addEventListener('click', () => dialog.close());
  paintCache();
  if (hasCache) document.addEventListener('visibilitychange', paintCache);
  return {
    button,
    sessionTokens: () => context?.usage?.total,
    settings(data) { settings = { ...settings, ...data }; paintCache(); if (dialog.open) paint(); },
    /** Время хода и сессии из ответа `state` (`turn_ms`, `session_ms`; нет — «нет данных»). */
    timing(data) { setTimes(data); if (dialog.open) paint(); },
    /** Событие `turn`: точка отсчёта выходных токенов хода. */
    turnStarted() { startOutput = context?.usage?.output ?? null; },
    /** Ход застан снимком (`snapshot`) или кончился без этой страницы (`idle`): точки отсчёта нет. */
    turnLost() { startOutput = undefined; },
    /** Конец хода (`done`): время и скорость — разница выходных токенов, делённая на время хода. */
    turnDone(data) {
      setTimes(data);
      const output = context?.usage?.output;
      const tokens = data.turn_output_tokens ?? (Number.isFinite(output) && Number.isFinite(startOutput) ? output - startOutput : -1);
      // ноль выходных токенов — помощник их не сообщил: «нет данных», не «0 ток/с»
      speed = tokens > 0 && times.turn > 0 ? Math.round(tokens / (times.turn / 1000)) : null;
      startOutput = undefined;
      if (dialog.open) paint();
    },
    update(data) {
      if (!data) return;
      if (!Number.isFinite(data.used) || !Number.isFinite(data.limit) || data.used < 0 || data.limit <= 0) {
        if (data.usage || data.cost) {
          context = { ...context, ...(data.usage ? { usage: data.usage } : {}), ...(data.cost ? { cost: data.cost } : {}) };
          paintCache();
          if (dialog.open) paint();
        }
        return;
      }
      const percent = Math.min(100, Math.round(1000 * data.used / data.limit) / 10);
      context = { ...data, percent };
      paintCache();
      setMeter(data.used, data.limit);
      if (dialog.open) paint();
    },
    unmount() { clearInterval(cacheTimer); document.removeEventListener('visibilitychange', paintCache); dialog.remove(); },
  };
}
