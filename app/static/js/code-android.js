/* Сведения доступны только после открытия телефона. Названия приложений не сохраняются. */
import { api } from './api.js';
import { el, openDialog, words } from './ui.js';
import { tr } from './i18n.js';
import { phoneScreen } from './code-phone-screen.js';

export function phoneView(host, { locked }) {
  let dialog;
  function show(agent) {
    dialog?.close();
    const base = `/api/code/agents/${agent.id}/android`;
    const content = el('div', { class: 'phone-details' });
    const status = el('p', { role: 'status', class: 'small' });
    const system = el('button', { type: 'button', class: 'btn' }, tr('Система'));
    const apps = el('button', { type: 'button', class: 'btn' }, tr('Приложения'));
    const screen = el('button', { type: 'button', class: 'btn' }, tr('Экран'));
    const own = dialog = openDialog(host, { id: 'code-phone', title: agent.name, lockSection: 'code',
      cancelText: tr('Закрыть'), body: [el('div', { class: 'row phone-tabs' }, system, apps, agent.desktop ? screen : null), status, content] });
    let stopScreen;
    let generation = 0;
    let timer;
    function error(err) {
      if (!own.open) return;
      if (err.code === 'closed') { own.close(); locked(agent.id); }
      else status.textContent = words(err);
    }
    function select(tab) {
      stopScreen?.();
      stopScreen = null;
      clearTimeout(timer);
      timer = null;
      for (const button of [system, apps, screen]) button.setAttribute('aria-pressed', String(button === tab));
      content.replaceChildren();
      status.textContent = tr('Загрузка…');
      return ++generation;
    }
    async function readSystem() {
      const mine = select(system);
      if (!agent.online) { status.textContent = tr('не на связи'); return; }
      try {
        const d = await api('GET', base + '/status');
        if (mine !== generation || !own.open) return;
        status.textContent = d.locked ? tr('Разблокируйте телефон') : tr('на связи');
        const fmt = (n, unit) => Number.isFinite(n) ? n + unit : '—';
        content.append(el('p', {}, [d.model, 'Android ' + (d.android || ''), 'API ' + d.api, 'Studio Agent ' + d.version].filter(Boolean).join(' · ')),
          el('p', {}, tr('Заряд {0} · Свободная память {1} · Сеть {2}', fmt(d.battery_percent, '%'),
            fmt(d.memory_free_mb, ' MB'), d.network || '—')),
          el('p', {}, tr('Права системы · {0}', d.privileges)),
          el('p', {}, d.permissions?.device ? '' : tr('Включите диагностику в Studio Agent на телефоне.')),
          el('p', {}, !agent.desktop ? tr('Экран недоступен в этой версии моста.')
            : d.screen ? tr('Трансляция включена') : tr('Включите трансляцию на телефоне на вкладке «Доступ».')));
      } catch (err) { if (mine === generation) error(err); }
    }
    async function action(item, op) {
      const mine = generation;
      const id = crypto.randomUUID().replaceAll('-', '');
      async function wait(result) {
        timer = null;
        if (mine !== generation || !own.open) return;
        if (!result.waiting) {
          status.textContent = result.status === 'denied' ? tr('Отклонено') : tr('Проверьте результат на телефоне');
          return;
        }
        status.textContent = tr('Ожидает подтверждения на телефоне · {0}', agent.name);
        timer = setTimeout(async () => {
          try { await wait(await api('GET', base + '/actions/' + id)); } catch (err) { error(err); }
        }, 1500);
      }
      try { await wait(await api('POST', base + '/apps/action', { package: item.package, request_id: id, action: op })); }
      catch (err) { error(err); }
    }
    async function readApps() {
      const mine = select(apps);
      const search = el('input', { type: 'search', class: 'input', placeholder: tr('Найти приложение'),
        'aria-label': tr('Найти приложение') });
      const list = el('div', {});
      const items = [];
      function paint() {
        const q = search.value.toLowerCase();
        list.replaceChildren(...items.filter(x => (x.name + ' ' + x.package).toLowerCase().includes(q)).map(item => {
          const line = el('div', {}, el('p', {}, item.name + ' · ' + (item.version || '—')),
            el('div', { class: 'small muted' }, item.package));
          for (const [op, label] of [['launch', tr('Открыть')], ['settings', tr('Настройки')]]) {
            if (!item.actions?.includes(op)) continue;
            const button = el('button', { class: 'btn btn-sm', type: 'button' }, label);
            button.addEventListener('click', () => action(item, op));
            line.append(button);
          }
          return line;
        }));
      }
      search.addEventListener('input', paint);
      content.append(search, list);
      try {
        let cursor = 0;
        do {
          const page = await api('GET', base + '/apps?limit=100&cursor=' + cursor);
          if (!own.open || mine !== generation) return;
          items.push(...page.items);
          if (!Number.isInteger(page.next_cursor) || page.next_cursor <= cursor) break;
          cursor = page.next_cursor;
        } while (cursor < 10000);
        status.textContent = tr('Показаны только приложения, выбранные на телефоне.');
        paint();
      } catch (err) { if (mine === generation) error(err); }
    }
    system.addEventListener('click', readSystem);
    apps.disabled = !agent.online;
    apps.addEventListener('click', readApps);
    screen.addEventListener('click', () => {
      select(screen);
      stopScreen = phoneScreen(agent, content, status, error);
    });
    const refresh = () => {
      if (stopScreen && document.visibilityState !== 'visible') {
        stopScreen();
        stopScreen = null;
      }
      if (document.visibilityState === 'visible' && !timer) {
        if (apps.getAttribute('aria-pressed') === 'true') readApps();
        else readSystem();
      }
    };
    document.addEventListener('visibilitychange', refresh);
    own.addEventListener('close', () => {
      stopScreen?.();
      generation++;
      clearTimeout(timer);
      document.removeEventListener('visibilitychange', refresh);
    });
    readSystem();
  }
  return { show, unmount: () => dialog?.close() };
}
