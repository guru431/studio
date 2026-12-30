/* Только открытое окно владельца. Изображения и право ввода живут до закрытия пульта. */
import { api } from './api.js';
import { el } from './ui.js';
import { tr } from './i18n.js';

export function phoneScreen(agent, content, status, error) {
  const base = '/api/code/agents/' + agent.id + '/desktop/';
  let control, timer, frame, pointer, pending;
  let closed = false, manual = false, fetching = false, sending = false, touch = agent.desktop_touch;
  const image = el('img', { class: 'phone-display', alt: tr('Экран'), draggable: 'false', hidden: true });
  function button(label, run) {
    const b = el('button', { type: 'button', class: 'btn' }, label);
    b.addEventListener('click', run);
    return b;
  }
  const toggle = button(tr('Перехватить'), () => input({ type: manual ? 'release' : 'takeover' }));
  const end = button(tr('Завершить'), stop);
  const text = el('input', { class: 'input', type: 'text', maxlength: 4096, autocomplete: 'off',
    placeholder: tr('Ввести текст'), 'aria-label': tr('Ввести текст') });
  const double = button(tr('Двойное нажатие'), () =>
    double.setAttribute('aria-pressed', String(double.getAttribute('aria-pressed') !== 'true')));
  const controls = el('div', { hidden: true }, el('p', { class: 'small' }, tr('Коснитесь экрана, удерживайте или проведите по нему.')),
    ...[['back', tr('Назад')], ['home', tr('Домой')], ['recents', tr('Недавние приложения')]].map(
      ([type, label]) => button(label, () => input({ type }))), double, text,
    button(tr('Ввести текст'), () => { if (text.value) input({ type: 'text', text: text.value }); }));
  toggle.disabled = true;
  content.append(image, el('div', {}, agent.desktop_touch ? toggle : null, end), controls);

  function stop() {
    if (closed) return;
    closed = true;
    window.removeEventListener('pagehide', stop);
    clearTimeout(timer);
    frame = pointer = pending = null;
    image.removeAttribute('src');
    text.value = '';
    content.replaceChildren();
    status.textContent = '';
    if (control) api('POST', base + 'stop', { control }, { keepalive: true, unlock: false }).catch(() => {});
  }
  function failed(err) {
    if (!closed) { stop(); error(err); }
  }
  function next() {
    clearTimeout(timer);
    if (!closed && !pointer && !sending) timer = setTimeout(poll, 300);
  }
  async function poll() {
    if (closed || pointer || sending || fetching) return;
    fetching = true;
    try {
      if (!control) {
        const d = await api('POST', base + 'start', {});
        if (closed) {
          if (d.control) api('POST', base + 'stop', { control: d.control }, { unlock: false }).catch(() => {});
          return;
        }
        if (d.waiting) {
          status.textContent = tr('Включите трансляцию на телефоне в Studio Agent.');
          timer = setTimeout(poll, 2000);
          return;
        }
        control = d.control;
        touch = touch && d.touch !== false;
      }
      const d = await api('POST', base + 'frame', { control, monitor: 0 });
      if (closed) return;
      const decoded = new Image();
      decoded.src = 'data:image/jpeg;base64,' + d.image;
      await decoded.decode();
      if (closed) return;
      const deferred = pending;
      pending = null;
      const unchanged = image.src === decoded.src && frame?.orientation === d.orientation;
      frame = { frame_id: d.frame_id, orientation: d.orientation };
      if (pointer && unchanged) pointer.seen = frame;
      image.src = decoded.src;
      image.hidden = false;
      toggle.disabled = !touch;
      status.textContent = !touch ? tr('Только просмотр. Для управления включите «Жесты и ввод» на телефоне.')
        : manual ? tr('Управляете вы') : tr('Трансляция включена');
      if (deferred && (unchanged || ['takeover', 'release'].includes(deferred.type))) {
        fetching = false;
        input(deferred);
      } else {
        if (deferred) status.textContent = tr('Кадр изменился. Повторите на новом кадре.');
        next();
      }
    } catch (err) {
      if (!closed && control && err.code === 'conflict') {
        image.hidden = toggle.disabled = true;
        image.removeAttribute('src');
        frame = pointer = pending = null;
        status.textContent = tr('Кадр изменился. Повторите на новом кадре.');
        next();
      } else failed(err);
    }
    finally { fetching = false; }
  }
  async function input(event, seen = frame) {
    if (!seen || sending || closed || pending) return;
    if (frame !== seen) {
      status.textContent = tr('Кадр изменился. Повторите на новом кадре.');
      next();
      return;
    }
    if (fetching) {
      pending = event;
      toggle.disabled = true;
      return;
    }
    sending = toggle.disabled = true;
    clearTimeout(timer);
    try {
      await api('POST', base + 'input', { control, ...seen, events: [event] });
      if (closed) return;
      if (event.type === 'text') text.value = '';
      if (event.type === 'takeover' || event.type === 'release') {
        manual = event.type === 'takeover';
        toggle.textContent = manual ? tr('Вернуть агенту') : tr('Перехватить');
        image.classList.toggle('controlled', manual);
        controls.hidden = !manual;
      }
    } catch (err) {
      if (err.code !== 'conflict') { failed(err); return; }
      status.textContent = tr('Кадр изменился. Повторите на новом кадре.');
    } finally { frame = null; sending = false; }
    poll();
  }
  function point(e) {
    const r = image.getBoundingClientRect();
    const x = (e.clientX - r.left) / r.width, y = (e.clientY - r.top) / r.height;
    return x >= 0 && x <= 1 && y >= 0 && y <= 1 ? { x, y } : null;
  }
  image.addEventListener('contextmenu', e => e.preventDefault());
  image.addEventListener('pointerdown', e => {
    if (!manual || pointer || sending || pending || !frame || !e.isPrimary || e.button !== 0 || !point(e)) return;
    image.setPointerCapture(e.pointerId);
    pointer = { id: e.pointerId, start: point(e), time: e.timeStamp, seen: frame };
    clearTimeout(timer);
  });
  image.addEventListener('pointercancel', () => { pointer = null; next(); });
  image.addEventListener('pointerup', e => {
    if (e.pointerId !== pointer?.id) return;
    const { start, time, seen } = pointer;
    pointer = null;
    const finish = point(e);
    if (!finish) { next(); return; }
    const ms = Math.round(e.timeStamp - time);
    const swipe = Math.hypot(start.x - finish.x, start.y - finish.y) > 0.025;
    const type = ms >= 500 ? 'long_press' : double.getAttribute('aria-pressed') === 'true' ? 'double_tap' : 'tap';
    double.setAttribute('aria-pressed', 'false');
    input(swipe ? { type: 'swipe', ...start, x2: finish.x, y2: finish.y,
      duration_ms: Math.min(2000, Math.max(50, ms)) } : { type, ...start }, seen);
  });
  window.addEventListener('pagehide', stop);
  poll();
  return stop;
}
