import { api, me } from './api.js';
import { tr } from './i18n.js';
import { memoryDrafts } from './drafts.js';
import { icon } from './icons.js';
import { el, focusDesktop, openDialog, words } from './ui.js';
import { groupHeader } from './section-tabs.js';
import { diskPanel } from './yandex-disk.js';
import { studioTools, toolTitles } from './studio-tools.js';
import { MEDIA_SOURCE_MAX, mediaLibrary, mediaSources, openMediaPicker } from './media-library.js';
import { sizeText } from './settings.js';
import { computer } from './document-actions.js';

const BASE = '/api/media-workbench';
const drafts = memoryDrafts('media', tr("Неотправленные файлы и настройки"), () => mounted?.entries.forEach(entry => entry.clearDraft?.()));
const linkValid = value => {
  try {
    const url = new URL(value);
    return /^https?:\/\//i.test(value) && !url.username && !url.password && !/[\s\\]/.test(value) && value.length <= 4096;
  } catch { return false; }
};
const ACTIVE = new Set(['uploading', 'queued', 'running', 'stopping']);
const FORMATS = '3gp,avi,flv,mp4,mpg,mpeg,wmv,mov,asf,mkv,m4v,webm,mts,m2ts,vob,m4b,mp3,wma,ogg,m4a,aac,wav,flac,opus';
const EDIT_ACTIONS = new Map([
  ['trim', { start: '00-00-00', length: '00-01-00' }],
  ['track', { operation: 'replace' }],
  ['probe', { operation: 'probe' }],
  ['subtitles', {}],
  ['merge', { merge_files: true }],
  ['burn', { subtitles: 'burn' }],
  ['frame', { operation: 'frame' }],
  ['compress', { resolution: '1280x720' }],
  ['audio', { audio_only: true, audio_codec: 'libmp3lame' }],
]);
const button = (text, action, kind = '') => {
  const control = el('button', { type: 'button', class: `btn ${kind}`.trim() }, text);
  control.onclick = action;
  return control;
};
const line = (...content) => el('div', { class: 'media-line' }, ...content);
const box = (name, ...content) => el('fieldset', {}, el('legend', {}, name), ...content);
const pair = (name, input) => el('label', {}, el('span', {}, name), input);
const grid = (...content) => el('div', { class: 'media-fields' }, ...content);
const disclosure = (name, glyph, ...content) => el('details', { class: 'media-disclosure' },
  el('summary', {}, icon(glyph), el('span', {}, name), icon('down')),
  el('div', { class: 'media-disclosure-body' }, ...content));
const limit = (input, min, max, step = '1') => {
  input.min = min;
  input.max = max;
  input.step = step;
  return input;
};

function collect() {
  const values = new Map();
  const setters = new Map();
  function field(key, label, control, read) {
    control.name = key;
    values.set(key, read);
    setters.set(key, (value) => { control.value = value ?? ''; });
    return pair(label, control);
  }
  function check(key, label, initial = false) {
    const control = el('input', { type: 'checkbox', name: key });
    control.checked = initial;
    values.set(key, () => control.checked && !control.disabled);
    setters.set(key, (value) => { control.checked = value === true; });
    return el('label', { class: 'media-check' }, control, label);
  }
  function select(items, initial) {
    const control = el('select', {}, ...items.map((item) => {
      const [value, text] = Array.isArray(item) ? item : [item, item];
      return el('option', { value }, text);
    }));
    control.value = initial;
    return control;
  }
  function choice(key, label, items, initial) {
    const control = select(items, initial);
    return field(key, label, control, () => control.value);
  }
  function value(key, label, initial, type = 'text', bounds = []) {
    const control = el('input', { value: initial, type });
    if (bounds.length) limit(control, ...bounds);
    return field(key, label, control,
      () => type === 'number' ? (control.value === '' ? null : control.valueAsNumber) : control.value.trim());
  }
  function flag(key, label, initial, { items, number, time, on = true } = {}) {
    const toggle = el('input', { type: 'checkbox', 'aria-label': label });
    toggle.checked = on;
    const control = items ? select(items, initial) : el('input', { type: number ? 'number' : 'text', value: initial });
    if (number) limit(control, ...number);
    if (time) {
      control.pattern = '\\d{2,3}(:|\\-)[0-5]\\d(:|\\-)[0-5]\\d' + (key.startsWith('trim_') ? '(\\.\\d{1,3})?' : '');
      control.title = tr("Укажите время в формате чч:мм:сс или чч-мм-сс");
      control.inputMode = 'text';
    }
    control.required = true;
    control.disabled = !on;
    control.name = key;
    toggle.onchange = () => { control.disabled = !toggle.checked; };
    values.set(key, () => !toggle.checked || toggle.disabled ? null : number ? control.valueAsNumber
      : time ? control.value.trim().replaceAll(':', '-') : control.value.trim());
    setters.set(key, (value) => {
      toggle.checked = value != null;
      if (toggle.checked) control.value = value;
      toggle.onchange();
    });
    return el('div', { class: 'media-flag' }, toggle, pair(label, control));
  }
  return { check, choice, value, flag, apply: (input) => {
    for (const [key, set] of setters) if (Object.hasOwn(input, key)) set(input[key]);
  }, read: () => Object.fromEntries(
    [...values].map(([key, read]) => [key, read()])) };
}

