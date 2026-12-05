import { api } from './api.js';
import { icon } from './icons.js';
import { tr } from './i18n.js';
import { popupPanel } from './menu.js';
import { dateTime, timeZone } from './time.js';
import { button, el, field, openDialog, words } from './ui.js';

export const PROJECTS_API = '/api/chat-projects';
export const projectName = (item) => item.inbox ? tr("Без проекта") : item.name;
const roles = [['viewer', "Наблюдатель"], ['editor', "Редактор"]];

function roleSelect(role, label) {
  const select = el('select', { class: 'input project-member-role', 'aria-label': label },
    ...roles.map(([value, name]) => el('option', { value }, tr(name))));
  select.value = role;
  return select;
}

export function projectAccess(host, project, changed) {
  const base = `${PROJECTS_API}/${project.id}/members`;
  const login = el('input', { class: 'input', name: 'login', maxlength: '254', required: true, autocomplete: 'off',
    autocapitalize: 'none', spellcheck: 'false' });
  const role = roleSelect('viewer', tr("Роль участника"));
  const term = el('select', { class: 'input', 'aria-label': tr("Срок доступа") },
    el('option', { value: '' }, tr("Бессрочно")), el('option', { value: 'day' }, tr("На день")),
    el('option', { value: 'week' }, tr("На неделю")), el('option', { value: 'month' }, tr("На месяц")));
  const add = button(tr("Дать доступ"), { class: 'btn btn-accent', type: 'submit' });
  const preview = button(tr("Предпросмотр доступа"), { class: 'btn' }, () => {
    if (login.reportValidity() && login.value.trim()) showPreview(login.value.trim(), role.value);
  });
  const form = el('form', { class: 'stack' }, field(tr("Логин или email пользователя Студии"), login),
    el('div', { class: 'row' }, role, term, preview, add));
  const list = el('ul', { class: 'project-members-list', 'aria-label': tr("Участники проекта") });
  const status = el('p', { class: 'muted small', role: 'status' });
  const fail = el('p', { class: 'error', role: 'alert' });
  const overview = el('div', { class: 'small', 'aria-live': 'polite' });
  const dialog = openDialog(host, { id: 'chat-project-access-dialog', title: tr("Доступ · {0}", project.name),
    cancelText: tr("Закрыть"), body: [el('p', { class: 'muted small' }, tr("Наблюдатель читает диалоги и файлы. Редактор также ведёт свои диалоги и меняет файлы проекта.")),
      el('p', { class: 'muted small' }, tr("Доступ распространяется на уже созданные и новые диалоги и файлы. Память, подключения и защищённые диалоги остаются личными.")),
      form, status, fail, overview, list] });

  let reading = 0;
  async function showPreview(identity, level, offset = 0) {
    const mine = ++reading;
    overview.textContent = tr("Загружаю…");
    try {
      const { dialogs, files, write, dialog_count, file_count, page_size } =
        await api('POST', `${base}/preview`, { login: identity, role: level, offset });
      if (!dialog.open || mine !== reading) return;
      const label = roles.find(([key]) => key === level)[1];
      overview.replaceChildren(el('p', {}, `${identity} · ${tr(label)}`),
        el('p', {}, write ? tr("Может вести свои диалоги и менять файлы проекта.") : tr("Может читать диалоги и файлы.")),
        el('details', { open: true }, el('summary', {}, tr("Диалоги: {0}", dialog_count ?? dialogs.length)),
          el('ul', {}, ...dialogs.map((item) => el('li', {}, (item.title || tr("Без названия"))
            + (item.writable ? ` · ${tr("Может продолжить")}` : ''))))),
        el('details', { open: true }, el('summary', {}, tr("Папки и файлы: {0}", file_count ?? files.length)),
          el('ul', {}, ...files.map((item) => el('li', {}, item.from_chat
            ? `${tr("Файлы диалогов")}/${item.path}` : item.path)))));
      const hasNext = offset + page_size < Math.max(dialog_count, file_count);
      if (offset > 0 || hasNext) overview.append(el('div', { class: 'row' },
        button(tr("Назад"), { class: 'btn', disabled: offset === 0 },
          () => showPreview(identity, level, Math.max(0, offset - page_size))),
        el('span', {}, tr("Страница {0}", 1 + Math.floor(offset / page_size))),
        button(tr("Далее"), { class: 'btn', disabled: !hasNext },
          () => showPreview(identity, level, offset + page_size))));
    } catch (err) {
      if (dialog.open && mine === reading) overview.textContent = words(err);
    }
  }
  const clearPreview = () => { reading++; overview.replaceChildren(); };
  form.addEventListener('input', clearPreview);

  async function update(work = null, message = '') {
    if (!dialog.open || form.inert) return;
    form.inert = list.inert = true;
    fail.textContent = '';
    status.textContent = work ? tr("Сохраняю…") : tr("Загружаю участников…");
    try {
      if (work) await work();
      if (!dialog.open) {
        if (work) changed(null);
        return;
      }
      const { items } = await api('GET', base);
      if (work || dialog.open) changed(items.length);
      if (!dialog.open) return;
      list.replaceChildren(...items.map((member) => {
        const kind = roleSelect(member.role, tr("Роль · {0}", member.login));
        kind.addEventListener('change', () => update(async () => {
          try {
            await api('PATCH', `${base}/${member.id}`, { role: kind.value });
          } catch (err) {
            kind.value = member.role;
            throw err;
          }
        }, tr("Роль изменена")));
        const remove = button(tr("Отозвать"), { class: 'btn', 'aria-label': tr("Отозвать доступ · {0}", member.login) },
          () => update(() => api('DELETE', `${base}/${member.id}`), tr("Доступ отозван")));
        const check = button(tr("Предпросмотр доступа"), { class: 'btn', disabled: !!member.disabled },
          () => showPreview(member.login, kind.value));
        const until = member.expires ? tr("до {0}", dateTime(member.expires,
          { day: 'numeric', month: 'long', hour: '2-digit', minute: '2-digit' })) : tr("бессрочно");
        return el('li', {}, el('span', {}, member.login + (member.disabled ? tr(" · заблокирован") : ''),
          el('span', { class: 'muted small project-member-term' }, until)), kind, check, remove);
      }));
      if (!items.length) list.append(el('li', { class: 'muted' }, tr("Доступ есть только у владельца")));
      status.textContent = message;
      if (work) dialog.querySelector('.dialog-close').focus({ preventScroll: true });
    } catch (err) {
      fail.textContent = words(err);
      status.textContent = '';
    } finally {
      form.inert = list.inert = false;
    }
  }

  form.addEventListener('submit', (event) => {
    event.preventDefault();
    const identity = login.value.trim();
    if (identity) update(async () => {
      await api('POST', base, { login: identity, role: role.value, term: term.value || null });
      login.value = '';
      term.value = '';
      clearPreview();
    }, tr("Доступ предоставлен"));
  });
  update();
}

