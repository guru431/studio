import { api } from './api.js';
import { language, tr } from './i18n.js';
import { button, computerPin, el, field, openDialog, words } from './ui.js';

export const local = (ru, en) => language() === 'en' ? en : ru;
const action = (label, run) => button(label, { class: 'btn btn-sm', type: 'button' }, run);

export function shareProjectItem(host, entry, refresh) {
  const audience = el('select', { class: 'input' },
    el('option', { value: 'users' }, local('Пользователи Studio', 'Studio users')),
    el('option', { value: 'selected' }, local('Указанные коллеги', 'Selected users')),
    el('option', { value: 'public' }, local('Любой по ссылке', 'Anyone with the link')));
  const logins = el('input', { class: 'input', autocomplete: 'off' });
  const people = field(local('Логины через запятую', 'Logins separated by commas'), logins);
  audience.onchange = () => { people.hidden = audience.value !== 'selected'; };
  audience.onchange();
  const hours = el('input', { class: 'input', type: 'number', min: 1, max: 2160, value: 24 });
  const limit = el('input', { class: 'input', type: 'number', min: 1, max: 10000 });
  const password = el('input', { class: 'input', type: 'password', autocomplete: 'new-password', maxlength: 128 });
  const url = el('input', { class: 'input', readonly: true, hidden: true });
  const note = el('div', { role: 'status' });
  const make = action(local('Создать ссылку', 'Create link'), async () => {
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
  const controls = el('div', {}, field(local('Кому доступно', 'Audience'), audience), people,
    field(local('Срок в часах', 'Hours until expiry'), hours),
    field(local('Лимит скачиваний (необязательно)', 'Download limit (optional)'), limit),
    field(local('Пароль ссылки (необязательно)', 'Link password (optional)'), password));
  openDialog(host, { id: 'project-link', title: entry.name, cancelText: tr("Закрыть"), actions: [make],
    body: [entry.dir ? el('p', {}, local('Новые файлы в папке тоже будут доступны. Видны только ваши файлы без защиты.',
      'Future files will also be shared. Only your own unprotected files are eligible.')) : null, controls, url, note] });
}

export function evidence(text, id) {
  const node = el('pre', { class: 'kb-source-text' });
  const parts = text.split(/⟦•••• (\d+)⟧/g);
  parts.forEach((value, i) => {
    if (!(i % 2)) return node.append(value);
    const hide = () => {
      clearTimeout(timer);
      control.textContent = '••••';
      control.setAttribute('aria-pressed', 'false');
      document.removeEventListener('visibilitychange', hide);
    };
    let timer;
    const control = action('••••', async () => {
      if (control.getAttribute('aria-pressed') === 'true') return hide();
      control.disabled = true;
      try {
        const result = await api('POST', `/api/knowledge/documents/${encodeURIComponent(id)}/show/${value}`);
        if (!control.isConnected || document.hidden) return;
        control.textContent = result.value;
        control.setAttribute('aria-pressed', 'true');
        timer = setTimeout(hide, result.seconds * 1000);
        document.addEventListener('visibilitychange', hide);
        control.closest('dialog')?.addEventListener('close', hide, { once: true });
      } catch (err) { control.textContent = words(err); }
      finally { control.disabled = false; }
    });
    control.title = local('Показать на 120 секунд или скрыть', 'Show for 120 seconds or hide');
    node.append(control);
  });
  return node;
}

export function knowledgeDocuments(host, { id, title }) {
  const search = el('input', { type: 'search', class: 'input' });
  const list = el('div', { class: 'project-file-picker', role: 'status' }, '…');
  const dialog = openDialog(host, { id: 'quick-knowledge', title,
    body: [field(tr("Поиск по базе и названию документа"), search), list], cancelText: tr("Закрыть") });
  api('GET', '/api/knowledge').then(({ items }) => {
    if (!dialog.open) return;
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

export function documentButton(id, label = local('Весь документ', 'Full document'), mode = '') {
  return action(label, async () => {
    const box = el('div', { role: 'status' }, '…');
    const dialog = openDialog(document.body, { id: 'kb-record', title: label, body: [box], cancelText: tr("Закрыть") });
    const path = `/api/knowledge/documents/${encodeURIComponent(id)}`;
    try {
      const result = await api('GET', path);
      if (!dialog.open) return;
      box.replaceChildren(el('b', {}, result.name));
      if (mode === 'kb-file' && !result.original) box.append(el('p', {}, tr("Оригинал этого документа недоступен.")));
      if (result.original) box.append(el('a', { class: 'btn', href: path + '/original', download: '' }, tr("Скачать")));
      if (mode === 'kb-password' && !result.masked) box.append(el('p', {}, tr("Скрытых полей в документе нет.")));
      if (result.masked) box.append(el('p', {}, local('Значения скрыты. Нажмите на плашку, чтобы увидеть на 120 секунд.',
        'Values are masked. Click to reveal for 120 seconds.')));
      if (mode === 'kb-source') {
        const find = el('input', { type: 'search', class: 'input' });
        const excerpt = el('div');
        find.oninput = () => {
          const term = find.value.trim().toLowerCase();
          const text = term ? result.text.split('\n').filter(line => line.toLowerCase().includes(term)).join('\n') : result.text;
          excerpt.replaceChildren(evidence(text || local('Совпадений нет', 'No matches'), id));
        };
        box.append(field(tr("Найти строки в источнике"), find), excerpt);
        find.oninput();
      } else if (mode !== 'kb-file') {
        const text = mode === 'kb-password' ? result.text.split('\n').filter(line => line.includes('⟦••••')).join('\n') : result.text;
        if (text) box.append(evidence(text, id));
      }
    } catch (e) { box.textContent = words(e); }
  });
}

export function records(host, mode, params) {
  const box = el('div', { class: 'tool-records' });
  let list = box;
  if (mode === 'meetings') {
    list = el('tbody');
    const header = [local('Дата', 'Date'), local('Встреча', 'Meeting'), local('Источник', 'Source')];
    box.append(el('div', { class: 'tool-table', tabindex: 0 }, el('table', {},
      el('thead', {}, el('tr', {}, ...header.map(name => el('th', {}, name)))), list)));
  }
  const more = action(tr("Ещё"), async () => {
    try { await load(list.childElementCount); }
    catch (e) { more.disabled = false; more.textContent = words(e); }
  });
  async function load(offset) {
    more.disabled = true;
    const data = await api('POST', '/api/knowledge/records', { mode, stable_order: mode === 'deadlines', ...params, offset });
    for (const item of data.items) {
      if (mode === 'meetings') {
        list.append(el('tr', {}, el('td', {}, item.date), el('td', {}, item.text),
          el('td', {}, item.base, ' ', documentButton(item.id, item.name))));
        continue;
      }
      const row = el('div', { class: 'block' },
        el('div', { class: 'row' }, item.date || '', item.base, documentButton(item.id, item.name)),
        el('p', {}, item.text));
      if (item.count != null) row.append(local('Совпадений', 'Matches') + ' · ' + item.count);
      for (const [label, entries] of [[local('Люди', 'People'), item.people],
        [local('Объекты', 'Sites'), item.objects], [local('Встречи', 'Meetings'), item.meetings]]) {
        if (entries?.length) row.append(el('div', {}, el('b', {}, label), ' · ', entries.join(', ')));
      }
      if (mode === 'deadlines') {
        const check = el('input', { type: 'checkbox', checked: item.done });
        const status = el('span');
        const paint = () => { status.textContent = check.checked ? local('Выполнено', 'Done')
          : item.overdue ? local('Просрочено', 'Overdue') : local('В работе', 'Pending'); };
        paint();
        check.onchange = async () => {
          check.disabled = true;
          try {
            await api('PUT', `/api/knowledge/documents/${item.id}/deadline`, { key: item.key, done: check.checked });
            paint();
          } catch (err) { check.checked = !check.checked; status.textContent = words(err); }
          finally { check.disabled = false; }
        };
        row.append(el('label', { class: 'check' }, check, status));
      }
      box.append(row);
    }
    more.hidden = list.childElementCount >= data.total;
    more.disabled = false;
    if (!data.total) box.textContent = local('Совпадений нет', 'No matches');
  }
  host.append(box, more);
  return load(0);
}

export function printText(text) {
  const win = window.open('', '_blank');
  if (!win) throw new Error(local('Разрешите всплывающие окна', 'Allow pop-ups'));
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
  if (!win) throw new Error(local('Разрешите всплывающие окна', 'Allow pop-ups'));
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
  const send = action(local('Отправить', 'Send'), async () => {
    const base = `/api/code/agents/${machine.value}/projects/${encodeURIComponent(project.value)}/files`;
    const dir = target.value.trim();
    if (/[\\/:]/.test(dir) || dir === '.' || dir === '..') {
      note.textContent = local('Нужно имя папки без пути', 'Enter a single folder name');
      return;
    }
    let sent = 0, skipped = 0;
    const summary = () => local(`Отправлено ${sent}, пропущено ${skipped}`, `Sent ${sent}, skipped ${skipped}`);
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
  const dialog = openDialog(host, { id: 'send-computer', title: local('На рабочий ПК', 'Send to computer'),
    body: [el('p', {}, files.length === 1 ? files[0].name : local('Файлов', 'Files') + ' · ' + files.length),
      field(local('Компьютер', 'Computer'), machine), unlock, field(local('Проект', 'Project'), project),
      field(local('Подпапка (совпадения пропускаются)', 'Subfolder (existing files skipped)'), target), note], actions: [send] });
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
      note.textContent = project.value ? '' : local('Нет доступных проектов', 'No available projects');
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
    else note.textContent = local('Нет подключённых компьютеров с загрузкой файлов', 'No connected computers with upload access');
  }).catch(e => { note.textContent = words(e); });
}
