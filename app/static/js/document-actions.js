import { indexedWorkbook } from './table-analysis.js';
import { compareDialog, sourceLines } from './knowledge-compare.js';
import { api } from './api.js';
import { tr } from './i18n.js';
import { button, computerPin, el, field, openDialog, words } from './ui.js';

const action = (label, run) => button(label, { class: 'btn btn-sm', type: 'button' }, run);

export function shareProjectItem(host, entry, refresh) {
  const audience = el('select', { class: 'input' },
    el('option', { value: 'users' }, tr("Пользователи Studio")),
    el('option', { value: 'selected' }, tr("Указанные коллеги")),
    el('option', { value: 'public' }, tr("Любой по ссылке")));
  const logins = el('input', { class: 'input', autocomplete: 'off' });
  const people = field(tr("Логины через запятую"), logins);
  audience.onchange = () => { people.hidden = audience.value !== 'selected'; };
  audience.onchange();
  const hours = el('input', { class: 'input', type: 'number', min: 1, max: 2160, value: 24 });
  const limit = el('input', { class: 'input', type: 'number', min: 1, max: 10000 });
  const password = el('input', { class: 'input', type: 'password', autocomplete: 'new-password', maxlength: 128 });
  const url = el('input', { class: 'input', readonly: true, hidden: true });
  const note = el('div', { role: 'status' });
  const make = action(tr("Создать ссылку"), async () => {
    make.disabled = true;
    try {
      if (!url.value) {
        const result = await api('POST', '/api/my-files/project-links', { item: entry.id, hours: +hours.value,
          limit: limit.value ? +limit.value : null, password: password.value, audience: audience.value,
          logins: logins.value.split(',').map(s => s.trim()).filter(Boolean) });
        url.value = result.url;
        url.hidden = false;
        controls.hidden = true;
        password.value = '';
        make.textContent = tr("Копировать");
        refresh?.();
      }
      url.select();
      await navigator.clipboard.writeText(url.value);
      note.textContent = tr("Скопировано");
    } catch (e) { note.textContent = words(e); }
    finally { make.disabled = false; }
  });
  const controls = el('div', {}, field(tr("Кому доступно"), audience), people,
    field(tr("Срок в часах"), hours),
    field(tr("Лимит скачиваний (необязательно)"), limit),
    field(tr("Пароль ссылки (необязательно)"), password));
  openDialog(host, { id: 'project-link', title: entry.name, cancelText: tr("Закрыть"), actions: [make],
    body: [entry.dir ? el('p', {}, tr("Новые файлы в папке тоже будут доступны. Видны только ваши файлы без защиты.")) : null, controls, url, note] });
}

export function evidence(text, id) {
  const node = el('pre', { class: 'kb-source-text' });
  const parts = text.split(/⟦•••• (\d+)⟧/g);
  parts.forEach((value, i) => {
    if (!(i % 2)) return node.append(value);
    let listeners, observer, timer;
    const hide = () => {
      clearTimeout(timer);
      listeners?.abort();
      observer?.disconnect();
      control.textContent = '••••';
      control.setAttribute('aria-pressed', 'false');
    };
    const control = action('••••', async () => {
      if (control.getAttribute('aria-pressed') === 'true') return hide();
      control.disabled = true;
      listeners = new AbortController();
      const { signal } = listeners;
      for (const name of ['visibilitychange', 'studio-locked', 'studio-sections-locked']) {
        document.addEventListener(name, hide, { signal });
      }
      control.closest('dialog')?.addEventListener('close', hide, { signal });
      observer = new MutationObserver(() => { if (!control.isConnected) hide(); });
      observer.observe(document.body, { childList: true, subtree: true });
      try {
        const result = await api('POST', `/api/knowledge/documents/${encodeURIComponent(id)}/show/${value}`);
        if (signal.aborted || !control.isConnected || document.hidden) return hide();
        control.textContent = result.value;
        control.setAttribute('aria-pressed', 'true');
        timer = setTimeout(hide, result.seconds * 1000);
      } catch (err) { hide(); if (control.isConnected) control.title = words(err); }
      finally { control.disabled = false; }
    });
    control.title = tr("Показать на 120 секунд или скрыть");
    node.append(control);
  });
  return node;
}

