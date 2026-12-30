import { locale, message, tr } from './i18n.js';
/* Администрирование (#/admin): учётки и доступ, подключения, настройки чата и хранилище. */
import { api, loadMe, me } from './api.js';
import { accessPicker, chatMcpBlock } from './mcp-settings.js';
import { knowledgeAdminBlock } from './knowledge.js';
import { ldapSettings } from './ldap-settings.js';
import { icon } from './icons.js';
import { menuItem, popupMenu } from './menu.js';
import { roleDefaultsBlock } from './roles.js';
import { skillDefaultsBlock } from './skills.js';
import { NAMES } from './sections-meta.js';
import { dateTime } from './time.js';
import { momentText, queueText, settingsView, sizeText } from './settings.js';
import { smtpDeliveryText } from './smtp-settings.js';
import { button, el, field, openDialog, showError, words } from './ui.js';

const COLUMNS = [['account', tr("Учётная запись")], ['activity', tr("Активность")],
  ['groups', tr("Группы")], ['connections', tr("Подключения")]];
const USER_ERRORS = { login: 'login', taken: 'login', name: 'name', short: 'password' };
const ACTIVITY_POLL_MS = 15000;
let stopActivity = null;

function activityCell(user) {
  const stamp = user.last_activity;
  const activity = user.online ? 'online' : user.disabled || stamp === null ? 'unknown'
    : user.recently_active ? 'recent' : 'inactive';
  const label = { online: tr("Сейчас в Studio"), recent: tr("Менее часа назад"), inactive: tr("Более часа назад"),
    unknown: user.disabled ? tr("Отключён") : tr("Нет данных об активности") };
  const last = Number.isFinite(stamp) ? el('time', { datetime: new Date(stamp * 1000).toISOString() },
    dateTime(stamp, { dateStyle: 'short', timeStyle: 'short' })) : null;
  return el('div', { class: 'user-activity' },
    el('span', { class: 'user-activity-state', 'data-activity': activity }, label[activity]),
    user.activity === 'working' ? el('span', { class: 'muted small' }, tr("Активные задания")) : null, last);
}