function downloadForm(form, request) {
  const fields = collect();
  const url = el('input', { type: 'url', id: 'media-url', maxlength: 4096, placeholder: tr("Вставьте ссылку") });
  const queue = el('select', { multiple: '', size: 4, 'aria-label': tr("Очередь ссылок") });
  const active = el('div', { class: 'media-active-queue' });
  const paste = button(tr("Вставить список"), () => {
    const area = el('textarea', { class: 'input', rows: 6, 'aria-label': tr("По одной ссылке в строке") });
    const details = el('div', { role: 'status' });
    const accept = button(tr("Добавить"), () => {
      for (const value of accepted) queue.append(el('option', { value }, value));
      updateQueue();
      dialog.close();
    }, 'btn-accent');
    const dialog = openDialog(form, { title: tr("По одной ссылке в строке"), body: [area, details], actions: [accept] });
    const accepted = [];
    area.oninput = () => {
      accepted.length = 0;
      const seen = new Set([...queue.options].map(item => item.value));
      details.replaceChildren();
      for (const value of area.value.split(/\r?\n/).map(s => s.trim()).filter(Boolean)) {
        const problem = !linkValid(value) ? tr("Неверная ссылка") : seen.has(value) ? tr("Ссылка уже в очереди")
          : seen.size >= 30 ? tr("В очереди уже 30 ссылок") : '';
        if (!problem) { accepted.push(value); seen.add(value); }
        details.append(el('p', { class: problem ? 'error' : 'muted small' }, (problem || '✓') + ' · ' + value));
      }
      accept.disabled = !accepted.length;
      accept.textContent = tr("Добавить") + ' · ' + accepted.length;
    };
    area.oninput();
  }, 'btn-sm');
  const cookies = el('input', { type: 'file', accept: '.txt', 'aria-label': tr("Файл cookies"), hidden: true });
  const addButton = button(tr("Добавить"), enqueue);
  addButton.prepend(icon('plus'));
  const remove = button(tr("Удалить"), () => {
    for (const item of Array.from(queue.selectedOptions)) item.remove();
    updateQueue();
    (queueGroup.hidden ? url : queue).focus();
  }, 'btn-sm');
  const clear = button(tr("Очистить"), () => {
    queue.replaceChildren();
    updateQueue();
    url.focus();
  }, 'btn-sm');
  const total = el('span', { class: 'muted small' });
  url.addEventListener('input', () => url.setCustomValidity(''));
  const queueGroup = el('div', { class: 'media-queue' }, queue, line(remove, clear, total));
  function updateQueue() {
    url.setCustomValidity('');
    total.textContent = queue.length + ' / 30';
    queueGroup.hidden = !queue.length;
    queue.size = Math.max(2, Math.min(4, queue.length));
    remove.disabled = !queue.selectedOptions.length;
    form.dispatchEvent(new Event('media-draft'));
  }
  queue.onchange = updateQueue;
  function enqueue() {
    if (add() && active.childElementCount) form.requestSubmit();
  }
  function add() {
    const value = url.value.trim();
    url.setCustomValidity('');
    if (!value || !url.reportValidity()) return false;
    if (!linkValid(value)) {
      url.setCustomValidity(tr("Неверная ссылка"));
      url.reportValidity();
      return false;
    }
    const duplicate = Array.from(queue.options).some(item => item.value === value);
    if (duplicate || queue.length >= 30) {
      url.setCustomValidity(duplicate ? tr("Ссылка уже в очереди") : tr("В очереди уже 30 ссылок"));
      url.reportValidity();
      return false;
    }
    queue.append(el('option', { value }, value));
    updateQueue();
    url.value = '';
    url.focus();
    return true;
  }
  url.addEventListener('keydown', (event) => {
    if (event.key === 'Enter' && !event.isComposing) {
      event.preventDefault();
      if (addButton.hidden) form.requestSubmit();
      else enqueue();
    }
  });
  const quality = fields.choice('quality', tr("Качество"), [
    ['audio', tr("Только аудио")], ...['360', '480', '720', '1080', '1440', '2160'].map((q) => [q, q + 'p']),
    ['subs_ru', tr("Субтитры (RU)")], ['subs_en', tr("Субтитры (EN)")],
  ], '1080');
  const audio = fields.choice('audio_format', tr("Аудио"), ['best', 'mp3', 'm4a', 'opus', 'wav'], 'best');
  const destination = fields.value('destination', tr("Папка"), 'Видео');
  destination.classList.add('media-destination');
  const cookieChoice = fields.choice('cookies', 'Cookies', [['none', tr("Без cookies")], ['file', tr("Из файла")],
    ['saved', tr("Личные YouTube при отказе")]], 'none');
  const saveCookies = button(tr("Сохранить cookies YouTube"), async () => {
    if (!cookies.files.length) return cookies.reportValidity();
    try {
      await request('PUT', '/youtube-cookies', cookies.files[0]);
      cookies.value = '';
      fields.apply({ cookies: 'saved' });
      enable();
      proxyFeedback.textContent = tr("Сохранено");
    } catch (e) { proxyFeedback.textContent = words(e); }
  }, 'btn-sm');
  const forgetCookies = button(tr("Удалить cookies YouTube"), async () => {
    try {
      await request('DELETE', '/youtube-cookies');
      fields.apply({ cookies: 'none' });
      enable();
      proxyFeedback.textContent = tr("Удалено");
    } catch (e) { proxyFeedback.textContent = words(e); }
  }, 'btn-sm');
  const translation = fields.check('translate', tr("AI-перевод аудио"));
  let vot = false;
  const unavailable = el('small', {}, tr("AI-перевод аудио недоступен на сервере"));
  const translationFields = [
    fields.choice('target_lang', tr("Язык"), ['ru', 'en', 'kk'], 'ru'),
    fields.choice('translation_mode', tr("Режим"), [
      ['dual_track', tr("2 дорожки")], ['mix', tr("Смешать")], ['replace', tr("Заменить")]], 'mix'),
    fields.choice('voice', tr("Голос"), ['live', 'tts'], 'live'),
  ];
  const proxy = fields.choice('proxy', tr("Прокси"), [
    ['default', tr("По умолчанию")], ['configured', tr("Прокси сервера")],
    ['direct', tr("Без внешнего прокси")],
    ...['https', 'http', 'socks5', 'socks5h', 'socks4', 'socks4a'],
  ], 'default');
  const proxyFields = grid(
    fields.value('proxy_host', tr("Хост"), ''), fields.value('proxy_port', tr("Порт"), '', 'number', [1, 65535]),
    fields.value('proxy_user', tr("Логин"), ''), fields.value('proxy_password', tr("Пароль"), '', 'password'));
  const serverProxy = el('small', { class: 'media-proxy-address' });
  const personalProxy = el('small', { class: 'media-proxy-address', hidden: true });
  const proxyFeedback = el('small', { role: 'status' });
  const saveProxy = button(tr("Сохранить личный прокси"), () => {
    if ([...proxyFields.querySelectorAll('input')].every(input => input.reportValidity())) void updateProxy(proxyUrl());
  });
  const clearProxy = button(tr("Удалить личный прокси"), () => updateProxy(''));
  clearProxy.hidden = true;
  const advanced = disclosure(tr("Дополнительные настройки"), 'list',
    destination,
    box(tr("Аудио и субтитры"),
      grid(fields.choice('sponsorblock', 'SponsorBlock', ['off', 'mark', 'remove'], 'off'),
        fields.choice('subtitles', tr("Субтитры"), ['off', 'sidecar', 'embed'], 'off')),
      translation, unavailable, el('div', { class: 'media-fields media-translation-fields' }, ...translationFields)),
    box(tr("Фрагмент и плейлист"),
      fields.value('playlist_items', tr("Номера и диапазоны вместо границ (1-5,8)"), ''),
      fields.check('reuse', tr("Пропустить уже сохранённые ролики при тех же настройках")),
      fields.check('full_playlist', tr("Весь плейлист по ссылке на ролик")),
      fields.value('max_height', tr("Предельная высота видео"), '', 'number', [64, 8192]),
      grid(fields.value('playlist_start', tr("Плейлист с"), '', 'number', [1, 100000]),
        fields.value('playlist_end', tr("Плейлист по"), '', 'number', [1, 100000])),
      grid(fields.flag('trim_start', tr("Фрагмент с"), '00:00:00', { time: true, on: false }),
        fields.flag('trim_end', tr("Фрагмент по"), '00:01:00', { time: true, on: false })),
      fields.check('exact', tr("Точная обрезка (требуется перекодирование)"))),
    box(tr("Подключение"), grid(proxy, cookieChoice), serverProxy, personalProxy, proxyFields,
      fields.check('fallback_routes', tr("При отказе пробовать также прокси сервера и прямой выход")),
      line(saveProxy, clearProxy, proxyFeedback), cookies, line(saveCookies, forgetCookies)));
  form.append(
    el('div', { class: 'media-source' },
      el('div', { class: 'media-url-row' }, pair(tr("URL видео"), url), addButton), paste, active, queueGroup),
    grid(quality, fields.choice('format_preset', tr("Формат"),
      ['auto', 'avc1_best', 'avc1_https', 'avc1_m3u8', 'avc1_https_60fps', 'avc1_m3u8_60fps',
        'avc1_https_60fps_hdr', 'old_combo'], 'auto'), audio),
    advanced,
  );
  const by = (key) => form.elements.namedItem(key);
  const serverOption = by('proxy').querySelector('[value="configured"]');
  serverOption.disabled = true;
  function proxyUrl() {
    const { proxy, proxy_host, proxy_port, proxy_user, proxy_password } = fields.read();
    const auth = proxy_user ? `${encodeURIComponent(proxy_user)}:${encodeURIComponent(proxy_password)}@` : '';
    const port = proxy_port ? `:${proxy_port}` : '';
    return `${proxy}://${auth}${proxy_host}${port}`;
  }
  function showPersonal(address) {
    clearProxy.hidden = personalProxy.hidden = !address;
    personalProxy.textContent = address ? tr("Личный прокси: {0}", address) : '';
  }
  async function updateProxy(url) {
    saveProxy.disabled = clearProxy.disabled = true;
    proxyFeedback.textContent = '';
    try {
      const { personal_proxy } = await request('PUT', '/proxy', { proxy_url: url });
      fields.apply({ proxy: 'default', proxy_host: '', proxy_port: null, proxy_user: '', proxy_password: '' });
      showPersonal(personal_proxy);
      enable();
      proxyFeedback.textContent = url ? tr("Личный прокси сохранён") : tr("Личный прокси удалён");
    } catch (error) {
      proxyFeedback.textContent = words(error);
    } finally {
      saveProxy.disabled = clearProxy.disabled = false;
    }
  }
  const enable = () => {
    const subtitlesOnly = by('quality').value.startsWith('subs_');
    audio.hidden = by('audio_format').disabled = by('quality').value !== 'audio';
    by('format_preset').disabled = subtitlesOnly;
    by('sponsorblock').disabled = subtitlesOnly;
    by('subtitles').disabled = subtitlesOnly;
    saveCookies.hidden = cookies.hidden = by('cookies').value !== 'file';
    forgetCookies.hidden = by('cookies').value !== 'saved';
    cookies.required = !cookies.hidden;
    saveProxy.hidden = proxyFields.hidden = ['default', 'configured', 'direct'].includes(by('proxy').value);
    for (const control of proxyFields.querySelectorAll('input')) control.disabled = proxyFields.hidden;
    by('proxy_host').required = !proxyFields.hidden;
    by('translate').disabled = !vot || subtitlesOnly;
    for (const key of ['target_lang', 'translation_mode', 'voice'])
      by(key).disabled = !vot || subtitlesOnly || !by('translate').checked;
    by('exact').disabled = by('trim_start').disabled && by('trim_end').disabled;
  };
  form.addEventListener('change', enable);
  updateQueue();
  enable();
  return {
    advanced, url, active,
    snapshot() {
      const { proxy, proxy_host, proxy_port, proxy_user, proxy_password, cookies, ...values } = fields.read();
      return { values, url: url.value, urls: Array.from(queue.options, item => item.value) };
    },
    restore(draft) {
      fields.apply(draft.values);
      url.value = draft.url;
      queue.replaceChildren(...draft.urls.map(value => el('option', { value }, value)));
      updateQueue();
      enable();
    },
    submitted(urls) {
      for (const option of Array.from(queue.options)) if (urls.includes(option.value)) option.remove();
      updateQueue();
    },
    extra(key) {
      paste.hidden = addButton.hidden = !!key;
      queueGroup.hidden = !!key || !queue.length;
      quality.parentElement.hidden = !!key;
      enable();
    },
    shortcut(action) {
      if (!action) return;
      advanced.open = true;
      if (action === 'range') fields.apply({ trim_start: '00:00:00', trim_end: '00:01:00' });
      if (action === 'download') fields.apply({ trim_start: null, trim_end: null });
      enable();
      focusDesktop(url);
    },
    read() {
      if (url.value.trim() && !add()) throw new Error(url.validationMessage);
      const urls = Array.from(queue.options, (item) => item.value);
      if (!urls.length) throw new Error(tr("Добавьте ссылку на видео или плейлист"));
      const { destination, proxy_host, proxy_port, proxy_user, proxy_password, ...options } = fields.read();
      for (const key of ['audio_format', 'format_preset', 'sponsorblock', 'subtitles']) {
        if (by(key).disabled) delete options[key];
      }
      const issue = (name, reason) => {
        advanced.open = true;
        by(name).focus();
        throw new Error(reason);
      };
      if (options.playlist_end != null && options.playlist_end < (options.playlist_start ?? 1))
        issue('playlist_end', tr("Конец плейлиста должен быть не раньше начала."));
      const seconds = stamp => stamp.split('-').reduce((n, value) => n * 60 + Number(value), 0);
      if (options.trim_end && seconds(options.trim_end) <= seconds(options.trim_start || '00-00-00'))
        issue('trim_end', tr("Конец фрагмента должен быть позже начала."));
      if (!proxyFields.hidden) {
        options.proxy_url = proxyUrl();
        options.proxy = 'custom';
      }
      return { body: { kind: 'download', destination, download: { ...options, urls, cookies: options.cookies === 'file',
        saved_cookies: options.cookies === 'saved' } },
        inputs: options.cookies === 'file' && cookies.files.length ? [cookies.files[0]] : [] };
    },
    enable(config) {
      serverOption.disabled = !config.proxy;
      serverProxy.textContent = config.proxy_address ? tr("Прокси сервера: {0}", config.proxy_address)
        : tr("Прокси не настроен на сервере");
      showPersonal(config.personal_proxy);
      vot = unavailable.hidden = !!config.versions?.vot;
      enable();
    },
  };
}