export function compareKnowledge(host) {
  compareDialog(host, (doc, phrase) => documentButton(doc.id, doc.name, 'kb-source', phrase));
}

export function knowledgeDocuments(host, { id, title }) {
  const search = el('input', { type: 'search', class: 'input' });
  const list = el('div', { class: 'project-file-picker', role: 'status' }, '…');
  const dialog = openDialog(host, { id: 'quick-knowledge', title, lockSection: 'chat',
    body: [field(tr("Поиск по базе и названию документа"), search), list], cancelText: tr("Закрыть") });
  api('GET', '/api/knowledge').then(({ items }) => {
    if (!dialog.open) return;
    if (id === 'kb-source' && items.some(base => base.documents.length)) {
      list.before(action(tr("Сверить документы"), () => compareKnowledge(dialog)));
    }
    function paint() {
      const query = search.value.toLowerCase().trim();
      const rows = [];
      for (const base of items) {
        const docs = base.documents.filter(doc => `${base.name} ${doc.name}`.toLowerCase().includes(query));
        if (docs.length) rows.push(el('strong', {}, base.name), ...docs.map(doc => documentButton(doc.id, doc.name, id)));
      }
      list.replaceChildren(...(rows.length ? rows : [el('p', { class: 'muted' }, tr("Документы не найдены"))]));
      if (!items.length) list.append(el('a', { class: 'btn', href: '#/settings/chat' }, tr("Открыть настройки")));
    }
    search.oninput = paint;
    paint();
  }).catch(e => { list.textContent = words(e); });
}

export function documentButton(id, label = tr("Весь документ"), mode = '', phrase = '') {
  return action(label, async (event) => {
    const box = el('div', { role: 'status' }, '…');
    const dialog = openDialog(event.currentTarget.parentElement, { id: 'kb-record', lockSection: 'chat', title: label, body: [box], cancelText: tr("Закрыть") });
    const path = `/api/knowledge/documents/${encodeURIComponent(id)}`;
    try {
      const result = await api('GET', path);
      if (!dialog.isConnected || !dialog.open) return;
      box.replaceChildren(el('b', {}, result.name), el('p', { class: 'muted small' }, 'ID · ' + id));
      if (mode === 'kb-file' && !result.original) box.append(el('p', {}, tr("Оригинал этого документа недоступен.")));
      if (result.original) box.append(el('a', { class: 'btn', href: path + '/original', download: '' }, tr("Скачать")));
      if (mode === 'kb-password' && !result.masked) box.append(el('p', {}, tr("Скрытых полей в документе нет.")));
      if (result.masked) box.append(el('p', {}, tr("Значения скрыты. Нажмите на плашку, чтобы увидеть на 120 секунд.")));
      if (result.name.toLowerCase().endsWith('.xlsx') && !['kb-file', 'kb-password'].includes(mode)) indexedWorkbook(box, path);
      if (!['kb-file', 'kb-password'].includes(mode)) {
        const find = el('input', { type: 'search', class: 'input', autocomplete: 'off', value: phrase });
        const nearby = el('input', { type: 'checkbox' });
        const count = el('span', { class: 'muted small' });
        const excerpt = el('div');
        nearby.onchange = find.oninput = () => {
          const { text, hits } = sourceLines(result.text, find.value, nearby.checked);
          count.textContent = find.value.trim() ? tr("Строк с совпадениями: {0}", hits) : '';
          excerpt.replaceChildren(evidence(text || tr("Совпадений нет"), id));
        };
        box.append(field(tr("Найти строки в источнике"), find),
          el('div', { class: 'row' }, el('label', { class: 'check' }, nearby, tr("Соседние строки")), count), excerpt);
        find.oninput();
      } else if (mode === 'kb-password') {
        const text = result.text.split('\n').filter(line => line.includes('⟦••••')).join('\n');
        if (text) box.append(evidence(text, id));
      }
    } catch (e) { box.textContent = words(e); }
  });
}