function usersBlock(host) {
  const tbody = el('tbody');
  const controller = new AbortController();
  const { signal } = controller;
  let version = 0, polling = false, usersLoaded = false;
  let ldapConfigured = false;
  let sortKey, sortDirection = 1;
  const collator = new Intl.Collator(locale(), { numeric: true, sensitivity: 'base' });
  const search = el('input', { class: 'input admin-user-search', type: 'search',
    'aria-label': tr("Поиск по пользователям"), placeholder: tr("Поиск по пользователям") });
  const empty = el('p', { class: 'muted small admin-users-empty', 'aria-live': 'polite', hidden: true });
  const note = el('p', { class: 'status error', id: 'admin-status', 'aria-live': 'polite' });
  const table = el('table', { class: 'users', id: 'users' },
    el('thead', {}, el('tr', {}, ...COLUMNS.map(([key, title]) => columnHeader(key, title)),
      el('th', { scope: 'col' }, el('span', { class: 'sr' }, tr("Действия"))))), tbody);

  function columnHeader(key, title) {
    if (key !== 'account' && key !== 'activity') return el('th', { scope: 'col' }, title);
    const control = button(title, { class: 'user-sort', 'data-sort': key }, () => {
      sortDirection = sortKey === key ? -sortDirection : key === 'activity' ? -1 : 1;
      sortKey = key;
      table.querySelector('[aria-sort]')?.removeAttribute('aria-sort');
      header.setAttribute('aria-sort', sortDirection === 1 ? 'ascending' : 'descending');
      sortUsers();
    });
    control.append(el('span', { class: 'user-sort-arrow', 'aria-hidden': 'true' }));
    const header = el('th', { scope: 'col' }, control);
    return header;
  }

  function sortUsers() {
    if (!sortKey) return;
    const rows = [...tbody.rows].sort((a, b) => {
      const byName = collator.compare(a.dataset.name, b.dataset.name) || collator.compare(a.dataset.login, b.dataset.login);
      if (sortKey === 'account') return sortDirection * byName;
      const first = a.dataset.lastActivity, second = b.dataset.lastActivity;
      if (first === '' || second === '') return Number(first === '') - Number(second === '') || byName;
      return sortDirection * (Number(first) - Number(second)) || byName;
    });
    const focused = document.activeElement;
    let next = tbody.firstElementChild;
    for (const row of rows) {
      if (row === next) next = next.nextElementSibling;
      else tbody.insertBefore(row, next);
    }
    if (focused !== document.activeElement && tbody.contains(focused)) focused.focus({ preventScroll: true });
  }

  const searchKey = value => value.toLowerCase().normalize('NFD').replace(/\p{M}/gu, '');

  function filterUsers() {
    const query = searchKey(search.value.trim());
    let visible = 0;
    for (const row of tbody.rows) {
      row.hidden = !row.dataset.search.includes(query);
      if (!row.hidden) visible++;
    }
    empty.hidden = visible > 0;
    empty.textContent = visible ? '' : tr("Пользователи не найдены");
  }
  search.addEventListener('input', filterUsers);

  async function reload(unlock = true) {
    const mine = ++version;
    try {
      const { items, ldap_configured } = await api('GET', '/api/admin/users', undefined, { signal, unlock });
      if (mine !== version || signal.aborted) return;
      if (!usersLoaded) note.textContent = '';
      usersLoaded = true;
      ldapConfigured = ldap_configured;
      tbody.replaceChildren(...items.map(row));
      sortUsers();
      filterUsers();
    } catch (err) {
      if (!signal.aborted && mine === version) fail(words(err));
    }
  }

  async function refreshActivity() {
    if (polling || document.visibilityState !== 'visible') return;
    polling = true;
    const mine = version;
    try {
      if (!usersLoaded) { await reload(false); return; }
      const { items } = await api('GET', '/api/admin/users', undefined, { signal, unlock: false });
      if (mine !== version || signal.aborted) return;
      const users = new Map(items.map(user => [String(user.id), user]));
      for (const row of tbody.rows) {
        const user = users.get(row.dataset.userId);
        if (!user) continue;
        row.dataset.lastActivity = user.last_activity ?? '';
        row.querySelector('[data-col="activity"]').replaceChildren(activityCell(user));
      }
      if (sortKey === 'activity') sortUsers();
    } catch {
      // The next poll can recover from a temporary loss of connection.
    } finally {
      polling = false;
    }
  }
  const timer = setInterval(refreshActivity, ACTIVITY_POLL_MS);
  document.addEventListener('visibilitychange', refreshActivity, { signal });

  function fail(text) {
    note.className = 'status error';
    note.textContent = text;
  }

  async function act(promise) {
    note.textContent = '';
    try {
      await promise;
    } catch (err) {
      fail(words(err));
    }
    await reload();
  }

  function edit(user) {
    const login = el('input', { class: 'input', name: 'login', maxlength: '32', autocomplete: 'off',
      autocapitalize: 'none', spellcheck: 'false', value: user.login });
    const name = el('input', { class: 'input', name: 'name', maxlength: '64', autocomplete: 'off', value: user.name });
    const self = user.id === me.id;
    // себя разжаловать нельзя (сервер ответил бы 409), как и отключить
    const admin = el('input', { type: 'checkbox', id: 'user-edit-admin', name: 'is_admin', checked: user.is_admin, disabled: self });
    const save = button(tr("Сохранить"), { class: 'btn btn-accent', id: 'user-edit-save' });
    const form = el('div', {}, field(tr("Логин"), login, 'login'), field(tr("Имя"), name, 'name'),
      el('label', { class: 'check', title: self ? tr("себя разжаловать нельзя") : null }, admin, tr("Администратор")),
      el('p', { class: 'error', 'data-for': 'form', 'aria-live': 'polite' }));
    const dialog = openDialog(host, { id: 'user-edit-dialog', title: tr("Изменить: {0}", user.login), body: [form], actions: [save] });
    login.focus();
    save.addEventListener('click', async () => {
      save.disabled = true;
      try {
        await api('PATCH', `/api/admin/users/${user.id}`, { login: login.value.trim(), name: name.value.trim(),
          ...(admin.checked !== user.is_admin ? { is_admin: admin.checked } : {}) });
        dialog.close();
        if (user.id === me.id) location.reload();         // меню аватара берёт логин из /api/me
        else {
          await reload();
          tbody.querySelector(`[data-user-id="${user.id}"] .user-edit`)?.focus({ preventScroll: true });
        }
      } catch (err) {
        showError(form, err, USER_ERRORS, 'form');
      } finally {
        save.disabled = false;
      }
    });
  }

  function resetPassword(user) {
    const password = el('input', { class: 'input', name: 'password', type: 'password', maxlength: '1024',
      autocomplete: 'new-password', placeholder: tr("не короче 8 знаков") });
    const save = button(tr("Сменить"), { class: 'btn btn-accent', id: 'reset-save' });
    const form = el('div', {}, el('p', { class: 'muted small' }, tr("Все сессии пользователя закроются.")),
      field(tr("Новый пароль"), password, 'password'));
    const dialog = openDialog(host, { id: 'reset-dialog', title: tr("Пароль: {0}", user.login), body: [form], actions: [save] });
    password.focus();
    save.addEventListener('click', async () => {
      save.disabled = true;
      try {
        await api('PATCH', `/api/admin/users/${user.id}`, { password: password.value });
        dialog.close();
        note.className = 'status ok';
        note.textContent = tr("Пароль «{0}» сменён, все его сессии закрыты", user.login);
      } catch (err) {
        showError(form, err, {}, 'password');
      } finally {
        save.disabled = false;
      }
    });
  }

  function sendPasswordLink(user) {
    const send = button(tr("Отправить"), { class: 'btn btn-accent', id: 'password-link-send' });
    const fail = el('p', { class: 'error', role: 'status' });
    const dialog = openDialog(host, { id: 'password-link-dialog', title: tr("Отправить ссылку для нового пароля?"),
      body: [el('p', {}, tr("Одноразовая ссылка уйдёт на {0}. Сессии закроются после смены пароля.", user.email)), fail],
      actions: [send] });
    send.addEventListener('click', async () => {
      send.disabled = true;
      try {
        await api('POST', `/api/admin/users/${user.id}/password-link`);
        dialog.close();
        note.className = 'status ok';
        note.textContent = tr("Ссылка для нового пароля отправлена");
      } catch (err) {
        mailFailure(fail, err);
        send.disabled = false;
      }
    });
  }

  function linkLdap(user) {
    const login = el('input', { class: 'input', id: 'ldap-login', maxlength: '254', autocomplete: 'off',
      autocapitalize: 'none', spellcheck: 'false' });
    const password = el('input', { class: 'input', id: 'ldap-admin-password', type: 'password',
      maxlength: '1024', autocomplete: 'current-password' });
    const link = button(tr("Привязать"), { class: 'btn btn-accent', id: 'ldap-link-confirm' });
    const fail = el('p', { class: 'error', role: 'status' });
    const dialog = openDialog(host, { id: 'ldap-link-dialog', title: tr("Привязать LDAP: {0}", user.login), actions: [link], body: [
      el('p', {}, tr("Пользователь будет входить с паролем Active Directory. Его текущие веб-сессии закроются.")),
      field(tr("Имя пользователя Active Directory"), login, login.id),
      field(tr("Ваш пароль администратора"), password, password.id), fail] });
    login.focus();
    link.addEventListener('click', async () => {
      link.disabled = true;
      try {
        await api('POST', `/api/admin/users/${user.id}/ldap`, { login: login.value.trim(), password: password.value });
        dialog.close();
        if (user.id === me.id) location.reload();
        else await reload();
      } catch (err) {
        fail.textContent = words(err);
      } finally {
        password.value = '';
        link.disabled = false;
      }
    });
  }

  function disable(user) {
    const yes = button(tr("Отключить"), { class: 'btn btn-danger solid', id: 'disable-confirm' });
    const fail = el('p', { class: 'error' });
    const dialog = openDialog(host, { id: 'disable-dialog', title: tr("Отключить пользователя?"), actions: [yes], body: [
      el('p', {}, tr("«{0}» выйдет из всех сессий; его генерации, ответы чата и ходы на компьютерах остановятся. История и привязка компьютеров сохранятся: после «Включить» мосты 0.42.0 и новее подключатся сами, прежние придётся привязать заново.", user.login)),
      fail] });
    yes.addEventListener('click', async () => {
      yes.disabled = true;
      try {
        await api('PATCH', `/api/admin/users/${user.id}`, { disabled: true });
        dialog.close();
        await reload();
      } catch (err) {
        fail.textContent = words(err);
        yes.disabled = false;
      }
    });
  }

  function remove(user) {
    const confirm = el('input', { class: 'input', name: 'confirm', autocomplete: 'off', autocapitalize: 'none',
      spellcheck: 'false' });
    const yes = button(tr("Удалить"), { class: 'btn btn-danger solid', id: 'delete-confirm', disabled: true });
    const fail = el('p', { class: 'error' });
    const dialog = openDialog(host, { id: 'delete-dialog', title: tr("Удалить пользователя?"), actions: [yes], body: [
      el('p', {}, tr("Удалятся учётка «{0}», её подключения и вся история. Отменить нельзя.", user.login)),
      field(tr("Для подтверждения введите логин"), confirm, 'confirm'), fail] });
    confirm.focus();
    confirm.addEventListener('input', () => { yes.disabled = confirm.value.trim() !== user.login; });
    yes.addEventListener('click', async () => {
      yes.disabled = true;
      try {
        const { pending_files: left } = await api('DELETE', `/api/admin/users/${user.id}`);
        dialog.close();
        await reload();
        // хранилище было недоступно: файлы учётки ждут в очереди удаления — сказать как есть
        if (left) note.textContent = tr("«{0}» удалён, но файлов на хранилище ещё {1}: удалятся, когда оно станет доступно", user.login, left);
      } catch (err) {
        fail.textContent = words(err);
        yes.disabled = false;
      }
    });
  }

  function connections(user) {
    const box = el('div', {});
    const dialog = openDialog(host, { id: 'user-conns-dialog', title: tr("Подключения: {0}", user.login), body: [box],
      cancelText: tr("Закрыть") });
    dialog.addEventListener('close', reload);
    const view = settingsView(dialog, { sections: `/api/admin/users/${user.id}/sections`,
      connections: `/api/admin/users/${user.id}/connections`, section: 'chat' });
    box.append(view.el);
    view.reload();
  }

  function row(user) {
    const self = user.id === me.id;
    const groups = user.group_names || [];
    const badge = (text, cls) => el('span', { class: `tag ${cls}` }, text);
    const identity = el('div', { class: 'admin-user-identity' },
      el('strong', {}, user.login),
      user.name && user.name !== user.login ? el('span', {}, user.name) : null,
      el('span', { class: 'muted' }, user.email || tr("Требует подтверждения")),
      user.is_admin || user.ldap || user.disabled ? el('div', { class: 'admin-user-tags' },
        user.is_admin ? badge(tr("Администратор"), 'user-admin-badge') : null,
        user.ldap ? badge('LDAP', '') : null,
        user.disabled ? badge(tr("Отключён"), 'user-disabled-badge') : null) : null);
    const moreLabel = tr("Действия для {0}", user.login);
    const more = button(icon('more'), { class: 'btn btn-sm user-more', 'aria-label': moreLabel, title: moreLabel });
    const menu = el('div', { class: 'tr-formats admin-user-menu', role: 'menu', 'aria-label': moreLabel });
    const popup = popupMenu(more, menu, { align: 'end' });
    const item = (label, cls, action, attrs = {}) => menuItem(label, { attrs: { class: cls, ...attrs },
      onSelect: () => { popup.close(true); action(); } });
    menu.append(
      ...(user.cleaner_oidc_subject ? [item(tr("ID для Cleaner"), '', () => cleanerId(user))] : []),
      ...(!self && !user.ldap && user.email && !user.disabled
        ? [item(tr("Отправить ссылку для нового пароля"), 'user-password-link', () => sendPasswordLink(user))] : []),
      ...(!user.ldap ? [item(tr("Сбросить пароль"), 'user-reset', () => resetPassword(user), {
        disabled: self, title: self ? tr("свой пароль — в «Настройках» → «Защита»") : null })] : []),
      ...(ldapConfigured && !user.ldap ? [item(tr("Привязать LDAP"), 'user-ldap', () => linkLdap(user))] : []),
      item(user.disabled ? tr("Включить") : tr("Отключить"), 'user-toggle',
        () => user.disabled ? act(api('PATCH', `/api/admin/users/${user.id}`, { disabled: false })) : disable(user),
        { disabled: self, title: self ? tr("себя отключить нельзя") : null }),
      item(tr("Удалить"), 'btn-danger user-delete', () => remove(user),
        { disabled: self, title: self ? tr("себя удалить нельзя") : null }));
    const values = [identity, activityCell(user),
      groups.length ? el('div', { class: 'admin-user-tags' }, ...groups.map(name => badge(name, ''))) : '—',
      button(String(user.connections), { class: 'btn-link user-conns', 'aria-label': tr("Подключения: {0}", user.login) },
        () => connections(user))];
    return el('tr', { 'data-login': user.login, 'data-user-id': user.id, class: user.disabled ? 'off' : null,
      'data-name': user.name || user.login, 'data-last-activity': user.last_activity ?? '',
      'data-search': searchKey([user.login, user.name, user.email, ...groups].join(' ')) },
    ...COLUMNS.map(([key, title], index) => el('td', { 'data-col': key, 'data-label': title }, values[index])),
    el('td', { class: 'actions' }, el('div', { class: 'acts' },
      button(tr("Изменить"), { class: 'btn btn-sm user-edit' }, () => edit(user)),
      el('div', {}, more, menu))));
  }

  function cleanerId(user) {
    const value = el('input', { class: 'input', readonly: true, value: user.cleaner_oidc_subject, 'aria-label': tr("ID для Cleaner") });
    const copy = button(tr("Копировать"), { class: 'btn' }, async () => {
      try { await navigator.clipboard.writeText(value.value); copy.textContent = tr("Скопировано"); }
      catch { value.focus(); value.select(); }
    });
    openDialog(host, { id: 'cleaner-subject-dialog', title: tr("ID для Cleaner"), body: [value], actions: [copy] });
  }

  return {
    el: el('section', { class: 'block admin-users' },
      el('div', { class: 'block-head' }, el('h2', {}, tr("Пользователи")), search),
      table, empty, note),
    reload,
    stop: () => { clearInterval(timer); controller.abort(); },
  };
}

