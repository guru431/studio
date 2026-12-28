import { tr } from './i18n.js';
/* Меню сообщения ленты (спека 2026-11-25-studio-skills-status-local-models, п. 38): правая кнопка мыши, клавиша меню,
 * долгое нажатие на сенсоре — «Копировать», «Цитировать» и по пункту на каждую видимую включённую кнопку действий
 * сообщения (`.msg-actions`, `.code-msg-actions`, кроме `.msg-copy`): пункт нажимает её.
 * actions(узел) добавляет пункты { label, onSelect, attrs, valid } без отдельной кнопки в ленте.
 * При выборе valid() проверяет актуальность действия, по умолчанию нужен исходный узел в документе.
 *
 * messageMenu(scroller, { message, text, quote, said }) → { unmount() }: message — селектор узла сообщения; text(узел)
 * — его текст для «Копировать» и «Цитировать» (выделение внутри этого сообщения — важнее); quote(text) — чип цитаты
 * (null — без «Цитировать»); said(слова) — итог копирования (без него — своя область `role=status`). Escape и Tab
 * в меню возвращают фокус туда, где он был внутри сообщения, иначе на само сообщение. На ссылке, картинке, видео,
 * звуке и в полях ввода, а также с Shift — меню браузера. Где `contextmenu` долгим нажатием нет (iOS) — касание без сдвига больше MOVE_PX
 * дольше LONG_PRESS_MS; меню открывается по отпусканию пальца: иначе отпускание закрыло бы popover сразу. Сенсорный
 * `contextmenu` не отменяется (это выделение слова браузером): долгое нажатие, оставившее выделение, меню не
 * открывает — работает «Цитировать» у выделения (quote.js). */
import { menuItem, popupMenu, rootZoom } from './menu.js';
import { button, el } from './ui.js';
import { icon } from './icons.js';
import { dateTime } from './time.js';

export const LONG_PRESS_MS = 550;
const SELECT_WAIT_MS = 60;
const MOVE_PX = 10;
const NATIVE = 'a[href], img, video, audio, input, textarea';
const ACTIONS = ':is(.msg-actions, .code-msg-actions) button';

export function messageTime(stamp) {
  const cls = 'msg-time muted small';
  if (!Number.isFinite(stamp) || Math.abs(stamp) > 8.64e12) {
    const missing = tr("Дата и время неизвестны");
    return el('span', { class: cls, title: missing, 'aria-label': missing }, '—');
  }
  const date = new Date(stamp * 1000);
  return el('time', { class: cls, datetime: date.toISOString() },
    dateTime(stamp, { dateStyle: 'short', timeStyle: 'short', hourCycle: 'h23' }));
}

export function userMessageActions(copy, { time, edit, remove, disabled = false, reason = '' }) {
  const action = (name, label, cls, run) => run ? button(icon(name), {
    class: `icon-btn ${cls}`, 'aria-label': label, title: reason || label, disabled,
  }, run) : null;
  return el('div', { class: 'msg-actions msg-user-actions' }, messageTime(time), copy,
    action('pencil', tr("Изменить"), 'msg-edit', edit),
    action('trash', tr("Удалить"), 'msg-delete-turn', remove));
}

