import { tr } from './i18n.js';
/* Экран и ввод живут только в открытом окне. Разрешение меняется исключительно локально в агенте. */
import { api } from './api.js';
import { icon } from './icons.js';
import { el, words } from './ui.js';

const LOCAL = tr("Рабочий стол отключён. Человек за компьютером должен включить его в настройках моста.");
const FRAME_MS = 250;
const button = (id, label) => el('button', { id: `code-desktop-${id}`, type: 'button', class: 'btn' }, label);

export function desktopView(host, { locked, switchView }) {
  let agent = null;
  let generation = 0;
  let request = null;
  let session = null;
  let enabled = false;
  let disposed = false;
  let mode = 'touch';
  let gesture = null;
  let pan = null;
  let pointer = { x: .5, y: .5 };
  let zoom = null;
  let desktopSize = null;
  const title = el('h2', { id: 'code-desktop-title' });
  const terminal = el('button', { type: 'button', class: 'btn', hidden: true }, tr("Терминал"));
  terminal.addEventListener('click', () => {
    const aid = agent.id;
    stop();
    dialog.close();
    switchView(aid, 'terminal');
  });
  const status = el('p', { class: 'code-desktop-status muted', role: 'status' });
  const connect = button('connect', tr("Подключиться"));
  connect.classList.add('btn-accent');
  const refresh = button('refresh', tr("Проверить доступ"));
  const disconnect = button('disconnect', icon('power'));
  disconnect.setAttribute('aria-label', tr("Отключиться"));
  disconnect.title = tr("Отключиться");
  const close = button('close', icon('x'));
  close.setAttribute('aria-label', tr("Закрыть"));
  close.title = tr("Закрыть");
  const monitor = el('select', { id: 'code-desktop-monitor', 'aria-label': tr("Монитор") });
  const resolution = el('select', { id: 'code-desktop-resolution', 'aria-label': tr("Разрешение изображения"),
    title: tr("Максимальная длинная сторона кадра. Разрешение монитора не меняется.") });
  const touchMode = button('touch', 'Touch');
  const mouseMode = button('mouse', tr("Мышь"));
  const modes = el('div', { class: 'code-desktop-modes', role: 'group', 'aria-label': tr("Режим управления") },
    touchMode, mouseMode);
  const zoomOut = button('zoom-out', '−');
  zoomOut.setAttribute('aria-label', tr("Уменьшить масштаб"));
  const zoomReset = button('zoom-reset', '100%');
  zoomReset.title = tr("Установить масштаб 100%");
  const zoomIn = button('zoom-in', '+');
  zoomIn.setAttribute('aria-label', tr("Увеличить масштаб"));
  const fit = button('fit', tr("Вписать"));
  fit.title = tr("Показать весь рабочий стол");
  const scaling = el('div', { class: 'code-desktop-scaling', role: 'group', 'aria-label': tr("Масштаб экрана") },
    zoomOut, zoomReset, zoomIn, fit);
  const toolsToggle = button('tools-toggle', tr("Ввод и буфер"));
  toolsToggle.title = tr("Клавиатура, ввод текста и буфер обмена");
  toolsToggle.setAttribute('aria-expanded', 'false');
  toolsToggle.setAttribute('aria-controls', 'code-desktop-tools');
  const hint = el('p', { class: 'muted small code-desktop-hint', id: 'code-desktop-hint' });
  const screen = el('canvas', { id: 'code-desktop-screen', width: 1, height: 1, tabindex: '0',
    'aria-label': tr("Удалённый экран"), 'aria-describedby': hint.id });
  const cursor = el('span', { class: 'code-desktop-cursor', 'aria-hidden': 'true', hidden: true });
  const stage = el('div', { class: 'code-desktop-stage', hidden: true }, screen, cursor);
  const left = button('left-click', tr("ЛКМ"));
  left.title = tr("Левая кнопка мыши");
  const right = button('right-click', tr("ПКМ"));
  right.title = tr("Правая кнопка мыши");
  const drag = button('drag', tr("Тянуть"));
  drag.title = tr("Удерживать левую кнопку для перетаскивания");
  drag.setAttribute('aria-pressed', 'false');
  const scrollUp = button('scroll-up', '↥');
  scrollUp.setAttribute('aria-label', tr("Прокрутить вверх"));
  const scrollDown = button('scroll-down', '↧');
  scrollDown.setAttribute('aria-label', tr("Прокрутить вниз"));
  const mouseTools = el('div', { class: 'code-desktop-mouse-tools', hidden: true },
    left, right, drag, scrollUp, scrollDown);
  // Сохраняем фокус экрана; pointerdown не отменяем — WebKit потеряет click от касания.
  mouseTools.addEventListener('mousedown', (event) => event.preventDefault());
  const text = el('textarea', { id: 'code-desktop-text', rows: 2, maxlength: 4096,
    autocomplete: 'off', spellcheck: 'false', 'aria-label': tr("Текст для ввода на компьютере"),
    placeholder: tr("Текст, включая русский") });
  const sendText = button('send-text', tr("Ввести текст"));
  const clipboard = el('textarea', { id: 'code-desktop-clipboard', rows: 2, maxlength: 65536,
    autocomplete: 'off', spellcheck: 'false', 'aria-label': tr("Текст буфера обмена"),
    placeholder: tr("Вставьте текст для передачи или получите буфер компьютера") });
  const clipboardSend = button('clipboard-send', tr("Отправить буфер"));
  const clipboardGet = button('clipboard-get', tr("Получить буфер"));
  const keys = el('div', { class: 'code-desktop-keys', 'aria-label': tr("Клавиши и сочетания") });
  const modifierButtons = new Map();
  const tools = el('div', { id: 'code-desktop-tools', class: 'code-desktop-tools', hidden: true },
    hint, keys,
    el('div', { class: 'code-desktop-entry' }, text, sendText),
    el('div', { class: 'code-desktop-clipboard' }, el('label', { for: clipboard.id }, tr("Буфер обмена")),
      clipboard, el('div', { class: 'code-desktop-actions' }, clipboardSend, clipboardGet)),
    el('p', { class: 'muted small' }, tr("Обмен буфером выполняется только этими кнопками. Полученный текст можно выделить и скопировать.")));
  const body = el('div', { class: 'code-desktop-body', hidden: true }, stage);
  const connectActions = el('div', { class: 'code-desktop-actions' }, connect, refresh);
  const toolbar = el('div', { class: 'code-desktop-actions code-desktop-toolbar', hidden: true },
    el('label', { class: 'code-desktop-monitor-label' }, tr("Монитор"), monitor),
    el('label', { class: 'code-desktop-resolution-label' }, tr("Качество"), resolution), modes, scaling, toolsToggle);
  const dialog = el('dialog', { id: 'code-desktop-dialog', class: 'dialog code-desktop-dialog',
    'aria-labelledby': title.id },
    el('div', { class: 'code-desktop-heading' }, title, terminal, disconnect, close), status,
    connectActions, toolbar, body, mouseTools, tools);
  host.append(dialog);

  const background = () => document.hidden || document.documentElement.classList.contains('shrouded');
  const current = (value) => value && session === value && value.generation === generation
    && dialog.open && !disposed && !background();
  const path = (target, suffix = '') => `/api/code/agents/${target.id}/desktop${suffix}`;

  function say(message, error = false) {
    status.textContent = message;
    status.classList.toggle('error', error);
    status.classList.toggle('muted', !error);
  }

  function buttons() {
    const active = !!session;
    dialog.classList.toggle('is-connected', active);
    connectActions.hidden = active;
    toolbar.hidden = !active;
    body.hidden = !active;
    connect.disabled = active || !enabled || !!request || background();
    connect.hidden = active;
    refresh.disabled = active || !!request || !agent?.online || !agent?.desktop;
    refresh.hidden = active;
    disconnect.hidden = !active;
    monitor.disabled = !active;
    monitor.closest('label').hidden = !active;
    resolution.disabled = !active || resolution.options.length <= 1;
    resolution.closest('label').hidden = !active;
    tools.hidden = !active || toolsToggle.getAttribute('aria-expanded') !== 'true';
    for (const control of [...tools.querySelectorAll('button, textarea'), ...mouseTools.querySelectorAll('button')])
      control.disabled = !active;
    mouseTools.hidden = !active || mode !== 'mouse';
  }

  function scaleScreen() {
    if (!desktopSize || stage.hidden) return;
    const fitted = Math.min(body.clientWidth / desktopSize.width, body.clientHeight / desktopSize.height);
    const scale = zoom ?? fitted;
    stage.style.width = `${desktopSize.width * scale}px`;
    stage.style.height = `${desktopSize.height * scale}px`;
    zoomReset.textContent = `${Math.round(scale * 100)}%`;
    zoomReset.setAttribute('aria-label', tr("Масштаб {0}%. Установить 100%", Math.round(scale * 100)));
    fit.setAttribute('aria-pressed', String(zoom === null));
    zoomOut.disabled = scale <= .1;
    zoomIn.disabled = scale >= 3;
    return scale;
  }

  function setZoom(value) {
    releaseHeld();
    zoom = value;
    body.scrollTop = body.scrollLeft = 0;
    scaleScreen();
  }
  zoomOut.addEventListener('click', () => setZoom(Math.max(.1, (scaleScreen() ?? 1) / 1.25)));
  zoomIn.addEventListener('click', () => setZoom(Math.min(3, (scaleScreen() ?? 1) * 1.25)));
  zoomReset.addEventListener('click', () => setZoom(1));
  fit.addEventListener('click', () => setZoom(null));
  toolsToggle.addEventListener('click', () => {
    releaseHeld();
    toolsToggle.setAttribute('aria-expanded', String(tools.hidden));
    buttons();
  });
  const resize = new ResizeObserver(scaleScreen);
  resize.observe(body);

  function clearScreen() {
    pan = null;
    desktopSize = null;
    screen.width = 1;
    screen.height = 1;
    stage.hidden = true;
    for (const control of modifierButtons.values()) control.setAttribute('aria-pressed', 'false');
  }

  // После закрытия отправляется только отпускание и stop со старым токеном, без повторного подключения.
  function stop(message = '', error = false) {
    generation += 1;
    request?.abort();
    request = null;
    const old = session;
    session = null;
    zoom = null;
    toolsToggle.setAttribute('aria-expanded', 'false');
    if (old) {
      clearTimeout(old.frameTimer);
      clearTimeout(old.inputTimer);
      old.abort.abort();
      old.queue.length = 0;
      const events = releases(old);
      const finish = async () => {
        try {
          if (events.length) await api('POST', path(old.agent, '/input'), { control: old.control, events },
            { signal: AbortSignal.timeout(3000) });
        } catch { /* stop на агенте также отпускает весь ввод */ }
        try {
          await api('POST', path(old.agent, '/stop'), { control: old.control },
            { signal: AbortSignal.timeout(3000) });
        } catch { /* потерю соединения закрывает короткий срок сеанса на агенте */ }
      };
      void finish();
    }
    clearScreen();
    text.value = '';             // конец сеанса — набранное и полученный буфер не остаются (смена монитора их бережёт)
    clipboard.value = '';
    buttons();
    if (message) say(message, error);
  }

  function failed(err, target) {
    stop(words(err), true);
    if (err.code === 'closed') {
      dialog.close();
      locked?.(target.id);
    }
  }

  function releases(value) {
    const previous = gesture;
    gesture = null;
    if (previous && screen.hasPointerCapture(previous.id)) screen.releasePointerCapture(previous.id);
    drag.setAttribute('aria-pressed', 'false');
    const events = [...value.keys].map((code) => ({ type: 'key', code, down: false }));
    events.push(...[...value.buttons].map((name) => ({ type: 'button', button: name, down: false })));
    value.keys.clear();
    value.buttons.clear();
    for (const control of modifierButtons.values()) control.setAttribute('aria-pressed', 'false');
    return events;
  }

  function releaseHeld() {
    if (current(session)) enqueue(...releases(session));
  }

  function enqueue(...events) {
    const value = session;
    if (!current(value)) return;
    for (const event of events) {
      if (event.type === 'move' && value.queue.at(-1)?.type === 'move') value.queue[value.queue.length - 1] = event;
      else value.queue.push(event);
    }
    if (value.queue.length > 128) {
      stop(tr("Соединение не успевает передавать ввод. Подключитесь снова."), true);
      return;
    }
    if (!value.inputTimer && !value.sending) value.inputTimer = setTimeout(() => flush(value), 16);
  }

  async function flush(value) {
    value.inputTimer = null;
    if (!current(value) || value.sending || !value.queue.length) return;
    const events = value.queue.splice(0, 32);
    value.sending = true;
    try {
      await api('POST', path(value.agent, '/input'), { control: value.control, events }, { signal: value.abort.signal });
    } catch (err) {
      if (current(value)) failed(err, value.agent);
    } finally {
      value.sending = false;
      if (current(value) && value.queue.length) value.inputTimer = setTimeout(() => flush(value), 0);
    }
  }

  async function frame(value) {
    if (!current(value)) return;
    const selected = Number(monitor.value);
    const edge = Number(resolution.value);
    try {
      const data = await api('POST', path(value.agent, '/frame'),
        { control: value.control, monitor: selected, max_edge: edge }, { signal: value.abort.signal });
      if (!current(value)) return;
      if (!data || !Number.isInteger(data.width) || !Number.isInteger(data.height)
          || !Number.isInteger(data.screen_width) || data.screen_width < 1
          || !Number.isInteger(data.screen_height) || data.screen_height < 1
        || data.width < 1 || data.height < 1 || data.width > 8192 || data.height > 8192
        || typeof data.image !== 'string' || data.image.length > 960000
        || !/^[A-Za-z0-9+/]+={0,2}$/.test(data.image)) throw new Error(tr("Не удалось получить изображение экрана"));
      if (selected === Number(monitor.value) && edge === Number(resolution.value) && data.monitor === selected) {
        const image = new Image();
        image.src = `data:image/jpeg;base64,${data.image}`;
        await image.decode();
        if (!current(value) || selected !== Number(monitor.value) || edge !== Number(resolution.value)) return;
        if (image.naturalWidth !== data.width || image.naturalHeight !== data.height)
          throw new Error(tr("Размер изображения экрана не совпадает"));
        screen.width = data.width;
        screen.height = data.height;
        screen.getContext('2d').drawImage(image, 0, 0);
        desktopSize = { width: data.screen_width, height: data.screen_height };
        stage.hidden = false;
        scaleScreen();
      }
    } catch (err) {
      if (current(value)) failed(err, value.agent);
      return;
    } finally {
      if (current(value)) value.frameTimer = setTimeout(() => frame(value), FRAME_MS);
    }
  }

  async function load() {
    stop();
    enabled = false;
    const target = agent;
    const mine = generation;
    if (!target.online || !target.desktop) {
      say(!target.online ? tr("Компьютер не на связи — включите его и запустите мост.")
        : tr("Обновите мост на компьютере для управления рабочим столом."));
      buttons();
      return;
    }
    request = new AbortController();
    const signal = request.signal;
    say(tr("Проверяю доступ к рабочему столу…"));
    buttons();
    try {
      const data = await api('GET', path(target), undefined, { signal });
      if (mine !== generation || !dialog.open || signal.aborted) return;
      enabled = data.enabled === true;
      resolution.replaceChildren(...data.resolutions.map((edge) => el('option', { value: edge }, `${edge} px`)));
      resolution.value = String(data.resolutions.includes(1600) ? 1600 : data.resolutions[0]);
      say(!enabled ? LOCAL : data.active ? tr("Рабочий стол уже занят другим подключением.")
        : tr("Доступ разрешён на компьютере. Нажмите «Подключиться», чтобы открыть экран."));
      if (data.active) enabled = false;
    } catch (err) {
      if (mine === generation && dialog.open && !signal.aborted) failed(err, target);
    } finally {
      if (mine === generation) { request = null; buttons(); }
    }
  }

  async function start() {
    if (!enabled || request || session || background()) return;
    const target = agent;
    const mine = generation;
    const pending = new AbortController();
    request = pending;
    buttons();
    say(tr("Подключаюсь…"));
    try {
      // Не обрываем start при закрытии: поздно полученный токен сразу закрывается ниже.
      const data = await api('POST', path(target, '/start'), {}, { signal: AbortSignal.timeout(15000) });
      const valid = data && /^[0-9a-f]{32}$/.test(data.control) && Array.isArray(data.monitors)
        && data.monitors.length > 0 && data.monitors.length <= 32
        && data.monitors.every((item) => Number.isInteger(item.id) && Number.isInteger(item.width)
          && Number.isInteger(item.height) && item.width > 0 && item.height > 0)
        && data.monitors.some((item) => item.id === data.monitor);
      if (!valid || mine !== generation || !dialog.open || disposed || background()) {
        if (/^[0-9a-f]{32}$/.test(data?.control)) {
          await api('POST', path(target, '/stop'), { control: data.control }, { signal: AbortSignal.timeout(3000) });
        }
        if (!valid) throw new Error(tr("Мост вернул неверные параметры рабочего стола"));
        return;
      }
      monitor.replaceChildren(...data.monitors.map((item, index) => el('option', { value: item.id },
        `${index + 1}: ${item.width} × ${item.height}${item.primary ? tr(" · основной") : ''}`)));
      monitor.value = String(data.monitor);
      session = { control: data.control, agent: target, generation: mine, abort: new AbortController(),
        queue: [], keys: new Set(), buttons: new Set(), sending: false, frameTimer: null, inputTimer: null };
      setPointer({ x: .5, y: .5 });
      if (mode === 'mouse') enqueue(pointerEvent());
      say(tr("Подключено · уход с экрана завершит сеанс."));
      void frame(session);
    } catch (err) {
      if (mine === generation && dialog.open) failed(err, target);
    } finally {
      if (request === pending) { request = null; buttons(); }
    }
  }

  function position(event) {
    const bounds = screen.getBoundingClientRect();
    const scale = Math.min(bounds.width / screen.width, bounds.height / screen.height);
    const width = screen.width * scale;
    const height = screen.height * scale;
    const x = (event.clientX - bounds.left - (bounds.width - width) / 2) / width;
    const y = (event.clientY - bounds.top - (bounds.height - height) / 2) / height;
    if (!Number.isFinite(x) || !Number.isFinite(y) || x < 0 || y < 0 || x > 1 || y > 1) return null;
    return { type: 'move', monitor: Number(monitor.value), x, y };
  }

  const mouseButton = (event) => ['left', 'middle', 'right'][event.button];
  function setPointer(pos) {
    pointer = { x: Math.max(0, Math.min(1, pos.x)), y: Math.max(0, Math.min(1, pos.y)) };
    cursor.style.left = `${pointer.x * 100}%`;
    cursor.style.top = `${pointer.y * 100}%`;
  }
  const pointerEvent = () => ({ type: 'move', monitor: Number(monitor.value), ...pointer });
  function changeMode(value) {
    releaseHeld();
    mode = value;
    touchMode.setAttribute('aria-pressed', String(mode === 'touch'));
    mouseMode.setAttribute('aria-pressed', String(mode === 'mouse'));
    cursor.hidden = mode !== 'mouse';
    mouseTools.hidden = !session || mode !== 'mouse';
    stage.dataset.mode = mode;
    hint.textContent = mode === 'touch'
      ? tr("Касание — клик в этой точке, движение — перетаскивание. ПКМ — правый клик. Два пальца прокручивают пульт.")
      : tr("Экран как тачпад: двигайте палец, касайтесь для клика. «Тянуть» удерживает ЛКМ; ↥ ↧ прокручивают компьютер. Два пальца прокручивают пульт.");
    if (current(session) && mode === 'mouse') enqueue(pointerEvent());
  }
  touchMode.addEventListener('click', () => changeMode('touch'));
  mouseMode.addEventListener('click', () => changeMode('mouse'));
  screen.addEventListener('pointerdown', (event) => {
    const pos = position(event);
    const name = mouseButton(event);
    if (!current(session) || !pos || !name || gesture || pan || !event.isPrimary) return;
    event.preventDefault();
    screen.focus({ preventScroll: true });
    screen.setPointerCapture(event.pointerId);
    const trackpad = event.pointerType === 'touch' && mode === 'mouse';
    gesture = { id: event.pointerId, trackpad, name, x: event.clientX, y: event.clientY,
      startX: event.clientX, startY: event.clientY, moved: false,
      pending: event.pointerType === 'touch' && !trackpad };
    if (!trackpad) {
      setPointer(pos);
      enqueue(pos);
      // Второй палец может начать прокрутку пульта; до движения/отпускания не кликаем.
      if (!gesture.pending) {
        session.buttons.add(name);
        enqueue({ type: 'button', button: name, down: true });
      }
    }
  });
  screen.addEventListener('pointermove', (event) => {
    if (!current(session) || pan) return;
    if (gesture?.trackpad && gesture.id === event.pointerId) {
      event.preventDefault();
      const bounds = screen.getBoundingClientRect();
      if (Math.hypot(event.clientX - gesture.startX, event.clientY - gesture.startY) > 6) gesture.moved = true;
      setPointer({ x: pointer.x + (event.clientX - gesture.x) / bounds.width,
        y: pointer.y + (event.clientY - gesture.y) / bounds.height });
      gesture.x = event.clientX;
      gesture.y = event.clientY;
      enqueue(pointerEvent());
      return;
    }
    if (event.pointerType === 'touch' && (!gesture || gesture.id !== event.pointerId)) return;
    if (gesture?.pending && Math.hypot(event.clientX - gesture.startX, event.clientY - gesture.startY) > 6) {
      gesture.pending = false;
      session.buttons.add(gesture.name);
      enqueue({ type: 'button', button: gesture.name, down: true });
    }
    const pos = position(event);
    if (pos) { event.preventDefault(); setPointer(pos); enqueue(pos); }
  });
  screen.addEventListener('pointerup', (event) => {
    if (!current(session) || gesture?.id !== event.pointerId) return;
    event.preventDefault();
    const previous = gesture;
    gesture = null;
    if (previous.trackpad) {
      if (!previous.moved && !session.buttons.has('left')) clickPointer('left');
    } else {
      const pos = position(event);
      if (pos) setPointer(pos);
      if (previous.pending) clickPointer(previous.name);
      else {
        session.buttons.delete(previous.name);
        enqueue(...(pos ? [pos] : []), { type: 'button', button: previous.name, down: false });
      }
    }
    if (screen.hasPointerCapture(event.pointerId)) screen.releasePointerCapture(event.pointerId);
  });
  screen.addEventListener('pointercancel', releaseHeld);
  screen.addEventListener('touchstart', (event) => {
    if (!current(session) || event.touches.length < 2) return;
    releaseHeld();
    pan = { x: (event.touches[0].clientX + event.touches[1].clientX) / 2,
      y: (event.touches[0].clientY + event.touches[1].clientY) / 2 };
  }, { passive: true });
  screen.addEventListener('touchmove', (event) => {
    if (!current(session) || !pan || event.touches.length < 2) return;
    event.preventDefault();
    const x = (event.touches[0].clientX + event.touches[1].clientX) / 2;
    const y = (event.touches[0].clientY + event.touches[1].clientY) / 2;
    body.scrollLeft += pan.x - x;
    body.scrollTop += pan.y - y;
    pan.x = x;
    pan.y = y;
  }, { passive: false });
  for (const type of ['touchend', 'touchcancel']) screen.addEventListener(type, (event) => {
    if (!event.touches.length) pan = null;
  });
  screen.addEventListener('lostpointercapture', (event) => {
    if (gesture?.id === event.pointerId) releaseHeld();
  });
  screen.addEventListener('contextmenu', (event) => { if (current(session)) event.preventDefault(); });
  screen.addEventListener('wheel', (event) => {
    if (!current(session)) return;
    event.preventDefault();
    const factor = event.deltaMode === 1 ? 40 : event.deltaMode === 2 ? screen.clientHeight : 1;
    const bounded = (value) => Math.max(-1200, Math.min(1200, Math.round(value * factor)));
    enqueue({ type: 'wheel', dx: bounded(event.deltaX), dy: bounded(event.deltaY) });
  }, { passive: false });
  screen.addEventListener('blur', (event) => {
    if (!mouseTools.contains(event.relatedTarget)) releaseHeld();
  });

  function key(code, down) {
    if (!current(session) || !/^[A-Za-z][A-Za-z0-9]{0,31}$/.test(code)) return;
    if (down) session.keys.add(code);
    else session.keys.delete(code);
    modifierButtons.get(code)?.setAttribute('aria-pressed', String(down));
    enqueue({ type: 'key', code, down });
  }
  for (const type of ['keydown', 'keyup']) screen.addEventListener(type, (event) => {
    if (!current(session) || event.isComposing) return;
    event.preventDefault();
    event.stopPropagation();
    key(event.code, type === 'keydown');
  });
  dialog.addEventListener('cancel', (event) => { if (document.activeElement === screen && session) event.preventDefault(); });
  for (const [label, code] of [['Ctrl', 'ControlLeft'], ['Alt', 'AltLeft'], ['Win', 'MetaLeft'], ['Shift', 'ShiftLeft']]) {
    const control = el('button', { type: 'button', class: 'btn', 'aria-pressed': 'false' }, label);
    control.addEventListener('click', () => { if (current(session)) key(code, !session.keys.has(code)); });
    modifierButtons.set(code, control);
    keys.append(control);
  }
  for (const [label, code] of [['Tab', 'Tab'], ['Enter', 'Enter'], ['Esc', 'Escape'], ['⌫', 'Backspace'],
    ['Del', 'Delete'], ['←', 'ArrowLeft'], ['↑', 'ArrowUp'], ['↓', 'ArrowDown'], ['→', 'ArrowRight']]) {
    const control = el('button', { type: 'button', class: 'btn', 'aria-label': code }, label);
    control.addEventListener('click', () => { key(code, true); key(code, false); releaseHeld(); });
    keys.append(control);
  }
  function clickPointer(name) {
    if (current(session) && session.buttons.size) releaseHeld();
    enqueue(pointerEvent(), { type: 'button', button: name, down: true },
      { type: 'button', button: name, down: false });
  }
  left.addEventListener('click', () => clickPointer('left'));
  right.addEventListener('click', () => clickPointer('right'));
  const touchRight = button('touch-right-click', tr("ПКМ"));
  touchRight.title = tr("Правая кнопка мыши");
  touchRight.addEventListener('click', () => clickPointer('right'));
  keys.append(touchRight);
  drag.addEventListener('click', () => {
    if (!current(session)) return;
    const down = !session.buttons.has('left');
    if (down) session.buttons.add('left');
    else session.buttons.delete('left');
    drag.setAttribute('aria-pressed', String(down));
    enqueue(pointerEvent(), { type: 'button', button: 'left', down });
  });
  for (const [control, dy] of [[scrollUp, -120], [scrollDown, 120]])
    control.addEventListener('click', () => enqueue({ type: 'wheel', dx: 0, dy }));
  monitor.addEventListener('change', () => {
    setZoom(null); clearScreen(); setPointer({ x: .5, y: .5 });
    if (mode === 'mouse') enqueue(pointerEvent());
  });
  resolution.addEventListener('change', releaseHeld);
  sendText.addEventListener('click', () => {
    if (!current(session) || !text.value) return;
    releaseHeld();
    enqueue({ type: 'text', text: text.value.slice(0, 4096) });
    text.value = '';
  });

  async function exchange(read) {
    const value = session;
    if (!current(value)) return;
    clipboardGet.disabled = true;
    clipboardSend.disabled = true;
    try {
      const data = await api('POST', path(value.agent, '/clipboard'),
        { control: value.control, text: read ? null : clipboard.value.slice(0, 65536) }, { signal: value.abort.signal });
      if (!current(value)) return;
      if (read) {
        if (!data || typeof data.text !== 'string' || data.text.length > 65536) throw new Error(tr("Не удалось получить буфер"));
        clipboard.value = data.text;
        say(tr("Буфер компьютера получен. Выделите и скопируйте текст в поле."));
      } else say(tr("Текст передан в буфер компьютера."));
    } catch (err) {
      if (current(value)) failed(err, value.agent);
    } finally {
      if (current(value)) { clipboardGet.disabled = false; clipboardSend.disabled = false; }
    }
  }
  clipboardGet.addEventListener('click', () => exchange(true));
  clipboardSend.addEventListener('click', () => exchange(false));
  connect.addEventListener('click', start);
  refresh.addEventListener('click', load);
  disconnect.addEventListener('click', () => stop(tr("Соединение закрыто. Для нового сеанса нажмите «Подключиться».")));
  close.addEventListener('click', () => { stop(); dialog.close(); });
  dialog.addEventListener('close', () => { if (!dialog.open) stop(); });
  const hidden = () => {
    if (background() && dialog.open) stop(tr("Управление остановлено при уходе с экрана. Подключитесь снова."));
    else if (dialog.open) buttons();
  };
  const leave = () => { if (dialog.open) stop(tr("Соединение закрыто.")); };
  const observer = new MutationObserver(hidden);
  observer.observe(document.documentElement, { attributes: true, attributeFilter: ['class'] });
  document.addEventListener('visibilitychange', hidden);
  window.addEventListener('pagehide', leave);
  window.addEventListener('blur', releaseHeld);
  changeMode(mode);
  buttons();
  return {
    show(value) {
      stop();
      agent = value;
      terminal.hidden = value.platform !== 'linux';
      modifierButtons.get('MetaLeft').textContent = ({ darwin: '⌘ Cmd', linux: 'Super' })[value.platform] || 'Win';
      modifierButtons.get('AltLeft').textContent = value.platform === 'darwin' ? '⌥ Option' : 'Alt';
      title.textContent = tr("{0} · рабочий стол", value.name);
      if (!dialog.open) dialog.showModal();
      void load();
    },
    unmount() {
      disposed = true;
      stop();
      resize.disconnect();
      observer.disconnect();
      document.removeEventListener('visibilitychange', hidden);
      window.removeEventListener('pagehide', leave);
      window.removeEventListener('blur', releaseHeld);
      dialog.remove();
    },
  };
}