/** Отказ письма: ненастроенная почта (smtp_unset) — со ссылкой на «Настройки → SMTP». */
function mailFailure(target, err) {
  target.replaceChildren(words(err));
  if (err?.code === 'smtp_unset') target.append(' ', el('a', { href: '#/settings/smtp', class: 'smtp-link' }, tr("Открыть настройки SMTP")));
}

/** Отказы отправки письма (account_mail): после них окно приглашения предлагает ссылку без письма. */
const MAIL_ERRORS = new Set(['smtp_unset', 'mail', 'smtp']);

/** Показанная ссылка приглашения: вместо формы окна — поле с «Копировать» и предупреждением; кнопка действия уходит. */
function showLinks(dialog, form, action, links) {
  action.remove();
  dialog.querySelector('.dialog-close').textContent = tr("Закрыть");
  const copyFail = el('p', { class: 'error', role: 'status' });
  form.replaceWith(el('div', { id: 'invite-link-result' },
    el('p', {}, el('strong', {}, tr("Передайте ссылку только адресату. После закрытия окна её не показать — только выпустить новую."))),
    ...links.map((value) => {
      const link = el('input', { class: 'input invite-link-url', readonly: true, value, 'aria-label': tr("Ссылка приглашения") });
      const copy = button(tr("Копировать"), { class: 'btn btn-sm invite-link-copy' }, async () => {
        try { await navigator.clipboard.writeText(link.value); copy.textContent = tr("Скопировано"); }
        catch { link.focus(); link.select(); copyFail.textContent = tr("Скопируйте выделенную ссылку"); }
      });
      return el('div', { class: 'field' }, link, copy);
    }), copyFail));
}

function invitationsBlock(host) {
  const list = el('tbody', { id: 'invitations' });
  const note = el('p', { id: 'invitations-status', role: 'status', 'aria-live': 'polite' });
  const delivery = el('p', { class: 'muted small', id: 'admin-smtp-delivery' });
  let mailReady = null;           // настроена ли почта (/api/admin/smtp/status); null — ещё не известно
  const statuses = { accepted: tr("Зарегистрирован"), deleted: tr("Учётка удалена"), expired: tr("Срок истёк"),
    revoked: tr("Отозвано"), failed: tr("Письмо не отправлено") };
  const statusText = (invite) => invite.status === 'pending'
    ? tr("Ожидает регистрации до {0}", dateTime(invite.expires, { day: '2-digit', month: '2-digit', hour: '2-digit',
      minute: '2-digit' }).replace(',', ''))
    : statuses[invite.status];
  async function act(action) {
    note.textContent = '';
    try { await action(); }
    catch (err) { mailFailure(note, err); }
    await reload();
  }
  function edit(invite = null) {
    // email приглашённого — без автозаполнения: в одной форме с паролем администратора менеджер паролей взял бы его
    // логином и сохранил чужую пару под адресом Студии
    const email = el('input', { class: 'input', id: 'invite-email', name: 'email', type: 'email',
      autocomplete: 'off', maxlength: '254', required: true, value: invite?.email || '', readonly: !!invite });
    const comment = el('textarea', { class: 'input', id: 'invite-comment', name: 'comment', maxlength: '1000' }, invite?.comment || '');
    const admin = el('input', { type: 'checkbox', id: 'invite-admin' });
    const fail = el('p', { class: 'error', role: 'alert' });
    const save = button(invite ? tr("Сохранить") : tr("Отправить приглашение"), { class: 'btn btn-accent', id: 'invite-save',
      type: 'submit', form: 'invite-form' });
    // без письма (почта не настроена или письмо не ушло): пароль администратора — и ссылка в окне, как «Показать ссылку»
    const password = el('input', { class: 'input', id: 'invite-password', name: 'password', type: 'password',
      maxlength: '1024', autocomplete: 'current-password' });
    const manualNote = el('p', { class: 'muted small', id: 'invite-manual-note' });
    // скрытый логин самого администратора перед паролем — его менеджер паролей и берёт логином пары
    const owner = el('input', { type: 'text', name: 'username', autocomplete: 'username', value: me.login,
      readonly: true, hidden: true, tabindex: '-1', 'aria-hidden': 'true' });
    const manualBox = el('div', {}, manualNote, owner, field(tr("Пароль учётки"), password, 'password'));
    manualBox.hidden = true;
    let manual = false;
    const manualMode = (text, smtp) => {
      manual = true;
      manualBox.hidden = false;
      password.required = true;
      manualNote.replaceChildren(text);
      if (smtp) manualNote.append(' ', el('a', { href: '#/settings/smtp', class: 'smtp-link' }, tr("Открыть настройки SMTP")));
      save.textContent = tr("Создать и показать ссылку");
    };
    const form = el('form', { id: 'invite-form' }, field('Email', email, email.id),
      field(tr("Комментарий (виден только администраторам)"), comment, comment.id),
      ...(!invite ? [el('label', { class: 'check' }, admin, tr("Администратор")), manualBox] : []), fail);
    const dialog = openDialog(host, { id: 'invite-dialog', title: invite ? tr("Комментарий к приглашению") : tr("Пригласить пользователя"),
      body: [form], actions: [save] });
    if (!invite && mailReady === false) {
      manualMode(tr("Почта не настроена: письма не будет. После вашего пароля Студия создаст приглашение и покажет ссылку — передайте её адресату сами."), true);
    }
    form.addEventListener('submit', async (event) => {
      event.preventDefault();
      if (save.disabled) return;
      save.disabled = true;
      try {
        if (invite) await api('PATCH', `/api/admin/invitations/${invite.id}`, { comment: comment.value });
        else if (manual) {
          const { links } = await api('POST', '/api/admin/invitations', { email: email.value, comment: comment.value,
            is_admin: admin.checked, password: password.value });
          password.value = '';
          showLinks(dialog, form, save, links);
          await reload();
          return;
        } else await api('POST', '/api/admin/invitations', { email: email.value, comment: comment.value, is_admin: admin.checked });
        dialog.close();
        await reload();
      } catch (err) {
        mailFailure(fail, err);
        if (!invite && !manual && MAIL_ERRORS.has(err?.code)) {
          manualMode(tr("Письмо не ушло. Можно создать ссылку и передать её адресату самому: введите свой пароль."), false);
        }
        await reload();
      } finally { save.disabled = false; }
    });
  }
  /** «Показать ссылку» — письмо не дошло: паролем администратора выпустить новую ссылку (прежняя гаснет) и
   *  показать её один раз, для передачи вручную (email_accounts.show_link). */
  function showLink(invite) {
    const password = el('input', { class: 'input', id: 'invite-link-password', name: 'password', type: 'password',
      maxlength: '1024', autocomplete: 'current-password', required: true });
    const fail = el('p', { class: 'error', role: 'alert' });
    const show = button(tr("Показать ссылку"), { class: 'btn btn-accent', id: 'invite-link-show', type: 'submit',
      form: 'invite-link-form' });
    const form = el('form', { id: 'invite-link-form' },
      el('p', {}, tr("Новая ссылка для {0} заменит прежнюю и будет действовать 48 часов. Почта учётки будет считаться подтверждённой вами, а не письмом.", invite.email)),
      field(tr("Пароль учётки"), password, 'password'), fail);
    const dialog = openDialog(host, { id: 'invite-link-dialog', title: tr("Показать ссылку приглашения?"), body: [form],
      actions: [show] });
    password.focus();
    form.addEventListener('submit', async (event) => {
      event.preventDefault();
      if (show.disabled) return;
      show.disabled = true;
      try {
        const { links } = await api('POST', `/api/admin/invitations/${invite.id}/link`, { password: password.value });
        password.value = '';
        showLinks(dialog, form, show, links);
        await reload();
      } catch (err) {
        fail.textContent = words(err);
        show.disabled = false;
      }
    });
  }
  async function reload() {
    api('GET', '/api/admin/smtp/status').then(status => {
      mailReady = status.configured;
      delivery.textContent = smtpDeliveryText(status);
      if (!status.configured) delivery.append(' ', el('a', { href: '#/settings/smtp' }, tr("Открыть настройки SMTP")));
    }).catch(() => {});
    try {
      const { items } = await api('GET', '/api/admin/invitations');
      // DELETE: ожидающее — отзыв (строка остаётся «Отозвано»), прочие без живой учётки — удаление строки
      list.replaceChildren(...(items.length ? items.map(invite => el('tr', { 'data-email': invite.email },
        el('td', { 'data-label': 'Email' }, invite.email,
          invite.is_admin ? el('span', { class: 'muted small invite-admin' }, ` · ${tr("администратор")}`) : null),
        el('td', { 'data-label': tr("Комментарий") }, invite.comment),
        el('td', { 'data-label': tr("Статус") }, statusText(invite)),
        el('td', { class: 'actions' }, el('div', { class: 'acts' },
          button(tr("Комментарий"), { class: 'btn btn-sm invite-edit' }, () => edit(invite)),
          ...(invite.status !== 'accepted' ? [
            button(invite.status === 'deleted' ? tr("Пригласить снова") : tr("Отправить снова"),
              { class: 'btn btn-sm invite-resend' }, event => {
                const button = event.currentTarget;
                button.disabled = true;
                act(() => api('POST', '/api/admin/invitations', {
                  email: invite.email, comment: invite.comment, is_admin: invite.is_admin }));
              }),
            ...(['pending', 'failed', 'expired'].includes(invite.status)
              ? [button(tr("Показать ссылку"), { class: 'btn btn-sm invite-link' }, () => showLink(invite))] : []),
            invite.status === 'pending'
              ? button(tr("Отозвать"), { class: 'btn btn-sm invite-revoke' }, () =>
                act(() => api('DELETE', `/api/admin/invitations/${invite.id}`)))
              : button(tr("Удалить"), { class: 'btn btn-sm btn-danger invite-delete' }, () =>
                act(() => api('DELETE', `/api/admin/invitations/${invite.id}`))),
          ] : []))))) : [el('tr', {}, el('td', { colspan: '4', class: 'muted' }, tr("Приглашений нет")))]));
    } catch (err) { note.textContent = words(err); }
  }
  return { reload, el: el('section', { class: 'block' }, el('div', { class: 'block-head' },
    el('h2', {}, tr("Приглашения")), button(tr("Пригласить пользователя"), { class: 'btn btn-accent', id: 'user-add' }, () => edit())),
    delivery,
    el('p', { class: 'muted small' }, tr("Ссылка одноразовая, действует 48 часов. Получатель сам выбирает логин и пароль.")),
    el('div', { class: 'table-wrap' }, el('table', { class: 'users' }, el('thead', {}, el('tr', {},
      ...['Email', tr("Комментарий"), tr("Статус"), tr("Действия")].map(text => el('th', { scope: 'col' }, text)))), list)), note) };
}

