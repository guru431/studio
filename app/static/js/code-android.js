/* Сведения доступны только после открытия телефона. Названия приложений не сохраняются. */
import { api } from './api.js';
import { el, openDialog, words } from './ui.js';
import { tr } from './i18n.js';
import { phoneScreen } from './code-phone-screen.js';
import { bridgeTerminal } from './code-terminal.js';

export function phoneProject(host, agent, { project, closed, created }) {
  const base = `/api/code/agents/${agent.id}/android`;
  const status = el('p', { role: 'status' });
  const send = el('button', { type: 'button', class: 'btn btn-accent', id: 'phone-project-send' },
    project ? tr('Убрать проект') : tr('Продолжить на телефоне'));
  const title = project ? tr('Убрать проект «{0}»?', project.name) : tr('Новый проект');
  const help = project
    ? tr('На телефоне подтвердите отзыв доступа к папке. Файлы и чаты сохранятся. Вернуть проект можно в настройках моста.')
    : tr('Если в Studio Agent настроен корень с записью, введите имя новой подпапки на телефоне. Иначе выберите папку в Android.');
  const dialog = openDialog(host, { id: 'phone-project', title, lockSection: 'code', cancelText: tr('Закрыть'),
    body: [el('p', { class: 'muted' }, project ? `${agent.name} · ${project.pid.slice(0, 6)}` : agent.name),
      el('p', {}, help), status], actions: [send] });
  let timer;
  dialog.addEventListener('close', () => clearTimeout(timer));
  send.addEventListener('click', async () => {
    send.disabled = true;
    status.textContent = tr('Загрузка…');
    const request_id = crypto.randomUUID().replaceAll('-', '');
    function error(err) {
      if (!dialog.open) return;
      if (err.code === 'closed') { dialog.close(); closed(); return; }
      status.textContent = words(err);
      send.disabled = false;
    }
    function result(reply) {
      if (!dialog.open) return;
      if (reply.waiting) {
        status.textContent = tr('Откройте «Активность» в Studio Agent на телефоне и ответьте на запрос.');
        timer = setTimeout(async () => {
          try { result(await api('GET', base + '/actions/' + request_id)); }
          catch (err) { error(err); }
        }, 1500);
      } else if (reply.status === 'ok' && /^[0-9a-f]{16}$/.test(reply.pid) && (!project || reply.pid === project.pid)) {
        dialog.close();
        created(reply);
      } else {
        status.textContent = tr('Отклонено');
        send.disabled = false;
      }
    }
    try {
      result(await api('POST', base + '/projects/action', project
        ? { request_id, action: 'remove', project: project.pid } : { request_id, action: 'create' }));
    } catch (err) { error(err); }
  });
  return dialog;
}

export function phoneView(host, { locked }) {
  let dialog;
  function show(agent, startScreen = false) {
    dialog?.close();
    const base = `/api/code/agents/${agent.id}/android`;
    const content = el('div', { class: 'phone-details' });
    const status = el('p', { role: 'status', class: 'small' });
    const system = el('button', { type: 'button', class: 'btn' }, tr('Система'));
    const apps = el('button', { type: 'button', class: 'btn' }, tr('Приложения'));
    const screen = el('button', { type: 'button', class: 'btn' }, tr('Экран'));
    const terminal = el('button', { type: 'button', class: 'btn' }, tr('Терминал'));
    const own = dialog = openDialog(host, { id: 'code-phone', title: agent.name, lockSection: 'code',
      cancelText: tr('Закрыть'), body: [el('div', { class: 'row phone-tabs' }, system, apps, agent.desktop ? screen : null,
        agent.bridge_terminal ? terminal : null), status, content] });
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
      for (const button of [system, apps, screen, terminal]) button.setAttribute('aria-pressed', String(button === tab));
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
            : d.screen ? tr('Трансляция включена') : tr('Включите трансляцию на телефоне в Studio Agent.')));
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
    function showScreen() {
      select(screen);
      stopScreen = phoneScreen(agent, content, status, error);
    }
    screen.disabled = !agent.online;
    screen.addEventListener('click', showScreen);
    function showTerminal() {
      select(terminal);
      status.textContent = '';
      stopScreen = bridgeTerminal(agent, content, error);
    }
    terminal.addEventListener('click', showTerminal);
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
    if (startScreen && agent.online && agent.desktop) showScreen();
    else if (startScreen && agent.online && agent.bridge_terminal) showTerminal();
    else readSystem();
  }
  return { show, unmount: () => dialog?.close() };
}