export function records(host, mode, params) {
  const box = el('div', { class: 'tool-records' });
  const summary = el('div', { class: 'muted small' });
  const network = el('div');
  const edges = new Map();
  let totals;
  function summaryCounts() {
    summary.textContent = [tr("За 7 дней") + ' · ' + totals.week, tr("Просрочено") + ' · ' + totals.overdue,
      tr("Не разобрано документов") + ' · ' + totals.pending].join(' / ');
  }
  function follow(value) {
    host.replaceChildren();
    records(host, mode, { ...params, query: value }).catch(e => { host.textContent = words(e); });
  }
  function connections(items) {
    for (const item of items) {
      for (const [type, values] of [['person', item.people], ['object', item.objects]]) {
        for (const value of values) {
          const key = type + ':' + value.toLocaleLowerCase();
          if (!edges.has(key)) edges.set(key, { type, value, docs: new Map() });
          edges.get(key).docs.set(item.id, item);
        }
      }
    }
    const rows = [...edges.values()].sort((a, b) => b.docs.size - a.docs.size);
    network.replaceChildren(...rows.map(({ type, value, docs }) => {
      const sources = [...docs.values()];
      const dates = sources.map(item => item.date).sort();
      const label = (type === 'person' ? tr("Люди") : tr("Объекты")) + ' · ' + value;
      return el('details', {}, el('summary', {}, params.query + ' → ' + label + ' · ' + docs.size),
        el('p', {}, dates[0] + ' – ' + dates.at(-1)), type === 'person' ? action(value, () => follow(value)) : null,
        ...sources.map(item => el('div', {}, documentButton(item.id, item.name), el('p', {}, item.text))));
    }));
  }
  let list = box;
  if (mode === 'meetings') {
    list = el('tbody');
    const header = [tr("Дата"), tr("Встреча"), tr("Источник")];
    box.append(el('div', { class: 'tool-table', tabindex: 0 }, el('table', {},
      el('thead', {}, el('tr', {}, ...header.map(name => el('th', {}, name)))), list)));
  }
  // При смене статуса оставляем строки на месте. Сервер применяет фильтр до
  // пропуска строк, поэтому учитываем только оставшиеся в том же отборе.
  function offsetOfList() {
    if (mode !== 'deadlines' || !params.status || params.status === 'all') return list.childElementCount;
    return list.querySelectorAll(params.status === 'done' ? '.check input:checked' : '.check input:not(:checked)').length;
  }
  const more = action(tr("Ещё"), async () => {
    try { await load(offsetOfList()); }
    catch (e) { more.disabled = false; more.textContent = words(e); }
  });
  async function load(offset) {
    more.disabled = true;
    if (mode === 'deadlines') box.inert = true;
    let data;
    try {
      data = await api('POST', '/api/knowledge/records', { mode, stable_order: mode === 'deadlines', ...params, offset });
    } finally { box.inert = false; }
    if (mode === 'deadlines') {
      totals = { week: data.week, overdue: data.overdue, pending: data.pending };
      summaryCounts();
    }
    if (!offset) {
      if (mode === 'person' || mode === 'connections') {
        summary.append(el('p', {}, tr("Совпадений") + ' · ' + data.total));
        if (data.candidates?.length > 1) summary.append(el('p', {}, tr("Возможны однофамильцы") + ' · ' + data.candidates.join(', ')));
      }
    }
    if (mode === 'connections') connections(data.items);
    for (const item of data.items) {
      if (mode === 'meetings') {
        list.append(el('tr', {}, el('td', {}, (item.approximate ? '≈ ' : '') + item.date), el('td', {}, item.text,
          el('p', {}, [...item.people, ...item.objects].join(' · '))),
          el('td', {}, item.base, ' ', documentButton(item.id, item.name))));
        continue;
      }
      const row = el('div', { class: 'block' },
        el('div', { class: 'row' }, item.date || '', item.base, documentButton(item.id, item.name),
          item.location ? ' · ' + tr("Строка") + ' ' + item.location : ''),
        el('p', {}, item.text));
      if (item.count != null) row.append(tr("Совпадений") + ' · ' + item.count);
      for (const [label, entries] of [[tr("Люди"), item.people],
        [tr("Объекты"), item.objects], [tr("Встречи"), item.meetings]]) {
        if (entries?.length) row.append(el('div', {}, el('b', {}, label), ' · ', ...entries.map(value =>
          mode === 'connections' && entries === item.people ? action(value, () => follow(value)) : ' ' + value)));
      }
      if (mode === 'deadlines') {
        row.append(el('span', {}, tr("Дней до срока") + ' · ' + item.days));
        const check = el('input', { type: 'checkbox', checked: item.done, disabled: params.shared && !data.may_mark_shared });
        const status = el('span');
        const paint = () => { status.textContent = check.checked ? tr("Выполнено")
          : item.overdue ? tr("Просрочено") : tr("В работе"); };
        paint();
        check.onchange = async () => {
          check.disabled = true;
          more.disabled = true;
          try {
            await api('PUT', `/api/knowledge/documents/${item.id}/deadline`, { key: item.key, done: check.checked, shared: !!params.shared });
            const delta = check.checked ? -1 : 1;
            if (item.days < 0) totals.overdue += delta;
            else if (item.days < 7) totals.week += delta;
            summaryCounts();
            paint();
          } catch (err) { check.checked = !check.checked; status.textContent = words(err); }
          finally {
            check.disabled = false;
            more.disabled = !!box.querySelector('.check input:disabled');
          }
        };
        row.append(el('label', { class: 'check' }, check, status));
      }
      box.append(row);
    }
    more.hidden = offsetOfList() >= data.total;
    more.disabled = false;
    if (!data.total && !list.childElementCount) {
      list.replaceChildren();
      box.append(el('p', {}, tr("Совпадений нет")));
    }
  }
  host.append(summary, network, box, more);
  return load(0);
}