function allowlistBlock() {
  let entries = [];
  let loadedEntries = [];
  let comments = new Map();
  const list = el('ul', { class: 'allow-list', id: 'allow-list' });
  const input = el('input', { class: 'input', id: 'allow-entry', autocomplete: 'off', spellcheck: 'false',
    autocapitalize: 'none', inputmode: 'url', placeholder: tr("IP:порт или имя:порт, например 10.0.0.5:4000 или api.openai.com:443") });
  const note = el('p', { class: 'status', id: 'allow-status', 'aria-live': 'polite' });
  const save = button(tr("Сохранить"), { class: 'btn btn-accent', id: 'allowlist-save' });
  const addButton = button(tr("Добавить"), { class: 'btn', id: 'allow-add' }, add);

  function say(text, kind) {
    note.textContent = text;
    note.className = `status${kind ? ` ${kind}` : ''}`;
  }

  function draw() {
    list.replaceChildren(...(entries.length ? entries.map((entry) => {
      const comment = el('input', { class: 'input allow-comment', type: 'text', maxlength: 240, autocomplete: 'off',
        placeholder: tr("Комментарий"), 'aria-label': tr("Комментарий к адресу {0}", entry), value: comments.get(entry) });
      comment.addEventListener('input', () => {
        comments.set(entry, comment.value);
        unsaved();
      });
      return el('li', { 'data-entry': entry }, el('code', {}, entry), comment,
        button(tr("Удалить"), { class: 'btn btn-sm btn-danger', 'aria-label': tr("Удалить {0}", entry) }, () => {
          entries = entries.filter((address) => address !== entry);
          comments.delete(entry);
          unsaved();
          draw();
        }));
    })
      : [el('li', { class: 'muted' }, tr("Список пуст: через сервер не идёт ни одно подключение"))]));
  }

  // «Добавить» и «Удалить» меняют только страницу — до «Сохранить» об этом сказано
  const unsaved = () => say(tr("Есть несохранённые изменения — нажмите «Сохранить»"), 'error');

  function add() {
    const entry = input.value.trim();
    if (entry && !entries.includes(entry)) {
      entries.push(entry);
      unsaved();
    }
    input.value = '';
    draw();
  }

  function show(result) {
    entries = result.entries;
    loadedEntries = [...entries];
    comments = new Map(Object.entries(result.comments || {}));
    draw();
  }

  function editable(enabled) {
    input.disabled = addButton.disabled = save.disabled = !enabled;
    list.inert = !enabled;
  }

  async function load() {
    editable(false);
    say('');
    try {
      show(await api('GET', '/api/admin/allowlist'));
      editable(true);
    } catch (err) {
      say(words(err), 'error');
      note.append(' ', button(tr('Повторить'), { type: 'button' }, load));
    }
  }

  input.addEventListener('keydown', (event) => {
    if (event.key === 'Enter') add();
  });
  save.addEventListener('click', async () => {
    editable(false);
    try {
      show(await api('PUT', '/api/admin/allowlist', {
        entries, expected_entries: loadedEntries, comments: Object.fromEntries(comments),
      }));
      say(tr("Сохранено"), 'ok');
    } catch (err) {
      say(words(err), 'error');
    } finally {
      editable(true);
    }
  });

  return {
    el: el('section', { class: 'block' }, el('h2', {}, tr("Разрешённые внутренние адреса")),
      el('p', { class: 'muted small' }, tr("Подключения к этим адресам студия зовёт сама, их токен браузеру не отдаётся. Запись — IP и порт (10.0.0.5:4000, [::1]:8080) или имя и порт (api.openai.com:443). Имя — только для https: студия при каждом запросе проверяет, что имя ведёт в интернет, а не во внутреннюю сеть.")),
      list, el('div', { class: 'row' }, input, addButton),
      el('div', { class: 'row' }, save, note)),
    load,
  };
}

/* «Чат»: кругов с инструментами на ответ (chat.tool_rounds, 1–30) — для всех учёток */
function chatSettingsBlock() {
  const input = el('input', { class: 'input', id: 'chat-tool-rounds', type: 'number', min: 1, max: 30, step: 1,
    inputmode: 'numeric', required: true });
  const note = el('p', { class: 'status', id: 'chat-settings-status', 'aria-live': 'polite' });
  const save = button(tr("Сохранить"), { class: 'btn btn-accent', id: 'chat-settings-save' });

  function say(text, kind) {
    note.textContent = text;
    note.className = `status${kind ? ` ${kind}` : ''}`;
  }

  async function load() {
    try {
      input.value = (await api('GET', '/api/admin/chat')).tool_rounds;
    } catch (err) {
      say(words(err), 'error');
    }
  }

  save.addEventListener('click', async () => {
    if (!input.reportValidity()) return;
    save.disabled = true;
    try {
      input.value = (await api('PUT', '/api/admin/chat', { tool_rounds: Number(input.value) })).tool_rounds;
      say(tr("Сохранено"), 'ok');
    } catch (err) {
      say(words(err), 'error');
    } finally {
      save.disabled = false;
    }
  });

  return {
    el: el('section', { class: 'block' }, el('h2', {}, tr("Чат")),
      el('p', { class: 'muted small' }, tr("Сколько раз за один ответ модель может вызвать инструменты (интернет, MCP, вопросы), прежде чем ответить по найденному. Повторный вызов с теми же аргументами не исполняется.")),
      field(tr("Кругов инструментов на ответ (1–30)"), input), el('div', { class: 'row' }, save, note)),
    load,
  };
}

