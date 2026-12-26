/* Версии и обновления программ компьютера; состояние существует только пока открыты сведения. */
import { api } from './api.js';
import { tr } from './i18n.js';
import { el, words } from './ui.js';
import { ENGINE_NAMES } from './code-options.js';

const names = { ...ENGINE_NAMES, vscode: 'Visual Studio Code', 'vscode-insiders': 'VS Code Insiders' };
const guides = { claude: 'https://code.claude.com/docs/en/overview#get-started',
  codex: 'https://github.com/openai/codex#installing-and-running-codex-cli',
  opencode: 'https://opencode.ai/docs/', deepseek: 'https://www.deepseek.com/harness/en/',
  antigravity: 'https://antigravity.google/docs/cli/getting-started/', pi: 'https://pi.dev/' };
const sources = { vscode: 'Расширение VS Code', vscode_insiders: 'Расширение VS Code Insiders',
  desktop: 'Приложение Desktop', store: 'Desktop из Microsoft Store', npm: 'npm', python: 'Python',
  winget: 'WinGet', homebrew: 'Homebrew', sdk: 'В составе Studio Agent', native: 'Отдельный CLI' };
const reasons = {
  not_installed: 'Не установлено', bridge: 'Обновляется вместе с мостом',
  manager: 'Установщик не найден на компьютере', manual: 'Обновите программу на компьютере',
  check: 'Не удалось проверить', node: 'Нужен Node.js новее установленного', unusable: 'CLI этой установки не запускается',
  license: 'WinGet не запускается: недоступна лицензия App Installer',
};
const failures = {
  license: reasons.license, manager: reasons.manager, files_in_use: 'Файлы программы заняты другим процессом',
  access_denied: 'Установщику отказано в доступе', timeout: 'Установщик не завершился за отведённое время',
  installation: 'Установка изменилась. Обновите список версий.', verification: 'Установленную версию не удалось подтвердить',
  installer: 'Установщик завершился с ошибкой',
};
const results = {
  updated: 'Обновление установлено, версия проверена', current: 'Установлена актуальная версия',
  pending: 'Установщик завершился, версия пока не изменилась',
};
const states = {
  waiting: 'Обновление начнётся после завершения активных заданий', updating: 'Устанавливаю обновление…',
  done: 'Обновление установлено, версия проверена', error: 'Обновить не удалось. Повторите проверку версий и попробуйте ещё раз.',
  cancelled: 'Обновление отменено',
};

