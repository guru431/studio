/* Пароль, PIN и блокировка экрана. */
import { tr } from './i18n.js';
import { api, me } from './api.js';
import { addPasskey, FRESH_SEC, isTouch, passkeyOptions } from './lock.js';
import { button, el, field, words } from './ui.js';
import { sectionPairs } from './sections-meta.js';
import { day, say, status } from './settings-fields.js';

export function passwordBlock() {
  if (me.ldap) return el('section', { class: 'block' }, el('h2', {}, tr("Пароль")),
    el('p', {}, tr("Пароль этой учётной записи меняется в Active Directory")));
  const input = (id, autocomplete) => el('input', { class: 'input', id, type: 'password', autocomplete, maxlength: '1024' });
  const current = input('pw-current', 'current-password');
  const fresh = input('pw-new', 'new-password');
  fresh.placeholder = tr("не короче 8 знаков");       // минимум — до отказа сервера, как в панели
  const repeat = input('pw-repeat', 'new-password');
  const note = status('password-status');
  const save = button(tr("Сменить пароль"), { class: 'btn', id: 'password-save' });
  save.addEventListener('click', async () => {
    if (!current.value) {                    // пустой — не на сервер: попытка пароля не тратится
      say(note, tr("Введите пароль учётки"), 'error');
      current.focus();
      return;
    }
    if (fresh.value !== repeat.value) {
      say(note, tr("Пароли не совпадают"), 'error');
      return;
    }
    save.disabled = true;
    try {
      await api('POST', '/api/me/password', { current: current.value, new: fresh.value });
      current.value = fresh.value = repeat.value = '';
      say(note, tr("Пароль сменён, другие сессии закрыты"), 'ok');
    } catch (err) {
      say(note, words(err), 'error');
    } finally {
      save.disabled = false;
    }
  });
  return el('section', { class: 'block' }, el('h2', {}, tr("Пароль")), el('div', { class: 'grid3' },
    field(tr("Текущий"), current, 'current'), field(tr("Новый"), fresh, 'new'), field(tr("Повтор нового"), repeat, 'repeat')),
  el('div', { class: 'row' }, save, note));
}

const LOCK_SECTIONS = Object.fromEntries(sectionPairs());

/** Пользователь задаёт время в удобных единицах; сервер всегда получает целое число секунд. */
function timeoutField(id, seconds, max) {
  const unit = seconds > 0 && seconds % 3600 === 0 ? 3600 : seconds > 0 && seconds % 60 === 0 ? 60 : 1;
  const amount = el('input', { class: 'input', id, type: 'number', min: '0', step: '1', value: seconds / unit });
  const units = el('select', { class: 'input', id: `${id}-unit`, 'aria-label': tr("Единицы времени") },
    ...[[1, tr("секунд")], [60, tr("минут")], [3600, tr("часов")]].map(([value, text]) => el('option', { value }, text)));
  units.value = String(unit);
  const read = () => Number(amount.value) * Number(units.value);
  return { node: el('div', { class: 'lock-timeout' }, amount, units), read,
    valid: (min = 0) => amount.value !== '' && Number.isInteger(read()) && read() >= min && read() <= max };
}

export function computerPinBlock() {
  const timer = timeoutField('computer-pin-timeout', me.computer_pin_timeout ?? 10800, 604800);
  const note = status('computer-pin-status');
  const save = button(tr("Сохранить таймер компьютера"), { class: 'btn', id: 'computer-pin-save' }, async () => {
    if (!timer.valid(60)) {
      say(note, tr("Укажите время от 1 минуты до 7 дней"), 'error');
      return;
    }
    save.disabled = true;
    try {
      const answer = await api('PATCH', '/api/me', { computer_pin_timeout: timer.read() });
      me.computer_pin_timeout = answer.computer_pin_timeout;
      say(note, tr("Таймер PIN компьютера сохранён"), 'ok');
    } catch (err) {
      say(note, words(err), 'error');
    } finally {
      save.disabled = false;
    }
  });
  return el('section', { class: 'block' }, el('h2', {}, tr("PIN компьютера")),
    el('p', { class: 'muted small' }, tr("Через это время без обращений компьютер снова запросит свой PIN. Настройка действует для всех ваших компьютеров и отдельно от PIN приложения.")),
    field(tr("Запрашивать повторно через"), timer.node, 'computer-pin-period'), el('div', { class: 'row' }, save, note));
}