function studioCliBlock() {
  const path = '/api/admin/studio-cli';
  const status = el('p', { class: 'status', role: 'status' });
  const inputs = {}, aliases = {};
  const enabled = el('input', { type: 'checkbox', id: 'studio-cli-enabled' });
  const vision = el('select', { class: 'input', id: 'studio-cli-vision' },
    el('option', { value: '' }, tr('Выключен')), el('option', { value: 'main' }, tr('Основная модель')),
    el('option', { value: 'separate' }, tr('Отдельная модель')));
  const visionModel = el('input', { class: 'input', type: 'text', maxlength: 300, hidden: true,
    'aria-label': tr('Модель для изображений') });
  const checks = el('div', { class: 'row', 'aria-live': 'polite' });
  function showChecks(results) {
    checks.replaceChildren();
    for (const [kind, label] of [['text', tr('Текст')], ['tools', tr('Инструменты')], ['vision', tr('Зрение')]]) {
      const last = results[kind];
      const title = last ? (last.ok ? '✓ ' : '× ') + new Date(last.checked * 1000).toLocaleString() : '—';
      const check = button(label + ' · ' + title, { class: 'btn btn-sm' }, async () => {
        check.disabled = true;
        try { showChecks(await api('POST', path + '/checks/' + kind, {})); }
        catch (err) { status.textContent = words(err); }
        finally { check.disabled = false; }
      });
      checks.append(check);
    }
  }
  vision.addEventListener('change', () => { visionModel.hidden = vision.value !== 'separate'; });
  const key = el('input', { class: 'input', id: 'studio-cli-key', type: 'password', autocomplete: 'new-password',
    maxlength: 512 });
  const input = (name, title, type = 'number') => {
    const node = type === 'select' ? el('select', { class: 'input' },
      ...['low', 'medium', 'high', 'xhigh', 'max'].map(value => el('option', { value }, value)))
      : el('input', { class: 'input', type, autocomplete: 'off', ...(type === 'number' ? { min: 1, step: 1 } : {}) });
    node.id = 'studio-cli-' + name;
    inputs[name] = node;
    return field(title, node, name);
  };
  const flag = (name, title) => {
    inputs[name] = el('input', { type: 'checkbox', id: 'studio-cli-' + name });
    return el('label', { class: 'check' }, inputs[name], title);
  };
  const alias = (name, title) => {
    aliases[name] = el('input', { class: 'input', maxlength: 300, id: 'studio-cli-' + name, autocomplete: 'off',
      placeholder: tr('Основная модель') });
    return field(title, aliases[name], name);
  };
  const save = button(tr('Сохранить'), { id: 'studio-cli-save', class: 'btn btn-accent', disabled: true }, async () => {
    save.disabled = true;
    status.textContent = '';
    const data = { enabled: enabled.checked, api_key: key.value.trim(), aliases: {} };
    data.vision_model = vision.value === 'separate' ? visionModel.value.trim() : vision.value || null;
    for (const [k, node] of Object.entries(inputs)) {
      data[k] = node.type === 'checkbox' ? node.checked : node.type === 'number' ? node.valueAsNumber : node.value.trim();
    }
    for (const [k, node] of Object.entries(aliases)) if (node.value.trim()) data.aliases[k] = node.value.trim();
    try {
      paint(await api('PUT', path, data));
      showChecks({});
      status.textContent = tr('Настройки сохранены');
    } catch (error) {
      status.textContent = words(error);
    } finally { save.disabled = false; }
  });
  const block = el('section', { class: 'block', id: 'admin-studio-cli' },
    el('div', { class: 'block-head' }, el('h2', {}, 'Studio CLI'),
      el('label', { class: 'check' }, enabled, tr('Включить Studio CLI'))),
    el('p', { class: 'muted small' }, tr('Доступ есть у администраторов и участников встроенной группы Studio CLI. Управляйте её составом в разделе «Группы».')),
    el('div', { class: 'studio-cli-fields' },
      input('api_url', tr('Адрес API (Anthropic Messages)'), 'url'),
      field(tr('Ключ API'), key, 'api_key'), input('model', tr('Основная модель'), 'text')),
    el('p', { class: 'muted small' }, tr('Укажите адрес из разрешённого списка без /v1/messages. Ключ остаётся на сервере.')),
    el('div', { class: 'studio-cli-fields' },
      input('context', tr('Контекст, токенов')), input('output', tr('Максимальный ответ, токенов')),
      input('compact', tr('Порог сжатия, токенов')), input('effort', tr('Усилие'), 'select'),
      input('timeout_ms', tr('Таймаут API, мс'))),
    el('div', { class: 'studio-cli-fields' }, field(tr('Анализ изображений Android'), vision, 'vision'), visionModel),
    el('details', {}, el('summary', {}, tr('Проверки Studio CLI')),
      el('p', {}, tr('Каждая кнопка отправляет один тестовый запрос с сохранёнными настройками. Возможен расход квоты.')), checks),
    el('details', {}, el('summary', {}, tr('Модели для отдельных режимов и трафик')),
      el('div', { class: 'studio-cli-fields' }, alias('small', tr('Быстрая модель')), alias('ccr', 'CCR'),
        alias('codexl', 'CodeXL'), alias('fable', 'Fable'), alias('opus', 'Opus'),
        alias('sonnet', 'Sonnet'), alias('haiku', 'Haiku')),
      flag('disable_traffic', tr('Отключить необязательный трафик')),
      flag('disable_telemetry', tr('Отключить телеметрию')),
      flag('disable_cost_warnings', tr('Скрыть предупреждения о стоимости'))),
    el('p', { class: 'muted small' }, tr('Установленный агент проверяет модель раз в 15 минут. Для ответа на проверку выделен один токен.')),
    el('div', { class: 'row' }, save, status));
  function paint(data) {
    enabled.checked = data.enabled;
    vision.value = !data.vision_model ? '' : data.vision_model === 'main' ? 'main' : 'separate';
    visionModel.hidden = vision.value !== 'separate';
    visionModel.value = visionModel.hidden ? '' : data.vision_model;
    key.value = '';
    key.placeholder = data.reenter ? tr('Введите ключ Studio CLI заново') : data.token_set ? tr('Ключ сохранён') : '';
    for (const [k, node] of Object.entries(inputs)) {
      if (node.type === 'checkbox') node.checked = data[k];
      else node.value = data[k];
    }
    for (const [k, node] of Object.entries(aliases)) node.value = data.aliases[k] || '';
  }
  return { el: block, async load() {
    try {
      paint(await api('GET', path));
      showChecks(await api('GET', path + '/checks'));
      save.disabled = false;
    }
    catch (error) { status.textContent = words(error); }
  } };
}

function mediaProxyBlock() {
  const path = '/api/admin/media-download-proxy';
  const input = el('input', { class: 'input', type: 'password', maxlength: 1100, autocomplete: 'new-password' });
  const address = el('p', { class: 'muted small admin-address' });
  const status = el('p', { class: 'status', role: 'status' });
  const save = button(tr("Сохранить"), { class: 'btn btn-accent', disabled: true }, () => update(input.value.trim()));
  const clear = button(tr("Отключить общий прокси"), { disabled: true }, () => update(''));
  let configured = false;
  const controls = () => {
    save.disabled = !input.value.trim();
    clear.disabled = !configured;
  };
  input.oninput = controls;
  function paint(config) {
    configured = Boolean(config.address);
    address.textContent = config.address ? tr("Прокси сервера: {0}", config.address)
      : tr("Прокси не настроен на сервере");
    controls();
  }
  async function update(proxy_url) {
    input.disabled = save.disabled = clear.disabled = true;
    status.textContent = '';
    try {
      paint(await api('PUT', path, { proxy_url }));
      input.value = '';
      status.textContent = tr("Настройки сохранены");
    } catch (error) {
      status.textContent = words(error);
    } finally {
      input.disabled = false;
      controls();
    }
  }
  return {
    el: el('section', { class: 'block', id: 'admin-media-proxy' }, el('h2', {}, tr("Прокси для загрузок Медиа")), address,
      field(tr("URL прокси с учётными данными"), input, 'media-proxy'),
      el('div', { class: 'row' }, save, clear), status),
    async load() {
      try { paint(await api('GET', path)); }
      catch (error) { status.textContent = words(error); }
    },
  };
}