export function softwareView({ locked }) {
  const host = el('section', { class: 'code-software', 'aria-live': 'polite' });
  let agent, controller, timer, generation = 0;

  function clear() {
    generation += 1;
    clearTimeout(timer);
    controller?.abort();
    agent = null;
    host.replaceChildren();
  }

  function paint(data) {
    const busy = ['waiting', 'updating'].includes(data.update.state);
    const items = data.items.flatMap((item) => item.installations?.length
      ? item.installations.map((variant) => ({ ...variant, id: item.id })) : [item]);
    const rows = items.map((item) => {
      const label = item.id === 'antigravity'
        ? item.source === 'desktop' ? 'Antigravity IDE' : 'Antigravity CLI' : names[item.id];
      const bundled = item.installed && item.source === 'sdk';
      const install = bundled && item.id === 'claude' && item.can_update;
      const guide = !item.installed && item.reason === 'not_installed' && guides[item.id];
      const needsAgy = item.id === 'antigravity' && item.source === 'desktop'
        && !items.some((row) => row.id === 'antigravity' && row.source === 'native' && row.installed);
      const current = item.reason === 'check' ? tr('Нет данных')
        : item.installed ? item.version || tr('Нет данных') : tr('Не установлено');
      const versionLabel = bundled ? tr('В составе Studio Agent · {0}', current)
        : item.installed || item.reason === 'check' ? tr('Установлено: {0}', current) : current;
      const versionState = !bundled && item.installed && item.version && item.latest && item.reason !== 'check'
        ? item.update_available ? 'outdated' : 'current' : 'unknown';
      const details = el('div', { class: 'code-software-versions' },
        el('div', { class: 'code-software-numbers' },
          el('span', { class: 'code-software-version', 'data-state': versionState }, versionLabel),
          versionState === 'current' ? el('span', { class: 'muted' }, tr('Установлена актуальная версия'))
            : ['store', 'winget'].includes(item.source) ? (item.can_update
              ? el('span', { class: 'muted' }, tr('Проверка обновлений через WinGet')) : null)
              : item.latest || item.installed && !['bridge', 'manual', 'unusable'].includes(item.reason) ? el('span', { class: 'muted' },
                tr('Актуальная версия: {0}', item.latest || tr('Не удалось проверить'))) : null));
      const meta = el('div', { class: 'code-software-meta muted small' });
      if (item.installed && !bundled && sources[item.source]) meta.append(el('span', {}, tr(sources[item.source])));
      if (item.used) meta.append(el('strong', {}, tr('Используется мостом')));
      if (item.cli_version && item.cli_version !== item.version) {
        meta.append(el('span', {}, tr('Версия CLI: {0}', item.cli_version)));
      }
      if (meta.childElementCount) details.append(meta);
      if (reasons[item.reason] && item.reason !== 'not_installed') {
        details.append(el('span', { class: 'muted small' }, tr(reasons[item.reason])));
      }
      if (install) details.append(el('span', { class: 'muted small' }, tr('Будет установлен отдельный CLI Claude Code.')));
      if (needsAgy) details.append(el('a', { class: 'small', href: guides.antigravity, target: '_blank',
        rel: 'noopener noreferrer' }, tr('Для чатов в Studio установите Antigravity CLI')));
      const update = el('button', { type: 'button', class: 'btn small',
        'data-software-update': item.id, ...(item.installation ? { 'data-installation': item.installation } : {}),
        'aria-label': install ? tr('Установить {0}', label) : tr('Обновить {0}',
          item.installation && sources[item.source] ? `${label} · ${tr(sources[item.source])}` : label) },
      install ? tr('Установить') : tr('Обновить'));
      update.disabled = busy || !item.can_update;
      update.addEventListener('click', () => load('POST', `/${item.id}/update${item.installation
        ? `?installation=${encodeURIComponent(item.installation)}` : ''}`));
      return el('div', { class: 'code-software-row' },
        el('div', { class: 'code-software-heading' }, el('strong', {}, label),
          guide ? el('a', { class: 'btn small', href: guide, target: '_blank', rel: 'noopener noreferrer',
            'aria-label': tr('Как установить {0}', label) }, tr('Как установить')) : update), details);
    });
    const all = el('button', { type: 'button', class: 'btn small', id: 'code-software-update-all',
      disabled: busy || !items.some((item) => item.can_update && item.source !== 'sdk' && !item.id.startsWith('vscode')) },
    tr('Обновить все агенты'));
    all.addEventListener('click', () => load('POST', '/all/update'));
    host.replaceChildren(el('div', { class: 'code-software-heading' }, el('h3', {}, tr('Программы')),
      agent.software_update_all ? all : null), ...(agent.studio_install ? [studioRow()] : []), ...rows);
    if (states[data.update.state]) {
      const selected = items.find((item) => item.installation && item.installation === data.update.installation);
      const title = data.update.tool === 'all' ? tr('Все агенты') : names[data.update.tool];
      const heading = selected && sources[selected.source] ? `${title} · ${tr(sources[selected.source])}` : title;
      if (data.update.details?.length && !busy) {
        for (const result of data.update.details) {
          const item = items.find((row) => row.installation && row.installation === result.installation);
          const source = sources[result.source];
          const error = result.state === 'error';
          const outcome = tr(error ? failures[result.reason] || states.error : results[result.state]);
          const code = error && Number.isInteger(result.code) ? ` (0x${(result.code >>> 0).toString(16).padStart(8, '0').toUpperCase()})` : '';
          host.append(el('p', { class: error ? 'error small' : 'muted small' },
            [names[result.tool], source && tr(source), item?.version, outcome + code].filter(Boolean).join(' · ')));
        }
      } else {
        host.append(el('p', { class: data.update.state === 'error' ? 'error small' : 'muted small' },
          `${heading || ''} · ${tr(states[data.update.state])}`));
      }
      if (!data.update.details?.length && data.update.results && !busy) {
        for (const [name, result] of Object.entries(data.update.results)) {
          host.append(el('p', { class: result === 'error' ? 'error small' : 'muted small' },
            `${names[name]} · ${tr(states[result])}`));
        }
      }
    }
    if (data.update.state === 'waiting') {
      const cancel = el('button', { type: 'button', class: 'btn small', 'data-software-cancel': '' }, tr('Отменить обновление'));
      cancel.addEventListener('click', () => load('POST', '/cancel'));
      host.append(cancel);
    }
    if (busy || agent.studio_install === 'installing'
      || (agent.studio_install === 'ready' && !agent.studio_verified && !agent.studio_warning)) {
      timer = setTimeout(() => load(), 2000);
    }
  }

  function studioRow() {
    const state = agent.studio_install;
    const action = state === 'ready' || state === 'installing' ? null :
      el('button', { type: 'button', class: 'btn small', id: 'studio-cli-install' }, tr('Установить Studio CLI'));
    const note = el('p', { class: 'muted small' }, tr('Отдельная установка агента и Python'));
    if (state === 'installing') note.textContent = tr('Идёт установка…');
    if (state === 'error') note.textContent = tr('Ошибка установки');
    if (state === 'ready') {
      const verified = agent.studio_verified;
      note.textContent = agent.studio_warning ? tr('Не удалось подключиться к модели через Студию')
        : verified ? tr('Модель {0} · Контекст {1} токенов', verified.model, verified.context.toLocaleString())
          : tr('Проверяю связь с моделью…');
    }
    if (agent.studio_warning || state === 'error') note.className = 'error small';
    action?.addEventListener('click', async () => {
      action.disabled = true;
      const current = agent;
      try {
        const result = await api('POST', '/api/code/agents/' + current.id + '/studio-cli/install');
        if (agent !== current) return;
        current.studio_install = result.state;
        await load();
      } catch (error) {
        action.disabled = false;
        note.textContent = words(error);
      }
    });
    return el('div', { class: 'code-software-row' }, el('div', { class: 'code-software-heading' },
      el('strong', {}, 'Studio CLI'), action), note);
  }

  async function load(method = 'GET', path = '') {
    const target = agent;
    if (!target) return;
    clearTimeout(timer);
    controller?.abort();
    controller = new AbortController();
    const { signal } = controller;
    const mine = ++generation;
    host.querySelectorAll('button').forEach((button) => { button.disabled = true; });
    try {
      const query = path.includes('?') ? '&inventory=1' : '?inventory=1';
      if (target.studio_install && (path.includes('refresh=true') || target.studio_install === 'installing'
          || target.studio_install === 'ready' && !target.studio_verified && !target.studio_warning)) {
        const { items } = await api('GET', '/api/agents', undefined, { signal });
        const updated = items.find(row => row.id === target.id);
        if (mine !== generation || !agent) return;
        target.studio_install = updated?.studio_install;
        target.studio_warning = updated?.studio_warning;
        target.studio_verified = updated?.studio_verified;
        target.studio = updated?.studio;
      }
      const data = await api(method, `/api/code/agents/${target.id}/software${path}${query}`, undefined, { signal });
      if (mine === generation && agent) paint(data);
    } catch (err) {
      if (mine !== generation || signal.aborted || !agent) return;
      if (err.code === 'closed') locked(target.id);
      else {
        host.replaceChildren(el('h3', {}, tr('Программы')), el('p', { class: 'error small' }, words(err)));
        const retry = el('button', { type: 'button', class: 'btn small' }, tr('Повторить'));
        retry.addEventListener('click', () => load('GET', '?refresh=true'));
        host.append(retry);
      }
    }
  }

  return { host, clear, show(target, refresh = false) {
    clear();
    agent = target;
    if (!target.software_versions) {
      host.append(el('p', { class: 'muted small' }, tr('Обновите мост для просмотра версий и обновления программ.')));
      return;
    }
    host.append(el('p', { class: 'muted small' }, tr('Проверяю версии программ…')));
    load('GET', refresh ? '?refresh=true' : '');
  } };
}