export function projectEditor(host, item, done) {
  const name = el('input', { class: 'input', value: item ? projectName(item) : '', maxlength: '120',
    disabled: item?.inbox || null, required: true });
  const description = el('textarea', { class: 'input', rows: '2', maxlength: '2000' }, item?.description || '');
  const context = el('textarea', { class: 'input', rows: '5', maxlength: '8000' }, item?.context || '');
  const enabled = el('input', { type: 'checkbox', checked: item?.memory_on ?? true });
  const fail = el('p', { class: 'error', role: 'status' });
  const save = button(tr("Сохранить"), { class: 'btn btn-accent' });
  const dialog = openDialog(host, { id: 'chat-project-editor', title: item ? tr("Настройки проекта") : tr("Новый проект"),
    body: [field(tr("Название"), name), field(tr("Описание"), description), field(tr("Инструкции для диалогов"), context),
      el('label', { class: 'row' }, enabled, tr("Использовать память проекта")), fail], actions: [save] });
  save.addEventListener('click', async () => {
    if (!name.reportValidity()) return;
    save.disabled = true;
    try {
      const result = await api(item ? 'PUT' : 'POST', item ? `${PROJECTS_API}/${item.id}` : PROJECTS_API,
        { name: name.value, description: description.value, context: context.value, memory_on: enabled.checked });
      dialog.close();
      done(result);
    } catch (err) {
      fail.textContent = words(err);
      save.disabled = false;
    }
  });
}