/* «Блокировка»: всё приложение или выбранные разделы и таймер; изменения включённой защиты и выключение —
 * с паролем учётки. PIN учётки, ключи учётки с «Удалить» и — на
 * телефоне и планшете — «Добавить Face ID / отпечаток»: пароль и «Далее» готовят варианты, и нажатие
 * «Добавить» сразу зовёт navigator.credentials.create (Safari без нажатия Face ID не покажет). Варианты
 * старше FRESH_SEC — снова к паролю и «Далее»: вызов на сервере истекает через 120 с. */
export function lockBlock() {
  const note = status('screen-lock-status');
  const enabled = el('input', { type: 'checkbox', id: 'lock-enabled', checked: !!me.screen_lock });
  const offPassword = el('input', { class: 'input', id: 'lock-off-password', type: 'password',
    autocomplete: 'current-password', maxlength: '1024' });
  const off = button(tr("Выключить"), { class: 'btn', id: 'lock-off' });
  const offBox = el('div', { hidden: true }, field(tr("Пароль учётки — чтобы выключить блокировку"), offPassword, 'lock-off'),
    el('div', { class: 'row' }, off));
  const list = el('ul', { class: 'passkeys', id: 'passkeys' });
  const chosen = me.screen_lock_sections || ['*'];
  const all = el('input', { type: 'radio', name: 'lock-scope', id: 'lock-scope-all', checked: chosen.includes('*') });
  const some = el('input', { type: 'radio', name: 'lock-scope', id: 'lock-scope-sections', checked: !chosen.includes('*') });
  const checks = Object.entries(LOCK_SECTIONS).map(([id, title]) => {
    const input = el('input', { type: 'checkbox', id: `lock-section-${id}`, value: id, checked: chosen.includes(id) });
    return { id, input, node: el('label', { class: 'check' }, input, title) };
  });
  const selection = el('div', { class: 'lock-sections', id: 'lock-sections', hidden: all.checked }, ...checks.map((c) => c.node));
  const timer = timeoutField('lock-timeout', me.screen_lock_timeout ?? 60, 86400);
  const password = el('input', { class: 'input', id: 'lock-policy-password', type: 'password',
    autocomplete: 'current-password', maxlength: '1024' });
  const passwordBox = el('div', { hidden: !me.screen_lock }, field(tr("Пароль учётки — чтобы изменить защиту"), password, 'lock-policy'));
  const save = button(tr("Сохранить защиту приложения"), { class: 'btn', id: 'lock-save' });
  const selected = () => all.checked ? ['*'] : checks.filter((c) => c.input.checked).map((c) => c.id);
  const valid = () => {
    if (!selected().length) {
      say(note, tr("Выберите хотя бы один раздел или всё приложение"), 'error');
      return false;
    }
    if (!timer.valid()) {
      say(note, tr("Укажите время от 0 секунд до 24 часов"), 'error');
      return false;
    }
    return true;
  };
  // пустое поле пароля — не на сервер (как в аварийном выходе): иначе каждое нажатие тратило бы попытку пароля
  const missing = (input) => {
    if (input.value) return false;
    say(note, tr("Введите пароль учётки"), 'error');
    input.focus();
    return true;
  };
  for (const radio of [all, some]) radio.addEventListener('change', () => { selection.hidden = all.checked; });

  async function setLock(body) {
    const answer = await api('POST', '/api/me/screen-lock', body);
    me.screen_lock = answer.screen_lock;
    me.screen_lock_sections = answer.screen_lock_sections || body.sections || me.screen_lock_sections;
    me.screen_lock_timeout = answer.screen_lock_timeout ?? body.timeout ?? me.screen_lock_timeout;
    enabled.checked = answer.screen_lock;
    passwordBox.hidden = !answer.screen_lock;
    document.dispatchEvent(new Event('studio-me'));
  }

  enabled.addEventListener('change', async () => {
    say(note, '');
    if (!enabled.checked) {           // выключение — с паролем: переключатель включён, пока не «Выключить»
      enabled.checked = true;
      offBox.hidden = false;
      offPassword.focus();
      return;
    }
    if (!valid()) {
      enabled.checked = false;
      return;
    }
    try {
      await setLock({ enabled: true, sections: selected(), timeout: timer.read() });
      say(note, tr("Защита приложения включена"), 'ok');
    } catch (err) {
      enabled.checked = false;
      say(note, words(err), 'error');
    }
  });
  save.addEventListener('click', async () => {
    if (!valid() || (!passwordBox.hidden && missing(password))) return;
    save.disabled = true;
    try {
      await setLock({ enabled: enabled.checked, sections: selected(), timeout: timer.read(), password: password.value });
      password.value = '';
      say(note, tr("Настройки защиты приложения сохранены"), 'ok');
    } catch (err) {
      say(note, words(err), 'error');
    } finally {
      save.disabled = false;
    }
  });
  off.addEventListener('click', async () => {
    if (missing(offPassword)) return;
    off.disabled = true;
    try {
      await setLock({ enabled: false, password: offPassword.value });
      offPassword.value = '';
      offBox.hidden = true;
      say(note, tr("Блокировка выключена"), 'ok');
    } catch (err) {
      say(note, words(err), 'error');
    } finally {
      off.disabled = false;
    }
  });

  // PIN учётки (спека 2026-10-28-studio-lock-pin): задать и сменить — с паролем учётки, убрать — без;
  // повтор не совпал — запроса нет. На любом устройстве. Поля PIN — не password (пароль учётки рядом и два поля
  // password менеджер паролей принял бы за смену пароля и предложил бы сохранить PIN): text с точками
  // (-webkit-text-security, app.css), one-time-code — без автозаполнения.
  const pinState = el('span', { id: 'pin-state' });
  const pinSet = button('', { class: 'btn', id: 'pin-set' });
  const pinRemove = button(tr("Убрать PIN"), { class: 'btn', id: 'pin-remove' });
  const pinPassword = el('input', { class: 'input', id: 'pin-password', type: 'password',
    autocomplete: 'current-password', maxlength: '1024' });
  const pinInput = (id) => el('input', { class: 'input', id, type: 'text', inputmode: 'numeric',
    autocomplete: 'one-time-code', maxlength: '8' });
  const pinNew = pinInput('pin-new');
  const pinRepeat = pinInput('pin-repeat');
  const pinSave = button(tr("Сохранить"), { class: 'btn', id: 'pin-save' });
  const pinForm = el('div', { id: 'pin-form', class: 'pin-form', hidden: true }, el('div', { class: 'grid3' },
    field(tr("Пароль учётки"), pinPassword, 'pin-password'), field('PIN', pinNew, 'pin-new'),
    field(tr("Повтор PIN"), pinRepeat, 'pin-repeat')),
  el('p', { class: 'muted small' }, tr("От 4 до 8 цифр. Не совпадающий с кодом телефона")), el('div', { class: 'row' }, pinSave));

  function paintPin() {
    pinState.textContent = me.pin ? tr("PIN задан") : tr("PIN: не задан");
    pinSet.textContent = me.pin ? tr("Сменить PIN") : tr("Задать PIN");
    pinRemove.hidden = !me.pin;
  }

  pinSet.addEventListener('click', () => {
    say(note, '');
    pinForm.hidden = false;
    pinPassword.focus();
  });
  pinSave.addEventListener('click', async () => {
    if (missing(pinPassword)) return;
    if (pinNew.value !== pinRepeat.value) {
      say(note, tr("PIN и повтор не совпадают"), 'error');
      return;
    }
    pinSave.disabled = true;
    try {
      await api('PUT', '/api/me/pin', { password: pinPassword.value, pin: pinNew.value });
      me.pin = true;
      pinPassword.value = pinNew.value = pinRepeat.value = '';
      pinForm.hidden = true;
      paintPin();
      say(note, tr("PIN задан"), 'ok');
    } catch (err) {
      say(note, words(err), 'error');
    } finally {
      pinSave.disabled = false;
    }
  });
  pinRemove.addEventListener('click', async () => {
    pinRemove.disabled = true;
    try {
      await api('DELETE', '/api/me/pin');
      me.pin = false;
      pinPassword.value = pinNew.value = pinRepeat.value = '';
      pinForm.hidden = true;
      paintPin();
      say(note, tr("PIN убран"), 'ok');
    } catch (err) {
      say(note, words(err), 'error');
    } finally {
      pinRemove.disabled = false;
    }
  });
  paintPin();

  async function reload() {
    try {
      const { items } = await api('GET', '/api/passkeys');
      list.replaceChildren(...(items.length ? items.map((k) => {
        const del = button(tr("Удалить"), { class: 'btn btn-sm btn-danger passkey-delete' }, async () => {
          del.disabled = true;
          try {
            await api('DELETE', `/api/passkeys/${k.id}`);
          } catch (err) {
            say(note, words(err), 'error');
          }
          reload();
        });
        return el('li', { class: 'passkey', 'data-id': k.id }, el('b', {}, tr(k.name)), el('span', { class: 'muted small' },
          tr(" добавлен {0} · {1}", day(k.created), k.used ? tr("открывал {0}", day(k.used)) : tr("ещё не открывал"))),
        k.sign_in_host ? el('span', { class: 'muted small' }, tr("Подтверждает вход на {0}", k.sign_in_host)) : null, del);
      }) : [el('li', { class: 'muted small' }, tr("Ключей нет: запертую студию откроет пароль учётки"))]));
    } catch (err) {
      say(note, words(err), 'error');
    }
  }

  function passkeyControls() {
    const touch = isTouch();
    const password = el('input', { class: 'input', id: 'passkey-password', type: 'password',
      autocomplete: 'current-password', maxlength: '1024' });
    const next = button(tr("Далее"), { class: 'btn', id: 'passkey-next' });
    const signIn = el('input', { type: 'checkbox', id: 'passkey-sign-in' });
    const signInField = el('label', { class: 'check', hidden: true }, signIn,
      tr("Разрешить этому ключу подтверждать вход после пароля"));
    const ask = el('div', {}, field(tr("Пароль учётки — чтобы добавить ключ этого устройства"), password, 'passkey'),
      el('div', { class: 'row' }, next));
    const create = button(touch ? tr("Добавить Face ID / отпечаток этого устройства") : tr("Добавить ключ этого устройства"),
      { class: 'btn btn-accent', id: 'passkey-add', hidden: true });
    let options = null;
    let optionsAt = 0;
    let stale = null;
    const restart = () => {
      clearTimeout(stale);
      options = null;
      create.hidden = true;
      signIn.checked = false;
      signInField.hidden = true;
      ask.hidden = false;
    };
    // вызов на сервере живёт 120 с: позже устройство создало бы ключ, который сервер не примет (сирота в «Паролях»)
    const expire = () => {
      restart();
      say(note, tr("Прошло больше полутора минут — введите пароль ещё раз"));
    };
    next.addEventListener('click', async () => {
      if (missing(password)) return;
      next.disabled = true;
      say(note, '');
      try {
        options = await passkeyOptions(password.value);
        signInField.hidden = me.totp !== 'on';
        optionsAt = Date.now();
        clearTimeout(stale);
        stale = setTimeout(expire, FRESH_SEC * 1000);
        password.value = '';
        ask.hidden = true;
        create.hidden = false;
      } catch (err) {
        say(note, words(err), 'error');
      } finally {
        next.disabled = false;
      }
    });
    create.addEventListener('click', async () => {
      if (Date.now() - optionsAt >= FRESH_SEC * 1000) {    // таймер мог не успеть (телефон спал)
        expire();
        return;
      }
      const pending = addPasskey(options, signIn.checked); // create — до первого await (Safari)
      create.disabled = true;
      try {
        await pending;
        restart();
        say(note, tr("Ключ добавлен"), 'ok');
      } catch (err) {
        if (err && err.name === 'NotAllowedError') {
          say(note, tr("Устройство не подтвердило — нажмите ещё раз"), 'error');      // вызов на сервере ещё жив
        } else {
          restart();
          say(note, err && err.name === 'InvalidStateError' ? tr("Ключ этого устройства уже добавлен") : words(err), 'error');
        }
      } finally {
        create.disabled = false;
      }
      reload();
    });
    const controls = el('div', { id: 'passkey-controls', hidden: !touch }, ask, signInField, el('div', { class: 'row' }, create));
    if (!touch) globalThis.PublicKeyCredential?.isUserVerifyingPlatformAuthenticatorAvailable?.()
      .then(available => { controls.hidden = !available; }).catch(() => {});
    return controls;
  }

  reload();
  return el('section', { class: 'block lock-block' }, el('h2', {}, tr("PIN приложения")),
    el('label', { class: 'check' }, enabled, tr("Запрашивать PIN, пароль или ключ устройства")),
    el('div', { class: 'checks' }, el('label', { class: 'check' }, all, tr("Всё приложение")),
      el('label', { class: 'check' }, some, tr("Выбранные разделы"))), selection,
    el('p', { class: 'muted small' }, tr("Защита действует на телефоне и компьютере. Одно отпирание открывает все выбранные разделы.")),
    field(tr("Запрашивать после бездействия"), timer.node, 'lock-period'),
    el('p', { class: 'muted small' }, tr("0 — при каждом возвращении в приложение. Максимум — 24 часа.")),
    passwordBox, el('div', { class: 'row' }, save), offBox,
    el('div', { class: 'row pin-row' }, pinState, pinSet, pinRemove), pinForm, list, passkeyControls(), note);
}