export function messageMenu(scroller, { message, text, quote = null, said = null, print = null, tools = null, actions = null }) {
  const anchor = el('button', { type: 'button', class: 'msg-menu-anchor', tabindex: '-1',
    'aria-label': tr("Действия сообщения") });
  const menu = el('div', { id: 'msg-menu', class: 'msg-menu', 'aria-label': tr("Действия сообщения") });
  const status = el('span', { class: 'sr', role: 'status', 'aria-live': 'polite' });
  const say = said || ((words) => { status.textContent = words; });
  let target = null;
  let opener = null;               // фокус до меню: Escape и Tab возвращают его (или само сообщение), не якорь
  const picked = () => {
    const sel = document.getSelection();
    if (!sel || sel.isCollapsed || !sel.rangeCount) return '';
    const range = sel.getRangeAt(0);
    return target?.contains(range.commonAncestorContainer) ? sel.toString().trim() : '';
  };
  const popup = popupMenu(anchor, menu, { fill: (close) => {
    const node = target;
    const selection = picked();
    const words = selection || String(text(node) ?? '').trim();
    const copy = !selection && node.querySelector(':scope > .msg-actions .msg-copy[data-attachments]');
    const items = [];
    if (words || copy) {
      items.push(menuItem(tr("Копировать"), { onSelect: async () => {
        close(true);
        if (copy) { copy.click(); return; }
        try {
          await navigator.clipboard.writeText(words);
          say(tr("Скопировано"));
        } catch {
          say(tr("Не вышло"));
        }
      } }));
    }
    if (words) {
      if (quote) items.push(menuItem(tr("Цитировать"), { onSelect: () => { close(false); quote(words); } }));
      if (print) items.push(menuItem(tr("Печать"), { onSelect: () => { close(false); print(words); } }));
      if (tools) items.push(menuItem(tr("Встроенные инструменты"), { onSelect: () => { close(false); tools(words); } }));
    }
    for (const button of node.querySelectorAll(ACTIONS)) {
      if (button.matches('.msg-copy') || button.disabled || button.hidden || button.closest(message) !== node) continue;
      if (button.checkVisibility && !button.checkVisibility()) continue;
      const label = button.textContent.trim() || button.getAttribute('aria-label') || '';
      if (label) items.push(menuItem(label, { onSelect: () => { close(false); button.click(); } }));
    }
    for (const { label, onSelect, attrs, valid = () => node.isConnected } of actions?.(node) || []) {
      items.push(menuItem(label, { attrs, onSelect: () => { close(false); if (valid()) onSelect(); } }));
    }
    return [items, items];
  } });
  document.body.append(anchor, menu, status);
  anchor.addEventListener('focus', () => {
    const back = opener?.isConnected && target?.contains(opener) ? opener : target;
    if (!back?.isConnected) return;
    if (back === target && !back.hasAttribute('tabindex')) back.setAttribute('tabindex', '-1');
    back.focus({ preventScroll: true });
  });

  const show = (node, x, y) => {
    target = node;
    opener = document.activeElement;
    const box = node.getBoundingClientRect();
    if (!x && !y) { x = box.left + 16; y = box.top + 16; }          // клавиша меню: у начала сообщения
    const zoom = rootZoom();
    anchor.style.left = `${Math.max(0, Math.min(x, innerWidth - 1)) / zoom}px`;
    anchor.style.top = `${Math.max(0, Math.min(y, innerHeight - 1)) / zoom}px`;
    popup.close();
    popup.open();
  };
  const own = (event) => {
    const node = event.target instanceof Element ? event.target.closest(message) : null;
    if (!node || !scroller.contains(node) || event.shiftKey || event.target.closest(NATIVE)) return null;
    return node;
  };

  let press = null;                // { node, x, y, timer, long, native }
  const drop = () => { if (press) clearTimeout(press.timer); press = null; };
  const selected = () => {
    const sel = document.getSelection();
    return !!sel && !sel.isCollapsed && sel.toString().trim() !== '';
  };
  let release = null;
  const onContext = (event) => {
    release?.abort();
    const node = own(event);
    if (!node) return;
    // сенсор: долгое нажатие Android выделяет слово действием contextmenu — его не отменять, меню — по отпусканию
    // пальца и только без выделения (с выделением — кнопка «Цитировать» у него)
    if (press) { press.long = true; press.native = true; return; }
    if (event.pointerType === 'touch') return;
    event.preventDefault();
    const { clientX, clientY } = event;
    if (!(event.buttons & 2)) { show(node, clientX, clientY); return; }
    // В WebKit contextmenu приходит с зажатой правой кнопкой. Её отпускание закроет уже открытый popover.
    const wait = release = new AbortController();
    const options = { capture: true, signal: wait.signal };
    window.addEventListener('pointerup', e => {
      wait.abort();
      if (e.button === 2 && node.isConnected) show(node, clientX, clientY);
    }, options);
    for (const type of ['pointercancel', 'pointerdown', 'blur']) {
      window.addEventListener(type, () => wait.abort(), options);
    }
  };
  const onStart = (event) => {
    drop();
    if (event.touches.length !== 1) return;
    const node = own(event);
    if (!node) return;
    const { clientX: x, clientY: y } = event.touches[0];
    press = { node, x, y, long: false, native: false,
      timer: setTimeout(() => { if (press) press.long = true; }, LONG_PRESS_MS) };
  };
  const onMove = (event) => {
    const t = event.touches[0];
    if (press && t && Math.hypot(t.clientX - press.x, t.clientY - press.y) > MOVE_PX) drop();
  };
  const onEnd = (event) => {
    const done = press;
    drop();
    if (!done?.long || selected()) return;         // выделил браузер (Android, iOS) — его выделение и «Цитировать»
    if (event.cancelable) event.preventDefault();  // без щелчка после долгого нажатия
    const open = () => { if (!selected() && done.node.isConnected) show(done.node, done.x, done.y); };
    if (done.native) setTimeout(open, SELECT_WAIT_MS);   // выделение браузера могло ещё не встать
    else open();
  };
  scroller.addEventListener('contextmenu', onContext);
  scroller.addEventListener('touchstart', onStart, { passive: true });
  scroller.addEventListener('touchmove', onMove, { passive: true });
  scroller.addEventListener('touchend', onEnd);
  scroller.addEventListener('touchcancel', onEnd);   // Android мог отменить касание, отдав его contextmenu
  return {
    unmount() {
      release?.abort();
      drop();
      scroller.removeEventListener('contextmenu', onContext);
      scroller.removeEventListener('touchstart', onStart);
      scroller.removeEventListener('touchmove', onMove);
      scroller.removeEventListener('touchend', onEnd);
      scroller.removeEventListener('touchcancel', onEnd);
      popup.unmount();
      anchor.remove();
      status.remove();
    },
  };
}