export function projectMemory(host, item) {
  const base = `${PROJECTS_API}/${item.id}/memory`;
  const list = el('ul', { class: 'project-memory-list' });
  const fail = el('p', { class: 'error', role: 'status' });
  const input = el('textarea', { class: 'input', rows: '2', maxlength: '500' });
  const add = button(tr("Запомнить"), { class: 'btn btn-accent' });
  const dialog = openDialog(host, { id: 'chat-project-memory', title: tr("Память проекта"),
    body: [list, field(tr("Запись памяти"), input), fail], actions: [add] });
  async function refresh() {
    const { items } = await api('GET', base);
    if (!dialog.open) return;
    list.replaceChildren(...items.map(({ id, text }) =>
      el('li', { class: 'row' }, el('span', {}, text),
        button(tr("Удалить"), { class: 'btn btn-sm btn-danger' },
          () => act(() => api('DELETE', `${base}/${id}`))))));
  }
  async function act(work) {
    fail.textContent = '';
    add.disabled = true;
    try {
      await work();
      await refresh();
    } catch (err) {
      fail.textContent = words(err);
    } finally {
      add.disabled = false;
    }
  }
  add.addEventListener('click', () => act(async () => {
    await api('POST', base, { text: input.value });
    input.value = '';
  }));
  act(async () => {});
}

export function chooseProject(host, title, items, action) {
  const select = el('select', { class: 'input' }, ...items.map((item) =>
    el('option', { value: item.id }, projectName(item))));
  const fail = el('p', { class: 'error', role: 'status' });
  const save = button(title, { class: 'btn btn-accent', disabled: !items.length || null });
  const dialog = openDialog(host, { id: 'choose-chat-project', title,
    body: [field(tr("Проект"), select), fail], actions: [save] });
  save.addEventListener('click', async () => {
    save.disabled = true;
    try {
      await action(select.value);
      dialog.close();
    } catch (err) {
      fail.textContent = words(err);
      save.disabled = false;
    }
  });
}

export function projectFilePicker(host, item, pick) {
  const base = `${PROJECTS_API}/${item.id}/files`;
  const nav = el('div', { class: 'row' });
  const list = el('div', { class: 'project-file-picker' });
  const fail = el('p', { class: 'error', role: 'status' });
  const dialog = openDialog(host, { id: 'project-file-picker', title: tr("Файлы проекта"), body: [nav, list, fail] });
  const folders = [];
  let version = 0;

  async function load() {
    const mine = ++version;
    const parent = folders.at(-1)?.id;
    nav.replaceChildren(button(tr("К началу"), { class: 'btn btn-sm', disabled: !parent }, () => {
      folders.length = 0;
      load();
    }), ...folders.map((entry, i) => button(entry.name, { class: 'btn btn-sm' }, () => {
      folders.length = i + 1;
      load();
    })));
    list.replaceChildren();
    fail.textContent = '';
    try {
      const { entries } = await api('GET', parent ? `${base}?parent=${parent}` : base);
      if (!dialog.open || mine !== version) return;
      const choices = entries.filter((entry) => !entry.from_chat);
      list.replaceChildren(...(choices.length ? choices.map((entry) => button(entry.name, { class: 'btn' }, async (event) => {
        if (entry.dir) {
          folders.push(entry);
          load();
          return;
        }
        const control = event.currentTarget;
        control.disabled = true;
        try {
          const response = await fetch(entry.download, { credentials: 'same-origin' });
          if (!response.ok) throw new Error(tr("Не удалось открыть файл"));
          const blob = await response.blob();
          if (!dialog.open || mine !== version) return;
          pick(new File([blob], entry.name, { type: blob.type }));
          dialog.close();
        } catch (err) {
          if (dialog.open && mine === version) fail.textContent = words(err);
        } finally {
          control.disabled = false;
        }
      })) : [el('p', { class: 'muted' }, tr("Папка пуста"))]));
    } catch (err) {
      if (dialog.open && mine === version) fail.textContent = words(err);
    }
  }
  load();
}

