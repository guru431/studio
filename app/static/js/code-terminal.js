import { api } from './api.js';
import { tr } from './i18n.js';
import { el, words } from './ui.js';

// Один незавершённый запрос. При потере ответа ввод не повторяем.
export function bridgeTerminal(agent, host, failed) {
  const url = '/api/code/agents/' + agent.id + '/terminal';
  const notice = el('p', { class: 'small', role: 'status' }, agent.platform === 'android'
    ? tr("На телефоне откройте Android → Терминал Termux и разрешите один сеанс.")
    : tr("Включите терминал в studio-agent menu на Linux (пункт 21). Требуется PIN моста."));
  const open = el('button', { type: 'button', class: 'btn btn-accent bridge-open' }, tr("Открыть терминал"));
  const end = el('button', { type: 'button', class: 'btn' }, tr("Отключиться"));
  const area = el('div', { class: 'bridge-terminal', hidden: true, 'aria-live': 'off' });
  const keys = el('div', { class: 'bridge-keys', hidden: true });
  host.append(notice, open, area, keys);
  let term, timer, observer, control, seq, sending, queue, generation = 0;
  const frame = (action, data = '') => ({ action, control, seq, cols: term.cols, rows: term.rows, data });
  function stop(message) {
    generation++;
    clearTimeout(timer);
    observer?.disconnect();
    if (control) api('POST', url, frame('stop'), { keepalive: true, unlock: false }).catch(() => {});
    control = null;
    term?.dispose();
    term = null;
    queue = '';
    area.replaceChildren();
    area.hidden = keys.hidden = true;
    open.hidden = false;
    notice.textContent = message || '';
  }
  function enqueue(bytes) {
    if (bytes.length + queue.length > 65536) { stop(tr('Слишком много ввода. Сеанс закрыт.')); return; }
    queue += bytes;
    if (!sending) { clearTimeout(timer); timer = setTimeout(exchange, 8); }
  }
  async function exchange() {
    if (!term || sending) return;
    const mine = generation;
    sending = true;
    const input = seq ? queue.slice(0, 3072) : '';
    queue = queue.slice(input.length);
    try {
      const reply = await api('POST', url, frame(seq ? 'io' : 'start', btoa(input)), {
        unlock: false, headers: !input && seq ? { 'X-Studio-Passive': '1' } : {},
      });
      if (mine !== generation) return;
      if (reply.seq !== seq || typeof reply.data !== 'string' || reply.data.length > 43692) throw new Error();
      seq++;
      if (reply.done) { control = null; stop(tr("Соединение с терминалом закрыто.")); return; }
      if (reply.data) term.write(Uint8Array.from(atob(reply.data), c => c.charCodeAt(0)));
      sending = false;
      timer = setTimeout(exchange, queue.length || reply.data.length > 5000 ? 0 : reply.data ? 60 : 300);
    } catch (error) {
      if (mine === generation) { stop(words(error)); failed(error); }
    }
  }
  open.addEventListener('click', async () => {
    const mine = ++generation;
    open.hidden = true;
    notice.textContent = tr("Загрузка…");
    try {
      const { Terminal } = await import('../vendor/xterm/xterm.js');
      if (mine !== generation) return;
      queue = '';
      sending = false;
      seq = 0;
      term = new Terminal({ cols: 40, rows: 10, fontSize: 14, scrollback: 1000, theme: { background: '#101114' } });
      notice.textContent = '';
      area.hidden = keys.hidden = false;
      term.open(area);
      function fit() {
        const cell = area.querySelector('.xterm-screen')?.getBoundingClientRect();
        if (!term || !cell?.width || !cell.height) return;
        term.resize(Math.max(20, Math.min(400, Math.floor((area.clientWidth - 24) * term.cols / cell.width))),
          Math.max(4, Math.min(150, Math.floor((area.clientHeight - 8) * term.rows / cell.height))));
      }
      fit();
      observer = new ResizeObserver(fit);
      observer.observe(area);
      term.onData(s => {
        if (s.length > 65536) { stop(tr('Слишком много ввода. Сеанс закрыт.')); return; }
        enqueue(Array.from(new TextEncoder().encode(s), n => String.fromCharCode(n)).join(''));
      });
      term.onBinary(enqueue);
      control = crypto.randomUUID().replaceAll('-', '');
      term.focus();
      exchange();
    } catch (error) { if (mine === generation) stop(words(error)); }
  });
  for (const [label, bytes] of [['Ctrl+C', '\x03'], ['Tab', '\t'], ['Esc', '\x1b'], ['↑', '\x1b[A'], ['↓', '\x1b[B']]) {
    const b = el('button', { type: 'button', class: 'btn' }, label);
    b.addEventListener('click', () => { enqueue(bytes); term?.focus(); });
    keys.append(b);
  }
  keys.append(end);
  const leave = () => stop(tr('Соединение с терминалом закрыто.'));
  end.addEventListener('click', leave);
  window.addEventListener('pagehide', leave);
  return () => { window.removeEventListener('pagehide', leave); stop(); };
}