function editForm(form, pickStored) {
  const f = collect();
  const files = el('input', { class: 'sr', type: 'file', multiple: '' });
  const folder = el('input', { class: 'sr', type: 'file', webkitdirectory: '', multiple: '' });
  const picked = el('summary', { role: 'status' }, tr("Файлы не выбраны"));
  const picker = (input, glyph, name) => el('label', { class: 'btn media-file-picker' },
    input, icon(glyph), el('span', {}, name));
  let selected = [];
  const trackMode = () => ['mix', 'add', 'replace', 'mux_subs', 'burn_subs'].includes(by('operation').value);
  function choose(items) {
    selected = items;
    const names = items.map(f => f.name);
    picked.textContent = names.length ? tr("Выбрано файлов: {0}", names.length) : tr("Файлы не выбраны");
    picked.title = names.join(', ');
    stored.replaceChildren(...items.map((item, index) => {
      const role = trackMode() && index < 2 ? (index ? tr("Звук") : tr("Видео")) : String(index + 1);
      const source = item.id ? tr("Хранилище Медиа") : tr("С устройства");
      const remove = button(tr("Убрать"), () => choose(selected.filter((_, n) => n !== index)), 'btn-sm');
      const replace = button(tr("Заменить"), () => {
        const input = el('input', { type: 'file' });
        input.onchange = () => { if (input.files.length) choose(selected.with(index, input.files[0])); };
        input.click();
      }, 'btn-sm');
      const move = (offset) => {
        const updated = selected.slice();
        updated.splice(index + offset, 0, ...updated.splice(index, 1));
        choose(updated);
      };
      const arrows = [];
      if (by('operation').value === 'join') {
        if (index) arrows.push(button(tr("Выше"), () => move(-1), 'btn-sm'));
        if (index + 1 < selected.length) arrows.push(button(tr("Ниже"), () => move(1), 'btn-sm'));
      }
      return line(el('span', {}, [role, item.path || item.webkitRelativePath || item.name, source, sizeText(item.size)].join(' · ')),
        ...arrows, replace, remove);
    }));
    if (trackMode() || by('operation').value === 'join') sourcesList.open = true;
    updateFrame();
    form.dispatchEvent(new Event('media-draft'));
  }
  function addSources(items) {
    const known = new Set(selected.map(item => item.id));
    const merged = [...selected, ...items.filter(item => !known.has(item.id))];
    if (merged.filter(item => item.id).length > MEDIA_SOURCE_MAX) throw new Error(tr("В редактор можно добавить до 100 файлов из хранилища"));
    choose(merged);
  }
  const stored = line();
  const sourcesList = el('details', { class: 'media-source-status' }, picked, stored);
  const player = el('video', { controls: true, playsinline: true, preload: 'metadata' });
  const position = limit(el('input', { type: 'number', value: '0' }), 0, 360000, '0.001');
  const frame = el('div', { hidden: true, class: 'media-frame' }, player, pair(tr("Время кадра в секундах"), position));
  let localUrl;
  function releaseFrame() {
    player.pause();
    player.removeAttribute('src');
    if (localUrl) URL.revokeObjectURL(localUrl);
    localUrl = null;
  }
  function updateFrame() {
    releaseFrame();
    frame.hidden = by('operation').value !== 'frame';
    if (frame.hidden || selected.length !== 1) return;
    const item = selected[0];
    player.src = item.id ? BASE + '/library/' + item.id + '?preview=true' : (localUrl = URL.createObjectURL(item));
  }
  player.ontimeupdate = () => { if (document.activeElement !== position) position.value = player.currentTime.toFixed(3); };
  position.onchange = () => { player.pause(); player.currentTime = Number(position.value); };
  function saveFrame() {
    if (player.readyState < 2 || player.seeking || selected.length !== 1)
      throw new Error(tr("Откройте одно видео и дождитесь появления кадра."));
    player.pause();
    const canvas = el('canvas', { width: player.videoWidth, height: player.videoHeight });
    canvas.getContext('2d').drawImage(player, 0, 0);
    canvas.toBlob(blob => {
      if (!blob) return;
      const href = URL.createObjectURL(blob);
      el('a', { href, download: 'frame-' + position.value + '.png' }).click();
      setTimeout(() => URL.revokeObjectURL(href), 60000);
    });
  }
  const fromLibrary = button(tr("Из хранилища Медиа"), pickStored, 'media-file-picker media-file-picker-library');
  fromLibrary.prepend(icon('folder'));
  for (const input of [files, folder]) input.onchange = () => {
    if (!input.files.length) return;
    const local = Array.from(input.files).filter((file) =>
      !(file.webkitRelativePath || file.name).split('/').some((part) => part.startsWith('.')));
    choose(trackMode() && selected.length === 1 && local.length === 1 ? [...selected, ...local]
      : [...selected.filter(item => item.id), ...local]);
    files.value = folder.value = '';
  };
  const gpu = f.choice('hw_accel', tr("GPU-ускорение"), [
    ['off', tr("Без ускорения")], ['nvidia', 'NVIDIA (NVENC)'], ['intel', 'Intel (QSV)']], 'off');
  const gpuPreset = f.flag('gpu_preset', tr("Пресет GPU"), 'p5', { on: false,
    items: ['p1', 'p2', 'p3', 'p4', 'p5', 'p6', 'p7', 'veryfast', 'faster', 'fast', 'medium', 'slow', 'slower', 'veryslow'] });
  const encoding = disclosure(tr("Кодирование и GPU"), 'list',
    box(tr("Видео"), grid(
      f.flag('video_codec', tr("Видеокодек"), 'libx264', {
        items: ['libx264', 'libx265', 'libsvtav1', 'h264_nvenc', 'hevc_nvenc', 'av1_nvenc', 'h264_qsv'] }),
      f.flag('framerate', tr("Кадры/с"), 30, { number: [0.01, 240, 'any'] }),
      f.flag('quality', tr("Качество (CRF)"), 23, { number: [0, 51] }),
      f.flag('video_bitrate', tr("Видеобитрейт"), 5000, { number: [32, 500000], on: false }),
      f.flag('rotation', tr("Поворот"), 2, {
        items: [['1', tr("По часовой")], ['2', tr("Против часовой")]], on: false }),
      f.flag('subtitles', tr("Субтитры"), 'burn', {
        items: [['burn', tr("На видео")], ['meta', tr("Дорожкой")]], on: false })),
    f.check('keep_aspect_ratio', tr("Сохранять пропорции"), true)),
    box(tr("Аудио"), grid(
      f.flag('audio_codec', tr("Аудиокодек"), 'aac', { items: ['aac', 'libmp3lame', 'libopus', 'flac', 'libvorbis'] }),
      f.flag('audio_channels', tr("Каналы"), 2, { number: [1, 8] }),
      f.flag('audio_bitrate', tr("Аудиобитрейт"), 128, { number: [8, 1536] }),
      f.flag('sampling_rate', tr("Дискретизация"), 48000, { number: [8000, 192000] }),
      f.flag('normalize', tr("Нормализация"), 'loudnorm', { items: ['loudnorm', 'dynaudnorm'], on: false }))),
    box('ffmpeg', grid(gpu, gpuPreset, f.flag('gpu_tune', 'Tune', 'hq', { on: false, items: ['hq', 'll', 'ull', 'lossless'] }),
      f.flag('gpu_rc', 'Rate control', 'vbr', { on: false, items: ['vbr', 'cbr', 'constqp'] }),
      f.flag('threads', tr("Потоки ffmpeg"), 4, { number: [1, 16] }))));
  const trim = disclosure(tr("Обрезка и скорость"), 'wait',
    box(tr("Настройки разреза файлов"),
      grid(f.flag('start', tr("Начало (чч-мм-сс)"), '01-00-00', { time: true, on: false }),
        f.flag('length', tr("Длительность (чч-мм-сс)"), '00-05-00', { time: true, on: false })),
      f.check('split_by_silence', tr("Разрезать по тишине")),
      grid(f.value('silence_duration', tr("Мин. тишина (сек)"), 2, 'number', [0.01, 600, 'any']),
        f.value('silence_threshold', tr("Порог тишины"), '-30dB')),
      el('small', {}, tr("Длительность делит на части. Начало и длительность вырезают фрагмент. Одно начало обрезает запись до этой точки."))),
    box(tr("Скорость воспроизведения"),
      f.flag('speed', tr("Скорость"), 1, { number: [0.001, 100, 'any'], on: false }),
      el('small', {}, tr("1.0 — обычная, 2.0 — вдвое быстрее, 0.5 — вдвое медленнее"))));
  const advanced = disclosure(tr("Дополнительные настройки"), 'more',
    f.value('destination', tr("Папка для результатов"), ''),
    box(tr("Операция"), f.choice('operation', tr("Обработка"), [
      ['', tr("Конвертация")], ['frame', tr("Кадр из видео")], ['probe', tr("Сведения о медиафайле")], ['clip', tr("Фрагмент видео")],
      ['cut', tr("Оставить и склеить фрагменты")],
      ['unpack', tr("Распаковать большой архив")],
      ['frame_png', tr("Кадр на сервере · PNG")], ['join', tr("Склеить по списку · MP4 720p")],
      ['webm', 'WebM · VP9 + Opus'], ['wav_16k_mono', 'WAV · PCM 16 kHz mono'], ['gif', tr("Зацикленный GIF")],
      ['mux_subs', tr("Добавить субтитры отдельной дорожкой")], ['burn_subs', tr("Вшить отдельный файл субтитров")],
      ['replace', tr("Заменить звук")], ['mix', tr("Смешать звук")], ['add', tr("Добавить дорожку")],
    ], ''), f.value('track_speed', tr("Скорость дорожки"), 1, 'number', [0.5, 10, 'any']),
    f.value('original_volume', tr("Громкость оригинала (0–1)"), 0.3, 'number', [0, 1, 'any']),
    f.value('frame_time', tr("Время кадра в секундах"), 0, 'number', [0, 360000, 0.001]),
    f.value('track_language', tr("Язык дорожки (rus, eng)"), ''),
    f.value('ranges', tr("Интервалы по порядку (0:10-0:20; 1:00-1:30; 5:00-)"), ''),
    f.check('accurate', tr("Точно по кадрам (без отметки — по ключевым кадрам)"), true),
    el('small', { class: 'media-subs-hint' }, tr("Выберите сначала видео, затем субтитры SRT, VTT или ASS.")),
    el('small', { class: 'media-track-hint' }, tr("Выберите сначала видео, затем новую звуковую дорожку."))),
    box(tr("Сервер конвертации"), f.check('remote', tr("Использовать сервер конвертации")),
      grid(f.choice('remote_prefer', tr("Считать"), ['auto', 'gpu', 'cpu'], 'auto'),
        f.value('remote_wait', tr("Ждать карту, сек"), 1800, 'number', [1, 86400]))),
    box(tr("Распознавание речи (ASR)"), f.check('asr', tr("Расшифровать вместо конвертации")),
      f.check('diarize', tr("Размечать говорящих"), true), grid(f.choice('asr_lang', tr("Язык"), ['ru', 'en'], 'ru'),
        f.value('speakers', tr("Сколько говорящих"), '', 'number', [1, 50]))),
    box(tr("Опции"), grid(f.check('dry_run', tr("Предпросмотр команд")), f.check('enable_log', tr("Логирование")),
      f.check('overwrite_existing', tr("Перезаписывать существующие")),
      f.check('save_old_extension', tr("Оставлять старое расширение файла в названии"))),
    f.value('format_files_in', tr("Формат файлов"), FORMATS),
    f.value('subtitles_style', tr("Стиль субтитров"), 'FontName=Arial,FontSize=24,PrimaryColour=&HFFFFFF&')));
  const output = grid(f.flag('container', tr("Контейнер"), 'mp4', { items: ['mp4', 'mkv', 'webm', 'avi', 'ts'] }),
    f.flag('resolution', tr("Разрешение"), '1920x1080', {
      items: ['1920x1080', '1280x720', '854x480', '640x360', '1440x1080', '960x720', '640x480', '480x360'] }));
  output.classList.add('media-edit-output');
  const processing = grid(f.check('copy_codecs', tr("Без перекодирования")),
    f.check('audio_only', tr("Сохранить только аудио")), f.check('create_frame', tr("Разбить видео на кадры")),
    f.check('extract_audio_copy', tr("Извлечь аудио без перекодирования")), f.check('merge_files', tr("Объединить файлы")));
  processing.classList.add('media-edit-modes');
  form.append(
    el('div', { class: 'media-source' },
      grid(picker(files, 'file', tr("Выбрать файлы")), picker(folder, 'folder', tr("Выбрать папку")), fromLibrary),
      sourcesList, frame),
    output, box(tr("Режим обработки"), processing),
    el('div', { class: 'media-settings' }, advanced, encoding, trim));
  const by = (key) => form.elements.namedItem(key);
  const modes = ['audio_only', 'create_frame', 'copy_codecs', 'extract_audio_copy'];
  const audioFields = ['audio_codec', 'audio_channels', 'audio_bitrate', 'sampling_rate', 'normalize'];
  const videoFields = ['video_codec', 'resolution', 'video_bitrate', 'framerate', 'quality', 'rotation', 'subtitles', 'container'];
  const toggle = (name) => by(name).closest('.media-flag').firstElementChild;
  function setFlags(names, allowed) {
    for (const name of names) {
      toggle(name).disabled = !allowed;
      by(name).disabled = !allowed || !toggle(name).checked;
    }
  }
  function syncModes() {
    if (advanced.querySelector('.media-extra select')?.value) return;
    const op = by('operation').value;
    const track = ['mix', 'replace', 'add'].includes(op);
    by('track_speed').closest('label').hidden = by('track_speed').disabled = !track;
    by('original_volume').closest('label').hidden = by('original_volume').disabled = op !== 'mix';
    by('track_language').closest('label').hidden = by('track_language').disabled = !track && op !== 'mux_subs';
    by('frame_time').closest('label').hidden = by('frame_time').disabled = op !== 'frame_png';
    advanced.querySelector('.media-subs-hint').hidden = !['mux_subs', 'burn_subs'].includes(op);
    by('track_language').pattern = '[a-z]{3}';
    for (const key of ['ranges', 'accurate']) by(key).closest('label').hidden = by(key).disabled = op !== 'cut';
    by('ranges').required = op === 'cut';
    advanced.querySelector('.media-track-hint').hidden = !track;
    encoding.hidden = output.hidden = processing.parentElement.hidden = !!op;
    trim.hidden = ['probe', 'frame', 'frame_png', 'cut', 'join', 'unpack', 'burn_subs', 'mux_subs'].includes(op);
    for (const group of trim.querySelectorAll('fieldset')) group.disabled = trim.hidden;
    for (const field of advanced.querySelectorAll('fieldset:not(.media-regular)'))
      field.hidden = field.disabled = !!op && !field.contains(by('operation'));
    const encode = !by('copy_codecs').checked && !by('extract_audio_copy').checked && !by('create_frame').checked;
    const video = encode && !by('audio_only').checked;
    if (toggle('quality').checked && toggle('video_bitrate').checked) toggle('video_bitrate').checked = false;
    setFlags(audioFields, encode);
    setFlags(videoFields, video);
    setFlags(['speed'], encode && !op);
    by('hw_accel').disabled = by('keep_aspect_ratio').disabled = !video;
    setFlags(['gpu_preset'], video && by('hw_accel').value !== 'off');
    setFlags(['gpu_rc', 'gpu_tune'], video && by('hw_accel').value === 'nvidia');
    by('video_bitrate').disabled ||= toggle('quality').checked;
    by('quality').disabled ||= toggle('video_bitrate').checked;
  }
  form.addEventListener('change', (event) => {
    if (modes.includes(event.target.name) && event.target.checked)
      for (const name of modes) if (name !== event.target.name) by(name).checked = false;
    if (event.target.name === 'asr' && event.target.checked) by('remote').checked = false;
    if (event.target.name === 'remote' && event.target.checked) by('asr').checked = false;
    if (event.target === toggle('video_bitrate') && event.target.checked) toggle('quality').checked = false;
    if (event.target === by('operation')) choose(selected);
    syncModes();
  });
  syncModes();
  function options() {
    const { destination, ...edit } = f.read();
    edit.operation ||= null;
    if (edit.operation === 'unpack') return { destination, edit: { operation: 'unpack' } };
    if (edit.operation === 'join') return { destination, edit: { operation: 'join' } };
    if (edit.operation === 'frame_png') return { destination, edit: { operation: 'frame_png', frame_time: edit.frame_time } };
    if (edit.operation === 'probe') return { destination, edit: { operation: 'probe' } };
    if (edit.operation === 'cut') return { destination, edit: { operation: 'cut', ranges: edit.ranges, accurate: edit.accurate } };
    if (edit.operation === 'frame') throw new Error(tr("Кадр сохраняется на устройстве"));
    if (edit.operation) return { destination, edit: { operation: edit.operation, track_speed: edit.track_speed,
      original_volume: edit.original_volume ?? 0.3, track_language: edit.track_language,
      start: edit.start, length: edit.length } };
    edit.rotation = edit.rotation === null ? null : Number(edit.rotation);
    return { destination, edit };
  }
  return {
    options, advanced, addSources, syncModes,
    snapshot: () => ({ values: f.read(), selected }),
    restore(saved) { f.apply(saved.values); syncModes(); choose(saved.selected); },
    submitted() { choose([]); },
    releaseFrame, saveFrame,
    shortcut(action, file) {
      const edit = EDIT_ACTIONS.get(action);
      if (!edit) return;
      f.apply({ copy_codecs: false, extract_audio_copy: false, create_frame: false, audio_only: false,
        merge_files: false, operation: '', start: null, length: null, subtitles: null, ...edit });
      syncModes();
      choose(file && action !== 'subtitles' ? [file] : selected);
      advanced.open = true;
      if (action === 'trim') trim.open = true;
      if (action === 'burn' || action === 'audio') encoding.open = true;
      focusDesktop(files);
    },
    apply({ destination, edit }) {
      f.apply({ destination, ...edit });
      by('destination').dispatchEvent(new Event('input'));
      syncModes();
      choose(selected);
    },
    read() {
      const sources = selected.filter(item => item.id);
      const inputs = selected.filter(item => !item.id);
      const count = selected.length;
      if (!count) throw new Error(tr("Загрузите исходные файлы"));
      const body = { kind: 'edit', ...options(), sources: sources.map(f => f.id) };
      const op = body.edit.operation;
      if (op === 'join') {
        if (count < 2 || count > 50) throw new Error(tr("Выберите от 2 до 50 роликов"));
        body.edit.library_positions = selected.flatMap((file, i) => file.id ? [i] : []);
        return { body, inputs: selected.flatMap((file, i) => file.id ? []
          : [new File([file], String(i).padStart(2, '0') + '-' + file.name)]) };
      }
      const single = ['probe', 'clip', 'cut', 'frame_png', 'webm', 'gif', 'wav_16k_mono', 'unpack'].includes(op);
      if (op && count !== (single ? 1 : 2))
        throw new Error(single ? tr("Выберите один файл") : tr("Выберите видео и звук"));
      const ordered = ['mix', 'add', 'replace', 'mux_subs', 'burn_subs'].includes(op);
      if (ordered && sources.length === 1 && selected[1].id) body.library_audio = true;
      return { body, inputs: ordered ? inputs.map(file =>
        new File([file], selected.indexOf(file) + '-' + file.name)) : inputs };
    },
    enable(config) {
      for (const name of ['remote', 'asr']) {
        by(name).disabled = !config[name];
        if (!config[name]) by(name).title = tr("Служба не настроена на сервере");
      }
      for (const option of by('hw_accel').options)
        option.disabled = option.value !== 'off' && !config.gpu.includes(option.value);
    },
  };
}