/* «Cleaner» (cleaner_route): адрес шлюза Cleaner, служебный ключ (страница его не получает — только `key_set`),
 * флажки «Cleaner для всех внешних моделей» и «Веб и внешние MCP — только через Cleaner» (со вторым — предупреждение
 * об Open WebUI) и проверка связи. Флажки — только при адресе и ключе. */
function cleanerBlock() {
  const url = el('input', { class: 'input', id: 'cleaner-url', type: 'url', maxlength: '2048', autocomplete: 'off',
    placeholder: tr("адрес Cleaner, http(s), хост и порт, без пути") });
  const key = el('input', { class: 'input', id: 'cleaner-key', type: 'password', maxlength: '512', autocomplete: 'new-password' });
  const forced = el('input', { type: 'checkbox', id: 'cleaner-forced' });
  const web = el('input', { type: 'checkbox', id: 'cleaner-web' });
  // модели Open WebUI флажок не охватывает: предупреждение, пока он включён (сохранён или отмечен)
  const owuiNote = el('p', { class: 'muted small', id: 'cleaner-owui-note', hidden: true },
    tr("Модели Open WebUI работают мимо Cleaner"));
  const reenter = el('p', { class: 'error', id: 'cleaner-reenter', hidden: true },
    tr("Ключ сервера сменился: введите адрес и служебный ключ Cleaner заново."));
  const note = el('p', { class: 'status', id: 'cleaner-status', 'aria-live': 'polite' });
  const checks = el('ul', { class: 'cleaner-checks', id: 'cleaner-checks' });
  const save = button(tr("Сохранить"), { class: 'btn btn-accent', id: 'cleaner-save' });
  const check = button(tr("Проверить связь"), { class: 'btn', id: 'cleaner-check' });
  let keySet = false;

  function say(text, kind) {
    note.textContent = text;
    note.className = `status${kind ? ` ${kind}` : ''}`;
  }

  function paint(saved) {
    url.value = saved.base_url;
    key.value = '';
    keySet = saved.key_set;
    key.placeholder = keySet ? tr("задан — оставьте пустым, чтобы не менять") : 'ck_…';
    forced.checked = saved.forced;
    web.checked = saved.web;
    reenter.hidden = !saved.reenter;
  }

  function editable(enabled) {
    url.disabled = key.disabled = save.disabled = !enabled;
    ready();
  }

  // флажки и проверка — при адресе и ключе (cleaner_route.save_settings иначе отвечает 422)
  function ready() {
    const usable = !!url.value.trim() && (keySet || !!key.value.trim());
    forced.disabled = url.disabled || (!usable && !forced.checked);
    web.disabled = url.disabled || (!usable && !web.checked);
    owuiNote.hidden = !forced.checked && !web.checked;
    owuiNote.textContent = forced.checked ? tr("Отправка в Open WebUI отключена при обязательном Cleaner")
      : tr("Модели Open WebUI работают мимо Cleaner");
    check.disabled = url.disabled || !(keySet && url.value.trim());
  }

  async function load() {
    editable(false);
    say(tr("Загружаю…"));
    try {
      paint(await api('GET', '/api/admin/cleaner'));
      say('');
      editable(true);
    } catch (err) {
      say(words(err), 'error');
      note.append(' ', button(tr('Повторить'), {}, load));
    }
  }

  url.addEventListener('input', ready);
  key.addEventListener('input', ready);
  forced.addEventListener('change', ready);
  web.addEventListener('change', ready);
  save.addEventListener('click', async () => {
    if (save.disabled) return;
    editable(false);
    say('');
    checks.replaceChildren();
    try {
      paint(await api('PUT', '/api/admin/cleaner', { base_url: url.value, key: key.value || null, forced: forced.checked,
        web: web.checked }));
      say(tr("Сохранено"), 'ok');
    } catch (err) {
      say(words(err), 'error');
    } finally {
      editable(true);
    }
  });
  check.addEventListener('click', async () => {
    if (check.disabled) return;
    check.disabled = true;
    checks.replaceChildren();
    say(tr("Проверяю…"));
    try {
      const result = await api('POST', '/api/admin/cleaner/check');
      // слова пунктов — от самого Cleaner (его язык), как есть
      checks.replaceChildren(...result.checks.map((c) => el('li', { class: c.ok ? 'ok' : 'error' },
        `${c.ok ? '✓' : '✗'} ${c.detail || c.name || ''}`)));
      say(result.ok ? tr("Связь с Cleaner в порядке") : tr("Cleaner ответил, но не все проверки пройдены"), result.ok ? 'ok' : 'error');
    } catch (err) {
      say(words(err), 'error');
    } finally {
      ready();
    }
  });

  return {
    el: el('section', { class: 'block', id: 'admin-cleaner' }, el('h2', {}, 'Cleaner'),
      el('p', { class: 'muted small' }, tr("Шлюз Cleaner для внешних моделей: текст уходит провайдеру с заменами чувствительных данных, ключ провайдера остаётся в Studio. Адрес Cleaner должен быть в списке разрешённых адресов.")),
      el('p', { class: 'muted small', id: 'cleaner-private-note' }, tr("Частные адреса из списка разрешённых считаются внутренними — не добавляйте туда шлюзы в облачные модели.")),
      reenter, field(tr("Адрес Cleaner"), url), field(tr("Служебный ключ"), key),
      el('label', { class: 'check' }, forced, tr("Cleaner для всех внешних моделей")),
      el('p', { class: 'muted small', id: 'cleaner-forced-note' }, tr("В принудительном режиме внешние модели Studio работают через Cleaner. В Open WebUI доступна история, отправка закрыта. Флажок ниже дополнительно ограничивает веб-инструменты и внешние MCP.")),
      el('label', { class: 'check' }, web, tr("Веб и внешние MCP — только через Cleaner")),
      el('p', { class: 'muted small', id: 'cleaner-web-note' }, tr("«Интернет» и веб-инструменты MCP (пометка «интернет») — только в диалогах через Cleaner; в остальных диалогах и в разделах они недоступны.")),
      owuiNote,
      el('div', { class: 'row' }, save, check, note), checks),
    load,
  };
}

/* «Хранилище»: шара (доступна — свободное место; недоступна или не отвечает — словами сервера), возраст
 * последней копии базы (старше `stale_sec` сервера — admin.COPY_STALE_SEC, тот же порог push о пропущенной
 * копии — красным) и очередь удаления числом. Чужих объёмов здесь нет. */

function agoText(sec) {
  if (sec < 3600) return tr("{0} мин назад", Math.max(1, Math.round(sec / 60)));
  if (sec < 48 * 3600) return tr("{0} ч назад", Math.round(sec / 3600));
  return tr("{0} дн назад", Math.round(sec / 86400));
}

/* «Проверка копии» (POST/GET /api/admin/backup-check): поднимется ли студия из новейшей копии базы —
 * итог словами, только числа; пока идёт — опрос раз в CHECK_POLL_MS, пока строка на странице. */
const CHECK_POLL_MS = 2000;

function count(n) {
  return n.toLocaleString(locale());
}

function checkText(r) {
  if (!r.backup) return r.problems.map(message).join('; ');
  const at = dateTime(r.at, { day: '2-digit', month: '2-digit', hour: '2-digit',
    minute: '2-digit' }).replace(',', '');
  const parts = [];
  if (r.schema_to !== null) parts.push(tr("схема {0} → {1}", r.schema_from, r.schema_to));
  if (r.integrity === 'ok') parts.push(tr("целостность в порядке"));
  if (r.schema_to !== null) parts.push(tr("токены расшифрованы {0} из {1}", r.tokens.ok, r.tokens.ok + r.tokens.failed));
  if (r.files.state === 'ok' || r.files.state === 'partial') {
    parts.push(tr("файлов нет на шаре {0} из {1}", count(r.files.missing), count(r.files.total)));
    if (r.files.mismatched) parts.push(tr("расхождений по типу или размеру файла: {0}", count(r.files.mismatched)));
  }
  if (r.files.state === 'partial') parts.push(tr("проверено {0} из {1}", count(r.files.checked), count(r.files.total)));
  const verdict = r.ok ? tr("поднимается") : r.skipped ? tr("пропущена: база новее кода") : tr("не поднимается");
  const text = tr("Копия {0} — {1}{2}", at, verdict, parts.length ? `: ${parts.join(', ')}` : '');
  return r.ok || r.skipped ? text : `${text}. ${r.problems.map(message).join('; ')}`;
}