export function terminalView(host, { locked, switchView }) {
  const title = el('h2', { id: 'code-terminal-title' });
  const content = el('div', { class: 'code-computer-content', 'aria-live': 'polite' });
  const close = el('button', { type: 'button', class: 'btn' }, tr("Закрыть"));
  const dialog = el('dialog', { id: 'code-terminal-dialog', class: 'dialog code-computer-dialog',
    'aria-labelledby': 'code-terminal-title' }, title, content, el('footer', { class: 'actions' }, close));
  let controller = null, stopTerminal = null;
  host.append(dialog);
  function clear() {
    stopTerminal?.();
    stopTerminal = null;
    controller?.abort();
    controller = null;
    content.replaceChildren();
  }
  close.addEventListener('click', () => dialog.close());
  dialog.addEventListener('close', () => { if (!dialog.open) clear(); });
  function conceal() {
    if (dialog.open && (document.hidden || document.documentElement.classList.contains('shrouded'))) {
      clear();
      dialog.close();
    }
  }
  const observer = new MutationObserver(conceal);
  observer.observe(document.documentElement, { attributes: true, attributeFilter: ['class'] });
  document.addEventListener('visibilitychange', conceal);
  async function show(agent) {
    clear();
    title.textContent = tr("Терминал Linux · {0}", agent.name);
    if (!dialog.open) dialog.showModal();
    if (agent.desktop) {
      const screen = el('button', { type: 'button', class: 'btn' }, tr("Экран"));
      screen.addEventListener('click', () => { clear(); dialog.close(); switchView(agent.id, 'desktop'); });
      content.append(screen);
    }
    if (agent.online && agent.bridge_terminal) {
      const area = el('div', {});
      content.append(area);
      stopTerminal = bridgeTerminal(agent, area, error => {
        if (error.code === 'closed') { dialog.close(); locked(agent.id); }
      });
    }
    const links = el('div', {});
    if (agent.bridge_terminal) content.append(el('details', {}, el('summary', {}, tr("SSH и веб-консоль")), links));
    else content.append(links);
    if (!agent.online || !agent.terminal) {
      links.textContent = !agent.online ? tr("Компьютер не на связи. Запустите Studio Agent, чтобы получить адрес терминала.")
        : tr("Обновите Studio Agent на Linux, чтобы открыть терминал.");
      return;
    }
    controller = new AbortController();
    const { signal } = controller;
    links.textContent = tr("Загрузка…");
    try {
      const data = await api('GET', `/api/code/agents/${agent.id}/terminal`, undefined, { signal });
      if (signal.aborted || !dialog.open) return;
      links.replaceChildren();
      if (!data.ssh_uri && !data.web_url) {
        links.textContent = tr("На Linux откройте studio-agent menu и укажите адрес в пункте «SSH и веб-консоль».");
        return;
      }
      if (data.ssh_uri) {
        const command = el('input', { type: 'text', readOnly: true, value: data.ssh_command,
          'aria-label': tr("Команда SSH"), spellcheck: 'false' });
        const copy = el('button', { type: 'button', class: 'btn' }, tr("Скопировать команду SSH"));
        copy.addEventListener('click', async () => {
          try {
            await navigator.clipboard.writeText(command.value);
            copy.textContent = tr("Скопировано");
          } catch {
            command.focus();
            command.select();
            copy.textContent = tr("Скопируйте выделенную команду");
          }
        });
        links.append(command, el('div', { class: 'actions' }, copy,
          el('a', { class: 'btn', href: data.ssh_uri, rel: 'noreferrer' }, tr("Открыть SSH-клиент"))));
      }
      if (data.web_url) links.append(el('code', { class: 'code-terminal-url' }, data.web_url),
        el('a', { class: 'btn', href: data.web_url, target: '_blank',
          rel: 'noopener noreferrer', referrerpolicy: 'no-referrer' }, tr("Открыть веб-консоль")));
      links.append(el('p', { class: 'muted small' },
        tr("Войдите с учётной записью Linux. Если компьютер в частной сети, подключитесь к этой сети или к VPN.")));
    } catch (error) {
      if (signal.aborted || !dialog.open) return;
      if (error.code === 'closed') { dialog.close(); locked(agent.id); }
      else links.textContent = words(error);
    }
  }
  return { show, unmount() {
    clear();
    observer.disconnect();
    document.removeEventListener('visibilitychange', conceal);
    dialog.remove();
  } };
}