function editPresets(fields, form, request, signal) {
  const chosen = el('select', { 'aria-label': tr("Пресет") });
  const name = el('input', { type: 'text', maxlength: 60, placeholder: tr("Имя пресета"), 'aria-label': tr("Имя пресета") });
  const status = el('span', { role: 'status', class: 'muted' });
  let items = [];
  let busy = false;
  function paint(id = '') {
    chosen.replaceChildren(el('option', { value: '' }, tr("Выбрать пресет")),
      ...items.map(({ id, name }) => el('option', { value: id }, name)));
    chosen.value = id;
    remove.disabled = !id;
  }
  async function change(action) {
    if (busy) return;
    busy = true;
    chosen.disabled = save.disabled = remove.disabled = true;
    status.textContent = '';
    try { await action(); } catch (error) {
      if (!signal.aborted) status.textContent = words(error);
    } finally {
      busy = false;
      chosen.disabled = save.disabled = false;
      remove.disabled = !chosen.value;
    }
  }
  const save = button(tr("Сохранить пресет"), () => change(async () => {
    if (!name.value.trim()) {
      name.focus();
      return;
    }
    if (!form.reportValidity()) return;
    const saved = await request('POST', '/presets', { name: name.value.trim(), ...fields.options() });
    items = [saved, ...items.filter((item) => item.id !== saved.id)];
    paint(saved.id);
  }), 'btn-sm');
  const remove = button(tr("Удалить пресет"), () => change(async () => {
    const id = chosen.value;
    await request('DELETE', `/presets/${id}`);
    items = items.filter((item) => item.id !== id);
    name.value = '';
    paint();
  }), 'btn-sm');
  name.addEventListener('keydown', (event) => {
    if (event.key === 'Enter') {
      event.preventDefault();
      save.click();
    }
  });
  chosen.onchange = () => {
    const preset = items.find((item) => item.id === chosen.value);
    remove.disabled = !preset;
    if (!preset) return;
    name.value = preset.name;
    fields.apply(preset.params);
  };
  paint();
  return { node: box(tr("Пресеты"), line(chosen, remove), line(name, save), status),
    load: () => change(async () => {
      ({ items } = await request('GET', '/presets'));
      paint();
    }) };
}