export function printText(text) {
  const win = window.open('', '_blank');
  if (!win) throw new Error(tr("Разрешите всплывающие окна"));
  win.opener = null;
  const pre = win.document.createElement('pre');
  pre.style.whiteSpace = 'pre-wrap';
  pre.style.overflowWrap = 'anywhere';
  pre.textContent = text;
  win.document.body.append(pre);
  win.print();
  win.close();
}

export function printFile(file) {
  if (/\.txt$/i.test(file.name)) return file.text().then(printText);
  const win = window.open('', '_blank');
  if (!win) throw new Error(tr("Разрешите всплывающие окна"));
  win.opener = null;
  const pdf = /\.pdf$/i.test(file.name);
  const type = pdf ? 'application/pdf' : /\.png$/i.test(file.name) ? 'image/png' : 'image/jpeg';
  const url = URL.createObjectURL(new Blob([file], { type }));
  setTimeout(() => URL.revokeObjectURL(url), 300000);
  if (pdf) {
    win.location.replace(url);
  } else {
    const image = win.document.createElement('img');
    image.style.maxWidth = '100%';
    image.onload = () => { win.print(); win.close(); };
    image.src = url;
    win.document.body.append(image);
  }
}

export function chooseComputerFiles(host, attached) {
  const input = el('input', { class: 'input', type: 'file', multiple: true });
  const send = files => {
    if (!files.length) return;
    dialog.close();
    computer(host, files.map(file => ({ name: file.name, blob: file })), files.length > 1 ? 'playlist' : '');
  };
  input.onchange = () => send([...input.files]);
  const dialog = openDialog(host, { id: 'quick-computer', title: tr("Отправить файл или плейлист на ПК"),
    body: [attached.length ? action(tr("Взять вложения чата"), () => send(attached)) : null,
      field(tr("Выбрать файлы"), input), el('p', {}, tr("Для готовых результатов нажмите «На ПК» у файла или списка роликов.")),
      el('div', { class: 'row' },
        el('a', { class: 'btn', href: '#/myfiles' }, tr("Мои файлы")),
        el('a', { class: 'btn', href: '#/media/download' }, tr("Медиа")))] });
}

