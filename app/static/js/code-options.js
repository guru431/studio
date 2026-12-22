import { tr } from './i18n.js';
import { el } from './ui.js';
/* Режимы CLI: сервер и мост проверяют значения независимо от страницы. */
export const ENGINE_NAMES = { claude: 'Claude Code', codex: 'Codex', opencode: 'OpenCode', deepseek: 'DeepSeek Harness',
  antigravity: 'Antigravity CLI', pi: 'Pi Coding Agent', studio: 'Studio CLI' };
/** Уточнение во время хода ждёт конца ответа: «Уточнить сейчас» нет. */
export const QUEUE_ONLY = new Set(['opencode', 'deepseek', 'antigravity', 'pi']);
export const NATIVE_ACCESS_ONLY = new Set(['antigravity', 'pi']);
export const engineHas = (agent, engine, feature) => !!agent?.[engine]?.features?.includes(feature);
/** Лимиты (у DeepSeek Harness — баланс) зависят от провайдера выбранной модели: панель спрашивает с ?model=. */
export const USAGE_BY_MODEL = new Set(['opencode', 'deepseek']);

export const STUDIO_DEFAULTS = { effort: 'high', access: 'auto' };

export function engineOrder(choices = {}) {
  const priority = (engine) => choices[engine]?.priority ?? (engine === 'studio' ? 0 : Infinity);
  return Object.keys(ENGINE_NAMES).sort((a, b) => priority(a) - priority(b));
}

export const ACCESS = {
  claude: { default: tr("Обычные права"), auto: tr("Автоматически"), acceptEdits: tr("Правка файлов"),
    plan: tr("Только план"), bypassPermissions: tr("Полный доступ"), dontAsk: tr("Без запросов") },
  codex: { 'read-only': tr("Только чтение"), 'workspace-write': tr("Проект"), 'danger-full-access': tr("Полный доступ") },
  opencode: { default: tr("Правила OpenCode"), auto: tr("Автоматически") },
  deepseek: { default: tr("По настройкам DeepSeek Harness"), 'read-only': tr("Только чтение"),
    'workspace-write': tr("Правка в папке проекта"), 'danger-full-access': tr("Полный доступ") },
  antigravity: { default: tr("По настройкам помощника"), 'danger-full-access': tr("Полный доступ без подтверждений") },
  pi: { default: tr("По настройкам помощника"), 'read-only': tr("Только инструменты чтения"),
    'danger-full-access': tr("Полный доступ") },
};

ACCESS.studio = ACCESS.claude;

export function accessChoices(engine, extended, shared = false) {
  return Object.entries(ACCESS[engine]).filter(([value]) => (!shared || value !== 'danger-full-access')
    && (!NATIVE_ACCESS_ONLY.has(engine) || value === 'default' || extended));
}

export function accessLabel(engine, value) {
  return ACCESS[engine]?.[value] || (value ? String(value) : tr("Не получено"));
}

export function effortLabel(value) {
  return value === 'persistent' ? 'Persistent' : value || tr("Не получено");
}

/** У старого моста только общий список. В настройках объединяем возможности одной модели на разных компьютерах. */
export function fillEfforts(select, catalogs, model, current, { value = select.value, keepSaved = false } = {}) {
  const efforts = new Set();
  let scoped = false;
  for (const catalog of catalogs) {
    const models = catalog?.models || [];
    const row = models.find(m => m.id === (model || catalog.defaults?.model));
    if (!row && models.some(m => m.efforts)) continue;
    if (row?.efforts) scoped = true;
    for (const e of row?.efforts || catalog?.efforts || []) efforts.add(e);
  }
  if (keepSaved && value && !scoped) efforts.add(value);
  const label = scoped && current && !efforts.has(current) ? tr("По умолчанию") : effortLabel(current);
  select.replaceChildren(el('option', { value: '' }, label),
    ...[...efforts].map(e => el('option', { value: e }, effortLabel(e))));
  select.value = efforts.has(value) ? value : '';
}