function transferView(rows) {
  const phases = { audio: tr("Звук"), video: tr("Видео"), merge: tr("Сборка"), file: tr("Прогресс файла") };
  return rows.map((row, i) => {
    const name = row.name || tr("Файл №{0}", i + 1);
    const bars = Object.entries(phases).filter(([key]) => row[key] != null).map(([key, label]) => {
      const percent = row[key];
      return el('div', {}, el('span', { class: 'muted small' }, label),
        el('strong', {}, percent + '%'),
        el('progress', { max: 100, value: percent, 'aria-label': name + ' · ' + label }));
    });
    return el('div', { class: 'media-transfer' }, el('div', { class: 'media-transfer-name' }, name),
      el('div', { class: 'media-stages' }, ...bars));
  });
}

function tabPanel(kind, signal, library) {
  const download = kind === 'download';
  const request = (method, part, body, options = {}) => api(method, BASE + part, body, { signal, ...options });
  const form = el('form', { class: 'media-card' }, el('h2', { class: 'media-card-title' },
    icon(download ? 'save' : 'pencil'), download ? tr("Новая загрузка") : tr("Обработка файлов")));
  const fields = download ? downloadForm(form, request) : editForm(form,
    () => openMediaPicker(form.closest('.media-workbench'), signal, addSources));
  form.elements.namedItem('destination').setAttribute('list', 'media-folders');
  const formError = el('div', { class: 'media-form-error', role: 'status' });
  const version = el('span', { class: 'muted' });
  const idle = tr("Задание не выбрано");
  const message = el('div', { class: 'media-status', role: 'status' }, idle);
  const log = el('pre', { class: 'media-log', tabindex: '0', 'aria-label': tr("Журнал задания") });
  const command = el('input', { type: 'text', readonly: '' });
  const progress = el('progress', { max: 100, value: 0, hidden: true, 'aria-label': tr("Общий прогресс") });
  const transfers = el('div', { class: 'media-transfers' });
  const fileProgress = download ? null : el('progress', { max: 100, value: 0 });
  const fileProgressGroup = fileProgress ? pair(tr("Прогресс файла"), fileProgress) : null;
  if (fileProgressGroup) fileProgressGroup.hidden = true;
  const results = el('ul', { class: 'media-results' });
  const archive = el('a', { class: 'btn', hidden: '' }, tr("Скачать ZIP"));
  const prompt = tr("Выберите задание");
  const recent = el('select', { 'aria-label': tr("Задания") }, el('option', { value: '' }, prompt));
  const time = new Intl.DateTimeFormat(document.documentElement.lang, { dateStyle: 'short', timeStyle: 'short' });
  let selected = null;
  let currentState = '';
  let resumeOptions = null;
  let busy = false;
  let ready = false;
  let logOffset = 0;
  let revision = 0;
  let poll;
  let queueTimer;
  let pending = [];
  let historyVersion = 0;
  let upload;
  let logSource = '';
  let cleared = '';

  const presets = download ? null : editPresets(fields, form, request, signal);
  if (presets) form.append(presets.node);
  const title = (state) => ({
    uploading: tr("Передача файлов…"), queued: tr("В очереди"), running: tr("Выполняется"),
    stopping: tr("Останавливаю…"),
    done: tr("Готово"), failed: tr("Ошибка"), cancelled: tr("Остановлено"),
  })[state] || '';
  const jobLabel = (job) => [
    Number.isFinite(job.created) ? time.format(job.created * 1000) : '',
    job.name || job.destination,
    title(job.state),
  ].filter(Boolean).join(' · ');
  function showMessage(text, state = '') {
    if (message.textContent !== text) message.textContent = text;
    message.dataset.state = state;
  }
  const failure = (error) => {
    if (!signal.aborted && error.name !== 'AbortError' && error.code !== 'screen_locked') showMessage(words(error), 'failed');
  };
  const startButton = button('', () => form.requestSubmit(), 'btn-accent');
  const retry = button(tr("Проверить снова"), () => void load(), 'btn-sm');
  retry.hidden = true;
  const singleFrame = () => !download && !operation && form.elements.namedItem('operation').value === 'frame';
  const extra = el('div', { class: 'media-extra' });
  const settings = fields.advanced.lastElementChild;
  const regular = el('fieldset', { class: 'media-regular' }, ...settings.children);
  settings.append(extra, regular);
  let operation = '';
  const extras = studioTools(extra, { start: '', inline: {
    keys: download ? ['video-info', 'youtube', 'dub'] : ['subtitles'],
    label: download ? tr("Скачать") : tr("Обработка файлов"), signal, url: fields.url,
    change(key) {
      operation = key;
      regular.hidden = regular.disabled = !!key;
      fields.extra?.(key);
      if (!download) {
        for (const element of form.querySelectorAll('.media-source, .media-edit-output, :scope > fieldset, .media-settings > details'))
          if (element !== fields.advanced) element.hidden = !!key;
        if (presets) presets.node.hidden = !!key;
        if (!key) fields.syncModes();
      }
      updateStart();
    },
    done() {
      void library.load();
      void history().catch(failure);
    },
  } });
  function addSources(files) {
    fields.addSources(files);
    if (operation) extras.select('');
  }
  function updateStart() {
    const label = singleFrame() ? tr("Сохранить кадр PNG") : operation ? toolTitles.get(operation) : !download ? tr("Начать обработку")
      : pending.length ? tr("В очередь") : tr("Начать загрузку");
    if (startButton.textContent !== label)
      startButton.replaceChildren(icon(download && !operation ? 'save' : 'play'), label);
  }
  const stopButton = button(tr("Остановить"), async () => {
    if (!selected || currentState === 'stopping') return;
    const id = selected, controller = upload;
    stopButton.disabled = true;
    showMessage(title('stopping'), 'stopping');
    controller?.abort();
    try {
      await request('DELETE', `/jobs/${id}`, undefined, { keepalive: true, signal: undefined });
      if (selected === id) void refresh();
      void history().catch(failure);
    } catch (error) { if (selected === id) { failure(error); controls(); } }
  });
  const resumeButton = download ? button(tr("Продолжить загрузку"), () => {
    if (!selected || !resumeOptions || busy) return;
    if (resumeOptions.job_id) {
      reset(resumeOptions.job_id);
      void history().catch(failure);
      void refresh();
      return;
    }
    const previous = selected;
    const direct = el('input', { type: 'checkbox' });
    const cookieFile = el('input', { type: 'file', accept: '.txt' });
    cookieFile.required = resumeOptions.cookies;
    const submit = button(tr("Продолжить"), () => {
      if (!cookieFile.reportValidity()) return;
      const inputs = Array.from(cookieFile.files);
      dialog.close();
      void start({ direct: direct.checked, cookies: !!inputs.length }, inputs, previous);
    }, 'btn-accent');
    const dialog = openDialog(form.parentElement, { id: 'media-resume-download', title: tr("Продолжить загрузку"),
      body: [
        resumeOptions.untracked_files ? el('p', { class: 'muted small' },
          tr("В этом задании есть файлы без отметки о скачивании. Они могут скачаться повторно.")) : null,
        el('label', { class: 'media-check' }, direct, tr("Без внешнего прокси")),
        pair(tr("Файл cookies"), cookieFile),
      ], actions: [submit] });
  }) : null;
  const doctor = button(tr("Проверить окружение"), () => start({ kind: `doctor-${kind}` }, []));
  const updates = button(tr("Проверить обновления"), async () => {
    updates.disabled = true;
    try {
      const data = await request('GET', `/updates/${kind}`);
      showMessage(tr("Установлено: {0}. Последний выпуск: {1}.", data.installed, data.latest));
    } catch (error) { failure(error); }
    finally { controls(); }
  });
  function controls() {
    startButton.disabled = !ready && !singleFrame() || busy;
    doctor.disabled = !ready || busy || ACTIVE.has(currentState);
    const stopFocused = document.activeElement === stopButton;
    stopButton.hidden = !selected || !ACTIVE.has(currentState);
    stopButton.disabled = stopButton.hidden || currentState === 'stopping';
    if (stopFocused && stopButton.hidden && !startButton.disabled) startButton.focus({ preventScroll: true });
    if (resumeButton) {
      resumeButton.hidden = !resumeOptions;
      resumeButton.disabled = !ready || busy;
    }
    updates.disabled = !ready;
    recent.disabled = busy;
  }
  function reset(job) {
    revision += 1;
    selected = job;
    resumeOptions = null;
    clearTimeout(poll);
    currentState = command.value = log.textContent = '';
    results.replaceChildren();
    transfers.replaceChildren();
    archive.hidden = true;
    progress.hidden = true;
    if (fileProgressGroup) fileProgressGroup.hidden = true;
    showMessage(idle);
    progress.value = logOffset = 0;
    logSource = cleared = '';
    controls();
  }
  function paint(job) {
    const finished = ACTIVE.has(currentState) && !ACTIVE.has(job.state);
    currentState = job.state;
    resumeOptions = job.resume || null;
    const option = Array.from(recent.options).find(o => o.value === job.id);
    if (option) option.textContent = Number.isFinite(job.created)
      ? jobLabel(job)
      : [...option.textContent.split(' · ').slice(0, -1), title(job.state)].join(' · ');
    const status = ({
      timeout: tr("Истекло время выполнения"), size: tr("Превышен предел размера результатов"),
      quota: tr("Хранилище Медиа заполнено. Освободите место и повторите задание."),
      space: Number.isFinite(job.disk_free) ? tr("На диске обработки осталось {0}. Достигнут резерв свободного места.", sizeText(job.disk_free))
        : tr("Недостаточно места для обработки медиа"),
      conflict: tr("Проверьте папку назначения и совпадения имён"),
      missing: tr("Файл не найден"), empty: tr("Нет файлов результата"),
      youtube_login: tr("YouTube требует вход. Смените подключение или добавьте cookies YouTube."),
      blocked: tr("Источник ограничил доступ или частоту запросов"),
      extractor: tr("Загрузчик не смог разобрать страницу"),
      network: tr("Источник не ответил после повторных попыток"),
      restart: tr("Сервер перезапустился во время обработки"),
    })[job.reason] || title(job.state);
    const running = job.state === 'running';
    const rows = job.transfers || [];
    showMessage(running && job.retry ? tr("Повтор загрузки {0} из {1}", ...job.retry)
      : running && job.progress != null && !rows.length ? status + ' · ' + job.progress + '%' : status, job.state);
    if (finished) {
      void library.load();
      void history().catch(failure);
    }
    const waiting = Array.from({ length: job.waiting || 0 }, (_, i) =>
      ({ name: tr("В очереди") + ' · ' + (rows.length + i + 1), file: 0 }));
    const added = Number(transfers.dataset.count || 0) !== rows.length;
    transfers.dataset.count = rows.length;
    transfers.replaceChildren(...transferView([...rows, ...waiting]));
    const current = transfers.children[rows.length - 1];
    if (added && running && current)
      transfers.scrollTop = current.offsetTop + current.offsetHeight - transfers.clientHeight;
    progress.hidden = !!transfers.childElementCount || !['running', 'done', 'uploading'].includes(job.state);
    if (job.progress == null && job.state === 'running') progress.removeAttribute('value');
    else progress.value = job.progress || 0;
    if (fileProgressGroup) {
      fileProgress.value = job.file_progress ?? 0;
      fileProgressGroup.hidden = !!rows.length || !running || job.file_progress == null;
      fileProgressGroup.firstChild.textContent = tr("Прогресс файла") + ' · ' + fileProgress.value + '%';
    }
    command.value = job.command || '';
    logSource = job.log || '';
    if (cleared && !logSource.startsWith(cleared)) {
      logOffset = 0;
      cleared = '';
    }
    const tail = logSource.slice(logOffset);
    if (log.textContent !== tail) {
      const atEnd = log.scrollHeight - log.scrollTop - log.clientHeight < 20;
      log.textContent = tail;
      if (atEnd) log.scrollTop = log.scrollHeight;
    }
    if (!ACTIVE.has(job.state)) {
      const count = el('span', { class: 'small muted' });
      const more = button(tr("Показать ещё"), async () => {
        more.disabled = true;
        try {
          const next = await request('GET', `/jobs/${job.id}?offset=${shown}`);
          if (selected === job.id && more.isConnected) append(next);
        } catch (err) { failure(err); }
        finally { more.disabled = false; }
      }, 'btn-sm');
      let shown = 0;
      const filter = el('input', { type: 'checkbox' });
      const entries = [];
      function showFiles() {
        let visible = 0;
        for (const [row, inherited] of entries) {
          row.hidden = filter.checked && inherited;
          if (!row.hidden) visible++;
        }
        count.textContent = tr("{0} из {1}", visible, filter.checked ? job.changed_count : job.file_count ?? shown);
        archive.href = BASE + '/jobs/' + job.id + '/result' + (filter.checked ? '?changed=true' : '');
        archive.hidden = !job.archive || filter.checked && !job.changed_count;
      }
      filter.onchange = showFiles;
      results.replaceChildren(el('li', { class: 'media-line', hidden: !(job.file_count > 1) }, count), el('li', {}, more));
      if (job.changed_count != null) {
        results.firstChild.hidden = false;
        results.firstChild.append(el('label', { class: 'media-check' }, filter, tr("Только этот запуск")));
      }
      if (job.state === 'done' && job.file_count > 1) {
        const all = button(tr("На ПК"), async () => {
          all.disabled = true;
          try {
            const names = [...job.files], changes = [...(job.changes || [])], ids = [...(job.assets || [])];
            while (names.length < job.file_count) {
              const page = await request('GET', `/jobs/${job.id}?offset=${names.length}`);
              if (!page.files?.length) throw new Error(tr("Файл не найден"));
              names.push(...page.files);
              ids.push(...(page.assets || []));
              changes.push(...(page.changes || []));
            }
            const chosen = names.flatMap((name, i) => ids[i] === null || filter.checked && changes[i] === 'inherited' ? [] :
              [{ name, href: `${BASE}/jobs/${job.id}/result?file=${i}` }]);
            computer(form, chosen, job.destination || 'playlist');
          } catch (e) { showMessage(words(e), 'failed'); }
          finally { all.disabled = false; }
        }, 'btn-sm');
        results.firstChild.append(all);
      }
      function append(page) {
        const rows = (page.files || []).map((name, i) => {
          const index = shown + i;
          if (page.assets?.[i] === null) return el('li', { class: 'muted small' }, tr("Файл удалён"));
          const send = job.state === 'done' ? button(tr("Добавить в чат или проект"), () => sendResult(job, index), 'btn-sm') : null;
          const handoff = job.state === 'done' && page.transcribable?.includes(index) ? button(tr("В «Звук»"), async () => {
            handoff.disabled = true;
            try {
              const item = await request('POST', `/jobs/${job.id}/result/${index}/transcribe`);
              if (!signal.aborted && selected === job.id) location.hash = `#/transcribe?id=${item.id}`;
            } catch (error) {
              if (!signal.aborted && selected === job.id) showMessage(words(error), 'failed');
            } finally { handoff.disabled = false; }
          }, 'btn-sm') : null;
          const parts = name.split('/');
          const filename = parts.pop();
          const href = `${BASE}/jobs/${job.id}/result?file=${index}`;
          const pc = job.state === 'done' ? button(tr("На ПК"), () => computer(form, [{ name, href }]), 'btn-sm') : null;
          return el('li', { class: 'media-result' },
            parts.length ? el('span', { class: 'small muted' }, parts.join(' / ')) : null,
            el('a', { href, download: filename, title: tr("Скачать") }, icon('save'), el('span', {}, filename)),
            pc ? el('div', { class: 'media-result-actions' }, handoff, pc, send) : null);
        });
        rows.forEach((row, i) => entries.push([row, page.changes?.[i] === 'inherited']));
        more.parentElement.before(...rows);
        shown += rows.length;
        showFiles();
        more.hidden = more.parentElement.hidden = shown >= (job.file_count ?? shown) || !rows.length;
        results.hidden = !shown;
      }
      append(job);
    }
    controls();
  }
  async function sendResult(job, index) {
    if (document.getElementById('media-send-result')) return;
    const note = el('p', { class: 'muted small', role: 'status' }, tr("Загружаю…"));
    const target = el('select', { disabled: true });
    const save = button(tr("Добавить"), async () => {
      const option = target.selectedOptions[0];
      if (save.disabled) return;
      if (!option) return;
      save.disabled = target.disabled = true;
      try {
        const saved = await request('POST', `/jobs/${job.id}/result/${index}/send`, { id: option.value, kind: option.dataset.kind });
        dialog.close();
        if (!signal.aborted && selected === job.id) {
          showMessage(tr("Файл добавлен") + ' · ' + (saved.name || '') + ' · ' + option.textContent, 'done');
          const route = option.dataset.kind === 'project' ? '?history=1&p=' + option.value + '&' : '/' + option.value + '?';
          if (saved.media_id) message.append(' ', el('a', { href: '#/chat' + route + 'file=' + saved.media_id }, tr("Открыть файл")));
        }
      } catch (error) {
        note.textContent = words(error);
      } finally {
        target.disabled = save.disabled = false;
      }
    });
    save.disabled = true;
    const dialog = openDialog(form.parentElement, { id: 'media-send-result', title: tr("Добавить в чат или проект"),
      body: [pair(tr("Куда добавить файл"), target), note], actions: [save] });
    try {
      const [projects, chats] = await Promise.all([api('GET', '/api/chat-projects'), api('GET', '/api/chats')]);
      if (!dialog.open || signal.aborted) return;
      const groups = [
        [tr("Проекты"), 'project', projects.items.filter((item) => !item.inbox && item.role !== 'viewer')],
        [tr("Чаты"), 'chat', chats.items.filter((item) => !item.readonly)],
      ];
      const labelFor = (item, kind) => {
        const project = kind === 'project' ? item : projects.items.find(p => p.id === item.project_id);
        const role = project?.role === 'editor' ? tr("Редактор") : project?.member_count ? tr("Общий проект") : tr("Личный");
        return [item.name || item.title || tr("Без названия"), kind === 'chat' && project?.name, role].filter(Boolean).join(' · ');
      };
      let ambiguous = false;
      target.replaceChildren(...groups.filter(([, , items]) => items.length).map(([label, kind, items]) => {
        const names = items.map(i => i.name || i.title || '');
        return el('optgroup', { label }, ...items.map((item, i) => {
          const same = names.indexOf(names[i]) !== names.lastIndexOf(names[i]);
          ambiguous ||= same;
          return el('option', { value: item.id, 'data-kind': kind }, labelFor(item, kind) + (same ? ' · ' + item.id.slice(-8) : ''));
        }));
      }));
      note.textContent = target.options.length ? '' : tr("Создайте чат или проект, чтобы добавить файл");
      target.disabled = !target.options.length;
      if (ambiguous) target.selectedIndex = -1;
      save.disabled = target.selectedIndex < 0;
      target.onchange = () => { save.disabled = target.selectedIndex < 0; };
    } catch (error) {
      note.textContent = words(error);
    }
  }
  let pausedForLock = false;
  function pausePolling() {
    pausedForLock = true;
    clearTimeout(poll);
    clearTimeout(queueTimer);
  }
  document.addEventListener('studio-unlocked', () => {
    if (!pausedForLock) return;
    pausedForLock = false;
    void history().catch(failure);
    void refresh();
  }, { signal });
  async function refresh() {
    if (!selected || signal.aborted) return;
    clearTimeout(poll);
    const mine = ++revision;
    try {
      const job = await request('GET', `/jobs/${selected}`, undefined, { unlock: false });
      if (mine !== revision || signal.aborted) return;
      paint(job);
      if (ACTIVE.has(job.state)) poll = setTimeout(refresh, 1000);
    } catch (error) {
      if (mine !== revision || signal.aborted) return;
      if (error.status === 423) return pausePolling();
      failure(error);
      if (error.status !== 404) poll = setTimeout(refresh, 4000);
    }
  }
  async function history() {
    const mine = ++historyVersion;
    clearTimeout(queueTimer);
    const result = await request('GET', '/jobs', undefined, { unlock: false }).catch(error => {
      if (error.status === 423) return pausePolling();
      throw error;
    });
    if (!result) return;
    const { items } = result;
    if (signal.aborted || mine !== historyVersion) return;
    const jobs = items.filter((item) => item.kind === kind || item.kind === `doctor-${kind}`);
    const active = jobs.filter(item => ACTIVE.has(item.state)).reverse();
    if (pending.some(item => !active.some(other => other.id === item.id))) void library.load();
    pending = active;
    updateStart();
    if (fields.active) {
      fields.active.replaceChildren(...active.map((item, i) => {
        const label = item.name || item.destination || tr("Загрузка");
        const row = button('', () => {
          if (busy) return;
          reset(item.id);
          recent.value = item.id;
          void refresh();
          const viewport = activity.closest('.media-workbench');
          if (activity.offsetTop > viewport.scrollTop + viewport.clientHeight / 2)
            viewport.scrollTop = activity.offsetTop;
        }, 'media-queue-item');
        row.append(el('span', {}, (i + 1) + '. ' + label), el('span', {}, title(item.state)
          + (item.state === 'running' && item.progress != null ? ' · ' + item.progress + '%' : '')));
        return row;
      }));
    }
    if (active.length) queueTimer = setTimeout(() => history().catch(failure), 1500);
    if (recent.options.length !== jobs.length + 1 || jobs.some((job, i) => recent.options[i + 1].value !== job.id))
      recent.replaceChildren(el('option', { value: '' }, prompt), ...jobs.map((job) =>
        el('option', { value: job.id }, jobLabel(job))));
    else jobs.forEach((job, i) => {
      const option = recent.options[i + 1];
      if (option.textContent !== jobLabel(job)) option.textContent = jobLabel(job);
    });
    if (selected) recent.value = selected;
    else if (jobs.length) {
      reset((active[0] || jobs[0]).id);
      recent.value = selected;
      void refresh();
    }
  }
  recent.onchange = () => {
    reset(recent.value);
    void refresh();
  };
  async function start(body, inputs, previous = null) {
    if (busy || !ready) return;
    let staged = null;
    const follow = download && currentState === 'running' ? selected : null;
    busy = true;
    controls();
    try {
      const names = inputs.map(file => file.webkitRelativePath || file.name);
      if (new Set(names).size !== names.length)
        throw new Error(tr("Два исходника имеют одинаковый путь. Переименуйте файл или измените выбор."));
      const config = await request('GET', '');
      if (body.kind === 'edit' && inputs.reduce((size, file) => size + file.size, 0) > config.upload_max)
        throw new Error(tr("Превышен предел размера исходных файлов"));
      const endpoint = previous ? `/jobs/${previous}/resume` : '/jobs';
      const job = await request('POST', endpoint, body).catch(error => {
        if (error.code !== 'media_confirm' || !window.confirm(words(error))) throw error;
        return request('POST', endpoint, body, { headers: { 'x-studio-confirmed': '1' } });
      });
      if (previous && job.state !== 'uploading') {
        reset(job.id);
        paint(job);
        void history().catch(failure);
        void refresh();
        return;
      }
      staged = job.id;
      reset(job.id);
      currentState = 'uploading';
      showMessage(title(currentState), currentState);
      progress.hidden = false;
      controls();
      upload = new AbortController();
      const uploading = AbortSignal.any([signal, upload.signal]);
      for (const [index, file] of inputs.entries()) {
        showMessage(tr("Загрузка файла {0} из {1}…", index + 1, inputs.length), currentState);
        await request('PUT', `/jobs/${job.id}/input`, file, { signal: uploading,
          headers: { 'x-studio-filename': encodeURIComponent(file.webkitRelativePath || file.name) } });
        progress.value = (index + 1) * 100 / inputs.length;
      }
      const active = await request('POST', `/jobs/${job.id}/start`, undefined, { signal: uploading });
      staged = null;
      if (body.download) fields.submitted(body.download.urls);
      else if (body.edit && change === submittedChange) { fields.submitted(); drafts.delete(kind); }
      if (follow && active.state === 'queued') reset(follow);
      else paint(active);
      void history().catch(failure);
      void refresh();
    } catch (error) {
      if (!signal.aborted && error.name !== 'AbortError') {
        if (previous) failure(error);
        else formError.textContent = words(error);
      }
      if (error.code === 'media_space' && !signal.aborted) {
        if (error.detail?.required) {
          const text = tr("Для обработки нужно {0} с учётом резерва. На диске свободно {1}.",
            sizeText(error.detail.required), sizeText(error.detail.disk_free));
          if (previous) showMessage(text, 'failed');
          else formError.textContent = text;
        }
        void library.load();
      }
      if (staged) {
        const id = staged;
        const cleanup = { signal: undefined, keepalive: true };
        await request('DELETE', `/jobs/${id}?uploading_only=true`, undefined, cleanup).catch(() => {});
        if (!signal.aborted && selected === id) {
          const state = await request('GET', `/jobs/${id}`).catch(() => null);
          if (state && selected === id && state.state !== 'uploading') {
            paint(state);
            if (ACTIVE.has(state.state)) void refresh();
            else if (error.name !== 'AbortError') failure(error);
            void history().catch(failure);
            return;
          }
          if (!state && !error.status) {
            poll = setTimeout(refresh, 1500);
            return;
          }
        }
      }
      if (currentState === 'uploading') {
        currentState = '';
        clearTimeout(poll);
        if (!signal.aborted && error.name === 'AbortError') void refresh();
      }
    } finally {
      upload = null;
      busy = false;
      controls();
    }
  }
  form.onsubmit = (event) => {
    event.preventDefault();
    formError.textContent = '';
    if (singleFrame()) { try { fields.saveFrame(); } catch (e) { formError.textContent = words(e); } return; }
    if (operation) { extras.submit(); return; }
    try {
      const { body, inputs } = fields.read();
      submittedChange = change;
      if (form.reportValidity()) void start(body, inputs);
    } catch (error) {
      formError.textContent = words(error);
    }
  };
  const clear = button(tr("Очистить лог"), () => {
    cleared = logSource;
    logOffset = cleared.length;
    log.textContent = '';
  });
  form.addEventListener('input', () => { formError.textContent = ''; });
  form.addEventListener('invalid', ({ target }) => {
    const group = target.closest('details');
    if (group) group.open = true;
    if (target.validity.patternMismatch && target.title) formError.textContent = target.title;
  }, true);
  form.append(el('div', { class: 'media-form-footer' }, line(startButton, retry), formError));
  const jobsTitle = `media-${kind}-jobs-title`;
  const activity = el('section', { class: 'media-card media-activity', 'aria-labelledby': jobsTitle },
    el('h2', { class: 'media-card-title', id: jobsTitle }, icon('jobs'), tr("Задания")),
    recent, el('div', { class: 'media-job-status' }, message, progress, fileProgressGroup, transfers, stopButton, resumeButton),
    results, archive,
    disclosure(tr("Журнал и диагностика"), 'doc',
      log, pair(tr("Команда"), command), clear, version, line(doctor, updates)));
  const panel = el('section', { id: `media-${kind}`, role: 'tabpanel', 'aria-labelledby': `media-tab-${kind}`,
    class: 'media-layout' }, form, activity);
  let change = 0, submittedChange = -1;
  const defaults = fields.snapshot();
  const original = JSON.stringify(defaults.values);
  const saved = drafts.get(kind);
  if (saved) fields.restore(saved);
  function remember() {
    if (signal.aborted) return;
    change++;
    const draft = fields.snapshot();
    if (download && !draft.url && !draft.urls.length) drafts.delete(kind);
    else if (!download && !draft.selected.length && JSON.stringify(draft.values) === original) drafts.delete(kind);
    else drafts.set(kind, draft);
  }
  form.addEventListener('media-draft', remember);
  form.addEventListener('input', event => {
    if (event.target.name || event.target === fields.url || event.target.closest('.media-flag')) remember();
  });
  form.addEventListener('change', event => {
    if (event.target.name || event.target === fields.url || event.target.closest('.media-flag')) remember();
    updateStart();
    controls();
  });
  updateStart();
  controls();
  signal.addEventListener('abort', () => fields.releaseFrame?.(), { once: true });
  async function load() {
    retry.disabled = true;
    try {
      const config = await request('GET', '');
      if (signal.aborted) return;
      ready = config.ready;
      const tool = download ? 'yt-dlp' : 'ffmpeg';
      version.textContent = config.versions?.[tool] ? tool + ' · ' + config.versions[tool] : tool;
      fields.enable(config);
      if (!ready) showMessage(tr("Обработчик медиа на сервере недоступен"), 'failed');
      else if (!selected) showMessage(idle);
      await Promise.all([history(), presets?.load()]);
    } catch (error) { failure(error); }
    finally { retry.hidden = ready; retry.disabled = false; controls(); }
  }
  signal.addEventListener('abort', () => { clearTimeout(poll); clearTimeout(queueTimer); }, { once: true });
  return {
    panel,
    load, unavailable: () => !ready && !retry.disabled,
    clearDraft() {
      form.reset();
      fields.restore(defaults);
      updateStart();
      controls();
    },
    transferring: () => !!upload,
    cancelTransfer: () => upload?.abort(),
    shortcut(action, file) {
      if (!action) return;
      extras.select(action, file);
      fields.shortcut(action, file);
      updateStart(); controls();
    },
    choose: addSources,
    reload: () => { if (!busy && selected) void refresh(); },
    async sources(ids) {
      try {
        const items = await mediaSources(ids, signal);
        if (!signal.aborted) addSources(items);
      } catch (e) { failure(e); }
    },
    openJob(id) { if (id && id !== selected && !busy) { reset(id); recent.value = id; void refresh(); } },
  };
}