function backupCheck() {
  const result = el('p', { class: 'status', id: 'admin-backup-result', 'aria-live': 'polite' });
  const start = button(tr("Проверить копию"), { class: 'btn btn-sm', id: 'admin-backup-check' });
  // idle — служба с перезапуска не проверяла; записанный итог (ночной или прежний) — строкой «Проверка копии» выше
  let idle = false;
  let recorded = false;
  const idleText = () => recorded ? tr("С перезапуска службы не запускалась: итог последней проверки — строкой «Проверка копии» выше")
    : tr("Ещё не проверялась: копия поднимается в стороне, рабочая база не трогается");

  function show(text, kind) {
    result.textContent = text;
    result.classList.toggle('ok', kind === 'ok');
    result.classList.toggle('error', kind === 'error');
  }

  async function poll() {
    if (!result.isConnected) return;                       // ушли со страницы — опрос кончен
    try {
      const { state, result: r } = await api('GET', '/api/admin/backup-check');
      start.disabled = state === 'running';
      idle = state === 'idle';
      if (state === 'running') {
        show(tr("Проверка идёт: копия копируется и сверяется с шарой — это минуты"));
        setTimeout(poll, CHECK_POLL_MS);
      } else if (state === 'idle') {
        show(idleText());
      } else {
        show(checkText(r), r.ok ? 'ok' : 'error');
      }
    } catch (err) {
      start.disabled = false;
      show(words(err), 'error');
    }
  }

  start.addEventListener('click', async () => {
    start.disabled = true;
    try {
      await api('POST', '/api/admin/backup-check');
    } catch (err) {
      if (err.code !== 'running') {            // не запустилась — ошибка остаётся, опрос её не затрёт
        start.disabled = false;
        show(words(err), 'error');
        return;
      }
    }
    poll();
  });
  return { el: el('div', { class: 'backup-check' }, el('div', { class: 'row' }, el('b', {}, tr("Проверка копии")), start),
    result), poll,
    /** Есть ли записанный итог (`/api/admin/storage` → check): ответы хранилища и опроса приходят в любом порядке. */
    recorded: (value) => {
      recorded = value;
      if (idle) show(idleText());
    } };
}

function storageBlock() {
  const list = el('dl', { class: 'storage', id: 'admin-storage' });
  const note = el('p', { class: 'status error', 'aria-live': 'polite' });
  const refresh = button(tr("Обновить"), { class: 'btn btn-sm', id: 'admin-storage-refresh' });
  const checker = backupCheck();

  const line = (key, name, text, bad) => [el('dt', {}, name),
    el('dd', { 'data-key': key, class: bad ? 'error' : null }, text)];

  async function load() {
    refresh.disabled = true;
    note.textContent = '';
    try {
      const { share, backup, pending, orphans, check, copy, stale_sec: staleSec } = await api('GET', '/api/admin/storage');
      const shareText = share.state === 'ok' ? tr("доступна, свободно {0} из {1}", sizeText(share.free), sizeText(share.total))
        : message(share.message);
      const backupText = backup.state === 'ok'
        ? tr("{0} ({1}), копий — {2}", agoText(backup.age), momentText(backup.at), backup.copies)
        : backup.state === 'none' ? (copy ? tr("копий нет") : tr("Ожидание первой копии")) : tr("неизвестно: хранилище не прочитано");
      const [queue] = queueText(pending);
      checker.recorded(!!check);
      list.replaceChildren(...line('share', tr("Шара"), shareText, share.state !== 'ok'),
        ...line('backup', tr("Копия базы"), backupText, backup.state !== 'ok' || backup.age > staleSec),
        ...(copy?.ok === false ? line('backup-attempt', tr("Последняя попытка копирования"),
          tr("Ошибка — {0}", momentText(copy.at)), true) : []),
        // итог последней проверки новейшей копии (ночной после копии или из «Проверить копию»), хранится в базе
        ...line('check', tr("Проверка копии"), !check ? tr("ещё не было: ночная идёт сразу после копии")
          : `${check.ok ? tr("поднимается") : check.skipped ? tr("пропущена: база новее кода")
            : tr("не поднимается, проблем — {0}", check.problems)}`
            + ` — ${agoText(check.age)} (${momentText(check.at)})`, check && (!check.ok || check.age > staleSec)),
        ...line('queue', tr("Удаление"), queue, false),
        ...line('orphans', tr("Файлы без записи"), !orphans ? tr("проверки ещё не было")
          : orphans.found === null ? tr("проверка пропущена {0}: база новее кода", momentText(orphans.at))
            : tr("{0}: удалено — {1}", momentText(orphans.at), orphans.found), orphans && orphans.found === null));
    } catch (err) {
      note.textContent = words(err);
    } finally {
      refresh.disabled = false;
    }
  }

  refresh.addEventListener('click', load);
  return {
    el: el('section', { class: 'block' }, el('div', { class: 'block-head' }, el('h2', {}, tr("Хранилище")), refresh),
      list, note, checker.el),
    load: () => {
      load();
      checker.poll();
    },
  };
}

/* «Группы» (access.py): доступ к Studio CLI, общим API моделей, MCP и инструментам MCP. Правила общего задаёт
 * «Доступ» у общего подключения; удаление группы правило не открывает — без групп оно только администраторам. */
function groupsBlock(host, reloadUsers) {
  const list = el('ul', { class: 'group-list', id: 'group-list' });
  const note = el('p', { class: 'status error', id: 'groups-status', 'aria-live': 'polite' });

  async function reload() {
    try {
      const { items } = await api('GET', '/api/admin/groups');
      note.textContent = '';
      list.replaceChildren(...(items.length ? items.map(row) : [el('li', { class: 'muted' }, tr("Групп пока нет"))]));
    } catch (err) {
      note.textContent = words(err);
    }
  }

  function edit(group = null) {
    const input = el('input', { class: 'input', id: 'group-name', name: 'name', maxlength: '60', autocomplete: 'off',
      required: true, value: group ? group.name : '' });
    const save = button(tr("Сохранить"), { class: 'btn btn-accent', id: 'group-save', type: 'submit', form: 'group-form' });
    const form = el('form', { id: 'group-form' }, field(tr("Название группы"), input, 'name'));
    const dialog = openDialog(host, { id: 'group-dialog', title: group ? tr("Переименовать группу") : tr("Новая группа"),
      body: [form], actions: [save] });
    input.focus();
    form.addEventListener('submit', async (event) => {
      event.preventDefault();
      if (save.disabled) return;
      save.disabled = true;
      try {
        if (group) await api('PATCH', `/api/admin/groups/${group.id}`, { name: input.value.trim() });
        else await api('POST', '/api/admin/groups', { name: input.value.trim() });
        dialog.close();
        await Promise.all([reload(), reloadUsers()]);
      } catch (err) {
        showError(form, err, {}, 'name');
      } finally {
        save.disabled = false;
      }
    });
  }

  function members(group) {
    const box = el('div', { class: 'group-users' }, el('p', { class: 'muted' }, tr("Загружаю…")));
    const fail = el('p', { class: 'error', 'aria-live': 'polite' });
    const save = button(tr("Сохранить"), { class: 'btn btn-accent', id: 'group-members-save', disabled: true });
    const dialog = openDialog(host, { id: 'group-members-dialog', title: tr("Участники: {0}", group.name), body: [box, fail],
      actions: [save] });
    save.addEventListener('click', async () => {
      save.disabled = true;
      try {
        const ids = [...box.querySelectorAll('input.group-user:checked')].map((c) => Number(c.value));
        await api('PUT', `/api/admin/groups/${group.id}/members`, { user_ids: ids });
        dialog.close();
        await Promise.all([reload(), reloadUsers()]);
      } catch (err) {
        fail.textContent = words(err);
        save.disabled = false;
      }
    });
    api('GET', '/api/admin/users').then(({ items }) => {
      if (!dialog.open) return;
      box.replaceChildren(...items.map((user) => el('label', { class: 'check' },
        el('input', { type: 'checkbox', class: 'group-user', value: String(user.id), 'data-login': user.login,
          checked: group.members.includes(user.id) }),
        user.name && user.name !== user.login ? `${user.login} · ${user.name}` : user.login)));
      save.disabled = false;
    }, (err) => {
      box.replaceChildren();
      fail.textContent = words(err);
    });
  }

  function remove(group) {
    const yes = button(tr("Удалить"), { class: 'btn btn-danger solid', id: 'group-delete-confirm' });
    const fail = el('p', { class: 'error' });
    const dialog = openDialog(host, { id: 'group-delete-dialog', title: tr("Удалить группу?"), actions: [yes], body: [
      el('p', {}, tr("Группа «{0}» уйдёт из всех правил доступа. Правило, в котором не останется групп, откроет общее только администраторам.", group.name)),
      fail] });
    yes.addEventListener('click', async () => {
      yes.disabled = true;
      try {
        await api('DELETE', `/api/admin/groups/${group.id}`);
        dialog.close();
        await Promise.all([reload(), reloadUsers()]);
      } catch (err) {
        fail.textContent = words(err);
        yes.disabled = false;
      }
    });
  }

  function row(group) {
    const actions = [button(tr("Участники"), { class: 'btn btn-sm group-members' }, () => members(group))];
    if (!group.fixed) {
      actions.push(button(tr("Переименовать"), { class: 'btn btn-sm group-rename' }, () => edit(group)),
        button(tr("Удалить"), { class: 'btn btn-sm btn-danger group-delete' }, () => remove(group)));
    }
    return el('li', { 'data-group-id': String(group.id) },
      el('span', { class: 'group-main' }, el('b', { class: 'group-name' }, group.name),
        group.fixed ? el('span', { class: 'muted small' }, group.system_key === 'yandex_disk'
          ? tr("Разрешает доступ к Яндекс Диску") : tr("Разрешает доступ к Studio CLI")) : null,
        el('span', { class: 'muted small group-count' }, tr("Участников: {0}", group.members.length))),
      el('div', { class: 'acts' }, ...actions));
  }

  return {
    el: el('section', { class: 'block', id: 'admin-groups' }, el('div', { class: 'block-head' }, el('h2', {}, tr("Группы")),
      button(tr("Создать группу"), { class: 'btn', id: 'group-add' }, () => edit())),
      el('p', { class: 'muted small' }, tr("Группы ограничивают общие API моделей, общие MCP и отдельные инструменты MCP: кнопка «Доступ» у общего подключения. Администраторам общее доступно всегда.")),
      list, note),
    reload,
  };
}