export function computer(host, files, folder = '') {
  const machine = el('select', { class: 'input' });
  const project = el('select', { class: 'input' });
  const target = el('input', { class: 'input', value: folder });
  const note = el('p', { role: 'status' }, '…');
  const controller = new AbortController();
  const { signal } = controller;
  const send = action(tr("Отправить"), async () => {
    const base = `/api/code/agents/${machine.value}/projects/${encodeURIComponent(project.value)}/files`;
    const dir = target.value.trim();
    if (/[\\/:]/.test(dir) || dir === '.' || dir === '..') {
      note.textContent = tr("Нужно имя папки без пути");
      return;
    }
    let sent = 0, skipped = 0;
    const summary = () => tr("Отправлено {0}, пропущено {1}", sent, skipped);
    machine.disabled = project.disabled = target.disabled = send.disabled = true;
    try {
      if (dir) {
        try { await api('POST', base + '/operate', { operation: 'create_dir', path: dir }, { signal }); }
        catch (e) { if (e.code !== 'exists') throw e; }
      }
      for (const file of files) {
        const name = file.name.split('/').pop();
        if (!name || /[\\:]/.test(name) || name === '..' || name === '.') throw new Error(name);
        const reply = !file.blob && await api('GET', file.href, undefined, { signal });
        const blob = file.blob || (reply instanceof Response ? await reply.blob() : new Blob([JSON.stringify(reply)]));
        try {
          const headers = { 'content-type': 'application/octet-stream',
            'x-studio-name': encodeURIComponent(dir ? dir + '/' + name : name) };
          if (blob.size <= 10 * 1024 * 1024) await api('PUT', base + '/upload', blob, { signal, headers });
          else {
            headers['x-studio-transfer'] = crypto.randomUUID().replaceAll('-', '');
            const chunk = 4 * 1024 * 1024;
            for (let offset = 0; offset < blob.size; offset += chunk) {
              const end = Math.min(offset + chunk, blob.size);
              headers['content-range'] = `bytes ${offset}-${end-1}/${blob.size}`;
              await api('PUT', base + '/upload', blob.slice(offset, end), { signal, headers });
              note.textContent = `${summary()} · ${Math.round(100 * end/blob.size)}%`;
            }
          }
          sent++;
        } catch (e) { if (e.code !== 'exists') throw e; skipped++; }
        note.textContent = summary();
      }
    } catch (err) { note.textContent = summary() + ' · ' + words(err); }
    finally { machine.disabled = project.disabled = target.disabled = send.disabled = false; }
  });
  send.disabled = true;
  const pin = computerPin({ 'aria-label': tr("PIN компьютера") });
  const unlock = el('div', { class: 'row', hidden: true }, pin, action(tr("Открыть"), () => load(pin.value)));
  const dialog = openDialog(host, { id: 'send-computer', title: tr("На рабочий ПК"),
    body: [el('p', {}, files.length === 1 ? files[0].name : tr("Файлов") + ' · ' + files.length),
      field(tr("Компьютер"), machine), unlock, field(tr("Проект"), project),
      field(tr("Подпапка (совпадения пропускаются)"), target), note], actions: [send] });
  dialog.addEventListener('close', () => controller.abort());
  machine.onchange = () => load(null);
  async function load(value) {
    const id = machine.value;
    pin.value = '';
    unlock.hidden = true;
    send.disabled = true;
    project.replaceChildren();
    try {
      await api('POST', `/api/code/agents/${id}/open`, { pin: value }, { signal });
      const list = await api('GET', `/api/code/agents/${id}/projects`, undefined, { signal });
      if (machine.value !== id) return;
      for (const p of list.items) project.append(el('option', { value: p.pid }, p.name));
      send.disabled = !project.value;
      note.textContent = project.value ? '' : tr("Нет доступных проектов");
    } catch (e) {
      if (machine.value === id) {
        note.textContent = words(e);
        unlock.hidden = value == null && e.code !== 'pin_needed';
      }
    }
  }
  api('GET', '/api/agents', undefined, { signal }).then(({ items }) => {
    for (const pc of items) if (pc.online && pc.file_upload && !pc.shared) machine.append(el('option', { value: pc.id }, pc.name));
    if (machine.value) machine.onchange();
    else note.textContent = tr("Нет подключённых компьютеров с загрузкой файлов");
  }).catch(e => { note.textContent = words(e); });
}