let mounted;

export function mount(host, ctx) {
  const controller = new AbortController();
  const choices = [['download', 'save', tr("Скачать")], ['edit', 'pencil', tr("Редактор")]];
  if (me?.yandex_disk) choices.push(['yandex-disk', 'folder', tr("Яндекс Диск")]);
  const tabs = el('div', { class: 'section-tabs', role: 'tablist', 'aria-label': tr("Медиа") });
  const head = groupHeader(tr("Медиа"), 'media-tabs');
  head.append(tabs);
  const root = el('div', { class: 'media-workbench' });
  const library = mediaLibrary(controller.signal, files => {
    entries.find(e => e.kind === 'edit').choose(files);
    location.hash = '#/media/edit';
    root.scrollTop = 0;
  }, () => entries.forEach(e => e.reload?.()));
  const entries = choices.map(([kind, glyph, label]) => {
    const tab = el('a', { role: 'tab', id: `media-tab-${kind}`, href: `#/media/${kind}`,
      'aria-controls': `media-${kind}`, 'aria-label': label, title: label }, icon(glyph), el('span', {}, label));
    const ui = kind === 'yandex-disk' ? diskPanel(controller.signal) : tabPanel(kind, controller.signal, library);
    tabs.append(tab);
    root.append(ui.panel);
    return { kind, tab, ...ui, loaded: false };
  });
  tabs.onkeydown = (event) => {
    if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
    const current = entries.findIndex(({ tab }) => tab === document.activeElement);
    const step = event.key === 'ArrowLeft' ? -1 : 1;
    const index = event.key === 'Home' ? 0 : event.key === 'End' ? entries.length - 1
      : (current + step + entries.length) % entries.length;
    event.preventDefault();
    entries[index].tab.focus();
    entries[index].tab.click();
  };
  root.append(library.node);
  mounted = { controller, entries, root, library };
  window.addEventListener('beforeunload', warnBeforeUnload);
  host.replaceChildren(head, root);
  update(ctx);
}