function shortDateTime(stamp) {
  return new Intl.DateTimeFormat('ru-RU', { timeZone: timeZone(), day: '2-digit', month: '2-digit', year: '2-digit',
    hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }).format(new Date(stamp * 1000));
}

export function projectsPanel({ user, select, create, failed = () => {} }) {
  const rows = el('ul', { class: 'code-projects project-list' });
  const orderKey = `studio-chat-project-sort:${user}`;
  const options = new Map([
    ['modified', tr("По дате изменения")], ['last-message', tr("По последнему сообщению")],
    ['name', tr("По имени")], ['count', tr("По числу открытых вкладок")],
  ]);
  const activityLabels = {
    running: (n) => tr("В работе: {0}", n),
    asking: (n) => tr("Требуют вашего ответа: {0}", n),
    unread: (n) => tr("Завершены, не прочитаны: {0}", n),
  };
  let order = 'modified';
  try {
    const saved = localStorage.getItem(orderKey);
    if (options.has(saved)) order = saved;
  } catch { /* Сортировка доступна и без хранилища. */ }

  const sortText = el('span', { class: 'code-project-sort-text' }, options.get(order));
  const sort = button('', { id: 'chat-project-sort', class: 'input code-project-sort', 'aria-label': tr("Сортировка проектов") });
  sort.append(sortText);
  const sortOptions = el('fieldset', { class: 'code-project-sort-options' }, el('legend', {}, tr("Сортировка")));
  const sortMenu = el('div', { class: 'code-project-sort-menu' }, sortOptions);
  const popup = popupPanel(sort, sortMenu, { label: tr("Сортировка проектов"), side: 'above', followViewport: true });
  for (const [value, text] of options) {
    const radio = el('input', { type: 'radio', name: 'chat-project-order', value, checked: order === value });
    radio.addEventListener('change', () => {
      order = value;
      try { localStorage.setItem(orderKey, value); } catch { /* Хранилище закрыто. */ }
      sortText.textContent = text;
      render();
      popup.close(true);
    });
    sortOptions.append(el('label', { class: 'code-project-sort-option' }, radio, el('span', {}, text)));
  }
  const add = button('', { class: 'btn project-create code-project-create-button', 'aria-label': tr("Новый проект"),
    title: tr("Новый проект"), 'aria-haspopup': 'dialog' }, create);
  add.append(icon('plus'), el('span', { class: 'code-project-create-label' }, tr("Новый проект")));
  const node = el('aside', { id: 'chats', class: 'code-panel', 'aria-label': tr("Проекты") },
    el('div', { class: 'code-panel-body' }, rows), el('div', { class: 'code-panel-footer' }, add, sort, sortMenu));
  let projects = [], current = null, activity = new Map(), tabs = new Map(), drawn = null;

  function render() {
    const updatedOf = (item) => activity.get(item.id)?.updated || item.created || 0;
    const lastMessageOf = (item) => activity.get(item.id)?.lastMessage ?? 0;
    const countOf = (item) => tabs.get(item.id) || 0;
    const valueOf = { modified: updatedOf, 'last-message': lastMessageOf, count: countOf }[order];
    const byName = (a, b) => projectName(a).localeCompare(projectName(b), undefined, { numeric: true });
    const sorted = [...projects].sort((a, b) => Number(b.inbox) - Number(a.inbox)
      || Number(!!b.pinned) - Number(!!a.pinned)
      || (valueOf ? valueOf(b) - valueOf(a) : 0) || byName(a, b));
    const signature = JSON.stringify([order, ...sorted.map((item) =>
      [item.id, item.name, item.inbox, item.pinned, item.role, item.member_count, item.id === current?.id, activity.get(item.id), countOf(item)])]);
    if (signature === drawn) return;
    drawn = signature;
    rows.replaceChildren(...sorted.map((item) => {
      const name = projectName(item);
      const count = countOf(item);
      const stamp = order === 'last-message' ? lastMessageOf(item) : updatedOf(item);
      const details = activity.get(item.id);
      const badges = Object.entries(activityLabels).map(([kind, label]) => {
        const total = details?.[kind] || 0;
        return total ? el('span', { class: `code-project-state ${kind}`, title: label(total),
          'aria-label': label(total) }, String(total)) : null;
      });
      const link = el('a', { href: `#/chat?p=${item.id}`, class: 'code-project-name',
        'aria-current': item.id === current?.id ? 'page' : null, title: name }, name);
      const pin = item.inbox ? null : el('button', { type: 'button', class: 'icon-btn code-project-pin',
        title: item.pinned ? tr("Открепить проект") : tr("Закрепить проект"),
        'aria-label': tr("Закрепить проект {0}", name), 'aria-pressed': String(!!item.pinned) }, icon('star'));
      pin?.addEventListener('click', async () => {
        const focused = document.activeElement === pin;
        pin.disabled = true;
        try {
          const result = await api('PUT', `${PROJECTS_API}/${encodeURIComponent(item.id)}/pin`, { pinned: !item.pinned });
          const project = projects.find((entry) => entry.id === item.id);
          if (project) project.pinned = result.pinned;
          render();
          if (focused && document.activeElement === document.body) {
            rows.querySelector(`[data-pid="${CSS.escape(item.id)}"] .code-project-pin`)?.focus({ preventScroll: true });
          }
        } catch (error) {
          failed(error);
        } finally {
          pin.disabled = false;
        }
      });
      const row = el('div', { class: 'code-project project-link', 'aria-current': item.id === current?.id ? 'page' : null },
      el('span', { class: 'code-project-heading' },
        el('span', { class: 'code-project-title' }, link),
        ...badges, count ? el('span', { class: 'code-project-count', title: tr("Открыто вкладок: {0}", count) }, String(count)) : null, pin),
      item.inbox ? el('span', { class: 'project-system-label' }, tr("Служебный проект")) : null,
      stamp ? el('span', { class: 'code-project-summary code-project-modified' }, shortDateTime(stamp)) : null,
      item.role || item.member_count ? el('span', { class: 'code-project-shared' }, tr("Общий доступ")) : null);
      link.addEventListener('click', (event) => {
        if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        select(item.id);
      });
      row.addEventListener('click', (event) => {
        if (event.target.closest('a, button') || window.getSelection()?.toString()) return;
        link.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true, view: window,
          ctrlKey: event.ctrlKey, metaKey: event.metaKey, shiftKey: event.shiftKey, altKey: event.altKey }));
      });
      return el('li', { 'data-pid': item.id, 'data-inbox': item.inbox ? 'true' : null }, row);
    }));
  }

  return { node, paint(items, selected, chats, openCounts, stateOf) {
    projects = items;
    current = selected;
    tabs = openCounts;
    activity = new Map();
    for (const chat of chats) {
      const stats = activity.get(chat.project_id) || { updated: 0, lastMessage: 0, running: 0, asking: 0, unread: 0 };
      stats.updated = Math.max(stats.updated, chat.updated);
      if (Number.isFinite(chat.last_message_at)) stats.lastMessage = Math.max(stats.lastMessage, chat.last_message_at);
      const state = stateOf(chat);
      if (state) stats[state]++;
      activity.set(chat.project_id, stats);
    }
    render();
  }, close: () => popup.close() };
}
