import { locale, message, tr } from './i18n.js';
/* Подписка выбранного помощника; списание сброса — только по явному подтверждению. */
import { api, me } from './api.js';
import { dateTime } from './time.js';
import { el, openDialog, words } from './ui.js';
import { ENGINE_NAMES, USAGE_BY_MODEL } from './code-options.js';

const number = (n) => Number.isFinite(n) ? n.toLocaleString(locale()) : '—';
const date = (n) => Number.isFinite(n) ? dateTime(n) : tr("Не сообщается");
const resetAttempts = new Map();

function claudeResetLabel(kind) {
  return { fable: tr("Сброс Fable"), session: tr("5-часовой сброс"), weekly: tr("Недельный сброс"),
    full: tr("Полный сброс"), other: tr("Сброс Claude") }[kind];
}

function claudeResetEffect(kind) {
  return { fable: tr("Вернётся недельный расход Fable. 5-часовой лимит, если он есть, пополнится полностью."),
    session: tr("5-часовой лимит пополнится полностью."), weekly: tr("Общий недельный лимит пополнится полностью."),
    full: tr("5-часовой и общий недельный лимиты пополнятся полностью."),
    other: tr("Studio проверит ранее выбранный сброс.") }[kind];
}

/** shared — компьютер чужой (участник проекта): лимиты подписки видит только владелец, кнопки нет. */
export function usageView(host, { aid, engine, supported, shared = false, canReset = false, model = () => '' }) {
  let alive = true;
  let controller = null;
  let loading = false;
  let queuedLoad = null;
  let paintedModel = null;
  let resetting = false;
  let confirmation = null;
  let claudeGrant = null;
  const isClaude = engine === 'claude';
  const resetStorage = `studio-code-usage-reset:${me.id}:${aid}${isClaude ? ':claude' : ''}`;
  const resetLabel = () => resetKey ? tr("Повторить сброс") : isClaude && claudeGrant
    ? claudeResetLabel(claudeGrant.kind) : tr("Использовать недельный сброс");
  let resetKey = resetAttempts.get(resetStorage) || null;
  try { resetKey ||= sessionStorage.getItem(resetStorage); } catch { /* Повтор живёт в памяти страницы. */ }
  function rememberReset(key) {
    resetKey = key;
    if (key) resetAttempts.set(resetStorage, key);
    else resetAttempts.delete(resetStorage);
    try {
      if (key) sessionStorage.setItem(resetStorage, key);
      else sessionStorage.removeItem(resetStorage);
    } catch { /* Закрытое хранилище не мешает повтору с тем же ключом. */ }
  }
  const button = el('button', { type: 'button', id: 'code-usage', class: 'icon-btn code-usage',
    title: tr("Лимиты и статистика подписки"), 'aria-label': tr("Лимиты и статистика подписки"), 'aria-haspopup': 'dialog',
    hidden: shared });
  const remainingText = el('b', { id: 'code-usage-remaining' }, '—');
  // У DeepSeek Harness окон лимита нет: вместо недели — баланс DeepSeek по валютам (usage.balance).
  const balanceMode = engine === 'deepseek';
  const groupedQuotas = engine === 'antigravity';
  const byModel = USAGE_BY_MODEL.has(engine);
  button.append(el('span', {}, balanceMode ? tr("Баланс") : groupedQuotas ? tr("Мин. за неделю") : tr("Неделя")), remainingText);
  const content = el('div', { class: 'code-usage-content', 'aria-live': 'polite' });
  const close = el('button', { type: 'button', class: 'btn' }, tr("Закрыть"));
  const refresh = el('button', { type: 'button', class: 'btn', id: 'code-usage-refresh' }, tr("Обновить"));
  const reset = el('button', { type: 'button', class: 'btn', id: 'code-usage-reset', hidden: true }, tr("Использовать недельный сброс"));
  const result = el('p', { role: 'status', class: 'small', id: 'code-usage-reset-result' });
  const dialog = el('dialog', { id: 'code-usage-dialog', class: 'dialog code-usage-dialog',
    'aria-labelledby': 'code-usage-title' }, el('h2', { id: 'code-usage-title' },
    balanceMode ? tr("Баланс DeepSeek") : tr("{0} · подписка", ENGINE_NAMES[engine])),
  content, result, el('div', { class: 'actions' }, reset, refresh, close));
  host.append(dialog);
  close.addEventListener('click', () => dialog.close());
  function paintBalance(balance) {
    const items = balance?.available && Array.isArray(balance.items) ? balance.items : [];
    const first = items.find((item) => Number.isFinite(item.total));
    remainingText.textContent = first ? `${number(first.total)} ${first.currency}` : '—';
    button.dataset.level = !first ? 'unknown' : first.total > 0 ? 'green' : 'red';
    button.title = first ? tr("Баланс DeepSeek: {0} {1}", number(first.total), first.currency)
      : tr("Баланс DeepSeek не сообщается");
    button.setAttribute('aria-label', button.title);
    return el('section', { class: 'code-balance', 'aria-label': tr("Баланс DeepSeek") }, ...(items.length
      ? items.map((item) => el('div', { class: 'code-quota', 'data-currency': item.currency },
        el('div', { class: 'code-quota-head' }, el('b', {}, item.currency), el('span', {}, number(item.total))),
        el('p', { class: 'muted small' }, tr("Подарено: {0} · пополнено: {1}", number(item.granted), number(item.topped_up)))))
      : [el('p', { class: 'muted' }, message(balance?.reason || tr("Баланс DeepSeek не сообщается")))]));
  }
  function paintClaudeResets(grants) {
    const rows = Array.isArray(grants) ? grants : [];
    claudeGrant = rows.find((row) => row.reset_key) || null;
    const count = Array.isArray(grants) ? rows.reduce((total, row) => total + row.count, 0) : null;
    return el('section', { class: 'code-reset-credits' },
      el('h3', {}, count === null ? tr("Доступные сбросы лимита") : tr("Доступные сбросы лимита · {0}", number(count))),
      count ? el('dl', { class: 'code-usage-summary' }, ...rows.flatMap((row) => [
        el('dt', {}, `${claudeResetLabel(row.kind)} · ${number(row.count)}`),
        el('dd', {}, Number.isFinite(row.expires_at) ? tr("До {0}", date(row.expires_at)) : tr("Срок действия не сообщается"))
      ])) : count === null ? el('p', { class: 'muted small' }, tr("Не сообщается")) : null);
  }
  function paint(data) {
    const weeks = (Array.isArray(data.windows) ? data.windows : []).filter((w) =>
      w.id === 'seven_day' || !isClaude && w.window_minutes === 10080);
    const week = groupedQuotas ? weeks.filter((w) => w.available && Number.isFinite(w.remaining_percent))
      .reduce((least, w) => !least || w.remaining_percent < least.remaining_percent ? w : least, null) : weeks[0];
    const remaining = week?.available && Number.isFinite(week.remaining_percent) ? week.remaining_percent : null;
    remainingText.textContent = remaining === null ? '—' : `${number(remaining)}%`;
    button.dataset.level = remaining === null ? 'unknown' : remaining <= 10 ? 'red' : remaining <= 30 ? 'yellow' : 'green';
    button.title = remaining === null ? tr("Недельный лимит не сообщается · Подробности подписки")
      : groupedQuotas ? tr("{0} · осталось {1}% · сброс {2}", message(week.label), number(remaining), date(week.resets_at))
        : tr("Недельный лимит: осталось {0}% · сброс: {1}", number(remaining), date(week.resets_at));
    button.setAttribute('aria-label', button.title);
    const windows = balanceMode ? [paintBalance(data.balance)] : (Array.isArray(data.windows) ? data.windows : []).map((w) => {
      const remaining = w.available && Number.isFinite(w.remaining_percent) ? w.remaining_percent : null;
      const meter = el('meter', { min: '0', max: '100', value: remaining ?? 0, hidden: remaining === null,
        'aria-label': tr("{0}: осталось {1}%", message(w.label), number(remaining)) });
      return el('div', { class: 'code-quota', 'data-window': w.id },
        el('div', { class: 'code-quota-head' }, el('b', {}, message(w.label)),
          el('span', {}, remaining === null ? tr("Нет данных") : tr("Осталось {0}%", number(remaining)))), meter,
        el('p', { class: 'muted small' }, remaining === null ? message(w.reason || tr("Провайдер не сообщает этот лимит"))
          : tr("Использовано {0}% · сброс: {1}", number(w.used_percent), date(w.resets_at))));
    });
    const stats = data.statistics || {};
    const summary = stats.summary || {};
    const claudeResets = isClaude ? paintClaudeResets(data.claude_resets) : null;
    reset.hidden = !canReset || !(isClaude ? claudeGrant || resetKey : engine === 'codex' && (summary.available_resets > 0 || resetKey));
    reset.disabled = resetting;
    reset.textContent = resetLabel();
    const labels = { ...(engine === 'codex' ? { available_resets: tr("Доступные сбросы лимита") } : {}),
      lifetime_tokens: tr("Токенов за всё время"), peak_daily_tokens: tr("Максимум токенов за день"),
      longest_running_turn_sec: tr("Самый долгий ход, секунд"), current_streak_days: tr("Дней подряд сейчас"),
      longest_streak_days: tr("Максимум дней подряд"), total_sessions: tr("Сессий в истории CLI"),
      total_messages: tr("Сообщений в истории CLI") };
    const entries = Object.entries(labels).filter(([key]) => key === 'available_resets' || Number.isFinite(summary[key]));
    const resetCredits = engine === 'codex' && summary.available_resets !== 0 && Array.isArray(stats.reset_credits)
      ? stats.reset_credits : [];
    const resetDetails = engine === 'codex' && (summary.available_resets > 0 || resetCredits.length)
      ? el('div', { class: 'code-reset-credits' }, el('h4', {}, tr("Срок действия сбросов")),
        resetCredits.length ? el('dl', { class: 'code-usage-summary' }, ...resetCredits.flatMap((credit, index) =>
          [el('dt', {}, tr("Сброс {0}", index + 1)),
            el('dd', {}, Number.isFinite(credit.expires_at) ? tr("До {0}", date(credit.expires_at)) : tr("Не сообщается"))]))
          : el('p', { class: 'muted small' }, tr("Срок действия не сообщается")),
        resetCredits.length && summary.available_resets > resetCredits.length
          ? el('p', { class: 'muted small' }, tr("Сроки указаны для {0} из {1} сбросов", resetCredits.length, number(summary.available_resets)))
          : null) : null;
    const daily = (Array.isArray(stats.daily) ? stats.daily : []).slice(-31);
    const links = (Array.isArray(data.links) ? data.links : []).filter((link) => {
      try { return new URL(link.url).protocol === 'https:'; } catch { return false; }
    });
    content.replaceChildren(...[
      el('p', { class: 'muted' }, [data.plan, data.message,
        data.model_ignored && tr("Мост показывает общие лимиты. Обновите мост для просмотра лимитов выбранной модели.")].filter(Boolean).map(message).join(' · ')), ...windows, claudeResets,
      el('h3', {}, tr("Статистика использования")),
      el('p', { class: 'muted small' }, message(stats.source || data.source || '')),
      entries.length ? el('dl', { class: 'code-usage-summary' }, ...entries.flatMap(([key, label]) =>
        [el('dt', {}, label), el('dd', {}, Number.isFinite(summary[key]) ? number(summary[key]) : tr("Не сообщается"))])) : null,
      resetDetails,
      engine === 'codex' && summary.available_resets > 0 && !canReset
        ? el('p', { class: 'muted small' }, tr("Обновите мост на компьютере для использования сбросов.")) : null,
      !stats.available ? el('p', { class: 'muted' }, message(stats.reason || tr("Провайдер не сообщает статистику подписки"))) : null,
      daily.length ? el('details', {}, el('summary', {}, tr("Использование по дням")),
        el('table', { class: 'code-usage-days' }, el('thead', {}, el('tr', {}, el('th', {}, tr("Дата")), el('th', {}, tr("Токены")))),
          el('tbody', {}, ...daily.map((d) => el('tr', {}, el('td', {}, d.date), el('td', {}, number(d.tokens))))))) : null,
      el('p', { class: 'muted small' }, tr("Обновлено: {0} · кэш {1} с", date(data.checked_at), data.cache_ttl || 60)),
      ...links.map((link) => el('p', {}, el('a', { href: link.url, target: '_blank', rel: 'noopener noreferrer' }, message(link.label))))
    ].filter((node) => node !== null));
  }
  /** passive — обновление после конца задания, не по действию владельца: срок PIN компьютера не продлевает. */
  async function load(fresh = false, passive = false) {
    if (shared) return;
    const selectedModel = byModel ? model() : '';
    if (byModel && selectedModel !== paintedModel) {
      remainingText.textContent = '—';
      button.dataset.level = 'unknown';
      button.title = tr("Лимиты и статистика подписки");
      button.setAttribute('aria-label', button.title);
    }
    if (loading || resetting) {
      queuedLoad = { fresh: fresh || !!queuedLoad?.fresh, passive: passive && (queuedLoad?.passive ?? true) };
      return;
    }
    if (!supported) {
      content.replaceChildren(el('p', {}, tr("Обновите мост на компьютере для просмотра лимитов и статистики.")));
      refresh.disabled = true;
      return;
    }
    loading = true;
    refresh.disabled = true;
    reset.disabled = true;
    controller = new AbortController();
    if (dialog.open) content.replaceChildren(el('p', { class: 'muted' }, tr("Получаю данные подписки…")));
    try {
      const suffix = selectedModel ? `&model=${encodeURIComponent(selectedModel)}` : '';
      const data = await api('GET', `/api/code/agents/${aid}/usage?engine=${engine}&refresh=${fresh}${suffix}`, undefined,
        { signal: controller.signal, ...(passive ? { headers: { 'x-studio-passive': '1' } } : {}) });
      if (alive && selectedModel === (byModel ? model() : '')) { paint(data); paintedModel = selectedModel; }
      else if (alive) queuedLoad ??= { fresh: false, passive: true };
    } catch (err) {
      if (alive && !controller.signal.aborted && selectedModel === (byModel ? model() : '')) {
        if (isClaude && !resetKey) reset.hidden = true;
        remainingText.textContent = '—';
        button.dataset.level = 'unknown';
        button.title = tr("Лимиты недоступны: {0}", words(err));
        button.setAttribute('aria-label', button.title);
        content.replaceChildren(el('p', { class: 'error' }, words(err)));
      }
    } finally {
      loading = false;
      if (alive) { refresh.disabled = false; reset.disabled = false; }
      const next = queuedLoad;
      queuedLoad = null;
      if (alive && next) load(next.fresh, next.passive);
    }
  }
  reset.addEventListener('click', () => {
    if (reset.hidden || loading || resetting || confirmation?.isConnected) return;
    const grant = !resetKey || claudeGrant?.reset_key === resetKey ? claudeGrant : null;
    const key = resetKey || grant?.reset_key;
    const submit = el('button', { type: 'button', class: 'btn btn-accent' }, tr("Использовать сброс"));
    const title = isClaude ? (grant ? claudeResetLabel(grant.kind) : tr("Повторить сброс Claude?")) : tr("Сбросить лимиты Codex?");
    const body = isClaude ? [el('p', {}, grant ? claudeResetEffect(grant.kind) : tr("Studio проверит ранее выбранный сброс.")),
      el('p', {}, tr("Будет использован один сброс Claude. Это действие нельзя отменить."))]
      : [el('p', {}, tr("Будет использован один доступный сброс лимитов Codex. Это действие нельзя отменить."))];
    confirmation = openDialog(host, { id: 'code-usage-reset-confirm', title, body, actions: [submit] });
    submit.addEventListener('click', async () => {
      if (resetting || isClaude && !key) return;
      rememberReset(key || crypto.randomUUID());
      resetting = true;
      refresh.disabled = reset.disabled = true;
      confirmation.close();
      result.textContent = tr("Применяю сброс…");
      try {
        const data = await api('POST', `/api/code/agents/${aid}/usage/reset`, { engine, idempotency_key: resetKey });
        const messages = { reset: isClaude ? tr("Сброс Claude применён.") : tr("Лимиты Codex сброшены."),
          alreadyRedeemed: tr("Этот сброс уже применён."),
          nothingToReset: tr("Сейчас нет лимитов, доступных для сброса. Сброс не использован."),
          noCredit: tr("Доступных сбросов больше нет."),
          stale: tr("Данные сброса изменились. Проверьте обновлённые лимиты Claude."),
          blocked: tr("Claude сейчас не разрешает применить этот сброс.") };
        if (!Object.hasOwn(messages, data.outcome)) throw new Error(tr("Не удалось подтвердить сброс. Повторите попытку."));
        rememberReset(null);
        if (alive) result.textContent = messages[data.outcome];
      } catch (err) {
        if (alive) result.textContent = tr("{0}. Повтор использует тот же сброс.", words(err));
      } finally {
        resetting = false;
        if (alive) {
          reset.textContent = resetLabel();
          queuedLoad = null;
          await load(true);
        }
      }
    });
  });
  button.addEventListener('click', () => { dialog.showModal(); load(); });
  refresh.addEventListener('click', () => load(true));
  load();
  return { button, refresh: () => load(false, true), unmount() { alive = false; controller?.abort(); confirmation?.close(); dialog.remove(); } };
}