export function update(ctx) {
  if (!mounted) return;
  mounted.hash = location.hash;
  mounted.history = history.state;
  const selected = mounted.entries.find(({ kind }) => kind === ctx.id)?.kind ?? 'download';
  mounted.library.node.hidden = selected === 'yandex-disk';
  if (!mounted.library.node.hidden) void mounted.library.load();
  for (const entry of mounted.entries) {
    const active = entry.kind === selected;
    entry.panel.hidden = !active;
    entry.tab.tabIndex = active ? 0 : -1;
    entry.tab.setAttribute('aria-selected', String(active));
    if (active) {
      entry.shortcut?.(ctx.query.get('action'), ctx.file);
      if (selected === 'edit' && ctx.query.has('source')) void entry.sources(ctx.query.getAll('source'));
      entry.openJob?.(ctx.query.get('id'));
    }
    if (active && (!entry.loaded || entry.unavailable?.())) {
      entry.loaded = true;
      void entry.load();
    }
  }
}

function transferring() {
  return mounted?.entries.some(entry => entry.transferring?.());
}

function warnBeforeUnload(event) {
  if (!transferring() || mounted.leaveConfirmed || history.state?.studioRefresh === 'auto') return;
  event.preventDefault();
  event.returnValue = '';
}

document.addEventListener('studio-before-auto-refresh', event => {
  if (!transferring()) return;
  event.detail?.add('media', tr("Идёт передача файлов"));
  event.preventDefault();
});