/** «Доступ» общего API моделей: все пользователи или выбранные группы (без групп — только администраторам). */
function connectionAccess(host, conn) {
  const url = `/api/admin/shared/connections/${conn.id}/access`;
  const box = el('div', {}, el('p', { class: 'muted' }, tr("Загружаю…")));
  const fail = el('p', { class: 'error', id: 'access-status', 'aria-live': 'polite' });
  const save = button(tr("Сохранить"), { class: 'btn btn-accent', id: 'access-save', disabled: true });
  const dialog = openDialog(host, { id: 'access-dialog', title: tr("Доступ: {0}", conn.name), body: [box, fail], actions: [save] });
  let picker = null;
  save.addEventListener('click', async () => {
    save.disabled = true;
    fail.textContent = '';
    try {
      await api('PUT', url, { groups: picker.value() });
      dialog.close();
    } catch (err) {
      fail.textContent = words(err);
      save.disabled = false;
    }
  });
  Promise.all([api('GET', '/api/admin/groups'), api('GET', url)]).then(([{ items }, { groups }]) => {
    if (!dialog.open) return;
    picker = accessPicker(items, groups);
    box.replaceChildren(picker.el);
    save.disabled = false;
  }, (err) => {
    box.replaceChildren();
    fail.textContent = words(err);
  });
}

function sharedModelsBlock(host) {
  const title = tr("Общие API моделей");
  const manage = button(tr("Настроить общие модели"), { class: 'btn', id: 'admin-shared-models' }, () => {
    const mcp = button(tr("Модели и инструменты MCP"), { class: 'btn-link shared-models-mcp' }, () => {
      const heading = host.querySelector('#admin-shared-mcp h2');
      heading.tabIndex = -1;
      dialog.close();
      heading.focus();
      heading.scrollIntoView({ block: 'start' });
    });
    const box = el('div', { class: 'shared-models-body' }, mcp);
    const dialog = openDialog(host, { id: 'shared-models-dialog', title, body: [box], cancelText: tr("Закрыть") });
    const view = settingsView(dialog, { sections: '/api/admin/shared/sections', connections: '/api/admin/shared/connections',
      section: 'chat', shared: true, profiles: true, onChange: () => loadMe().catch(() => null),
      access: (conn) => connectionAccess(dialog, conn) });
    box.append(view.el);
    view.reload();
  });
  return el('section', { class: 'block' }, el('h2', {}, title),
    el('p', { class: 'muted' }, tr("Добавьте адрес API в нужный раздел и выберите модели. По умолчанию они доступны всем пользователям; ограничить группами — кнопка «Доступ».")), manage);
}

function serviceStatusBlock() {
  const list = el('dl', { class: 'storage' });
  const note = el('p', { class: 'status error', role: 'status' });
  const refresh = button(tr("Обновить"), { class: 'btn btn-sm' }, load);
  const row = (title, value) => [el('dt', {}, title), el('dd', {}, value)];
  const availability = available => available ? tr("доступно") : tr("недоступно");
  const check = info => !info ? tr("проверки ещё не было") :
    `${info.skipped ? tr("Пропущена") : info.ok ? tr("Успешно") : tr("Ошибка")} — ${momentText(info.at)}`;

  function fileCheck(files) {
    const state = { skipped: tr("Пропущена"), partial: tr("Неполная проверка"), down: tr("недоступно") };
    return [state[files.state], tr("Проверено {0} из {1}, отсутствует {2}, не совпадает {3}",
      files.checked, files.total, files.missing, files.mismatched)].filter(Boolean).join(' · ');
  }
  async function load() {
    refresh.disabled = true;
    note.textContent = '';
    try {
      const status = await api('GET', '/api/admin/status');
      list.replaceChildren(...row(tr("Шара"), availability(status.share === 'ok')),
        ...row(tr("Обработчик медиа"), availability(status.media_worker)),
        ...row(tr("Проверка копии"), check(status.backup_check)),
        ...(!status.backup_check?.files ? [] : [
          ...row(tr("База"), status.backup_check.skipped ? tr("Пропущена") : availability(status.backup_check.database_ok)),
          ...row(tr("Файлы"), fileCheck(status.backup_check.files))]),
        ...row(tr("Репетиция восстановления"), check(status.rehearsal)),
        ...row(tr("Удаление файлов"), queueText(status.media_pending)[0]),
        ...row(tr("Очередь удаления Cleaner"), status.cleaner_pending.oldest === null ? '0' :
          tr("{0} · старейшее {1}", status.cleaner_pending.total, momentText(status.cleaner_pending.oldest))),
        ...row(tr("Доступы к проектам истекают в ближайшие сутки"), String(status.access_expiring)),
        ...row(tr("Отказы за последний час"), tr("Вход: {0} · из них LDAP: {1} · PIN: {2}",
          status.failures_hour.login, status.failures_hour.ldap, status.failures_hour.pin)));
    } catch (err) {
      note.textContent = words(err);
    } finally {
      refresh.disabled = false;
    }
  }
  return { el: el('div', { class: 'panel' }, list, note, refresh), load };
}

export function mount(view, ctx) {
  if (!me.is_admin) {
    ctx.navigate('chat');
    return;
  }
  const root = el('div', { class: 'page wide admin-page' });
  const users = usersBlock(root);
  stopActivity = users.stop;
  const invitations = invitationsBlock(root);
  const allow = allowlistBlock();
  const mediaProxy = mediaProxyBlock();
  const cleaner = cleanerBlock();
  const storage = storageBlock();
  const status = serviceStatusBlock();
  const chatSettings = chatSettingsBlock();
  const studio = studioCliBlock();
  const groups = groupsBlock(root, users.reload);
  const areas = [
    ['accounts', tr("Пользователи и доступ"), users.el, invitations.el, groups.el, !me.ldap ? ldapSettings(users.reload) : null],
    ['connections', tr("Модели и подключения"), sharedModelsBlock(root), chatMcpBlock({ admin: true }), allow.el, cleaner.el, mediaProxy.el, studio.el],
    ['chat', tr("Настройки чата"), chatSettings.el, roleDefaultsBlock(), skillDefaultsBlock(), knowledgeAdminBlock(root)],
    ['storage', tr("Хранилище и копии"), storage.el],
    ['status', tr("Состояние и безопасность"), status.el],
  ];
  const nav = el('nav', { class: 'admin-nav', 'aria-label': tr("Разделы администрирования") });
  root.append(nav);
  for (const [id, title, ...blocks] of areas) {
    const heading = el('h2', { id: `admin-area-${id}`, tabindex: '-1' }, title);
    root.append(el('section', { class: 'admin-area', 'aria-labelledby': heading.id }, heading, ...blocks));
    nav.append(button(title, { class: 'btn btn-sm', 'aria-controls': heading.id }, () => {
      heading.focus({ preventScroll: true });
      heading.scrollIntoView({ block: 'start' });
      if (id === 'status') status.load();
    }));
  }
  view.append(el('header', { class: 'head admin-head' }, el('h1', {}, NAMES.admin)), root);
  users.reload();
  groups.reload();
  studio.load();
  invitations.reload();
  allow.load();
  mediaProxy.load();
  cleaner.load();
  chatSettings.load();
  storage.load();
}

export function unmount() {
  stopActivity?.();
  stopActivity = null;
}