export function hold() {
  if (!transferring() || mounted.leaveConfirmed || /^#\/media(?:[/?]|$)/.test(location.hash)) return false;
  const target = location.hash;
  const existingEntry = !!history.state?.entry;
  if (existingEntry) history.pushState(mounted.history, '', mounted.hash);
  else history.replaceState(mounted.history, '', mounted.hash);
  mounted.leaveDialog?.close();
  const abort = el('button', { type: 'button', class: 'btn btn-danger' }, tr("Прервать и уйти"));
  const dialog = openDialog(mounted.root, { id: 'media-transfer-leave', title: tr("Прервать передачу файлов?"),
    actions: [abort], cancelText: tr("Остаться") });
  abort.onclick = () => {
    mounted.leaveConfirmed = true;
    mounted.entries.forEach(entry => entry.cancelTransfer?.());
    dialog.close();
    if (existingEntry) history.back();
    else location.replace(target);
  };
  mounted.leaveDialog = dialog;
  dialog.addEventListener('close', () => {
    if (mounted?.leaveDialog === dialog) mounted.leaveDialog = null;
  }, { once: true });
  return true;
}

export function unmount() {
  window.removeEventListener('beforeunload', warnBeforeUnload);
  mounted?.controller.abort();
  mounted?.root.remove();
  mounted = null;
}
