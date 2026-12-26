/* Раздел «Настройки» (#/settings, #/settings/<раздел>) — вариант А спеки 2026-10-20 (раздел 6.2).
 *
 * «Разделы» — группы и разделы в порядке рельса, включая «Агенты» (умолчания чатов и компьютеры)
 * и «Очистка данных · Cleaner». «Учётка»: «Оформление» (тема и акцент
 * учётки, шрифт, масштаб, плотность и нижняя панель этого устройства, часовой пояс — appearance.js),
 * «Навыки» (библиотека навыков учётки и кнопки пустого чата «Агентов» — skills.js), «Защита» (пароль, блокировка и PIN, ключи устройства; сессии, доступы и ссылки, аварийный выход и журнал безопасности —
 * account-security.js), «Уведомления» (push, ntfy), «Данные» (хранилище, выгрузка, удаление истории),
 * «Ввод и интернет» (голосовой ввод, ключ Exa). Прежние адреса (`other` — «Прочее», `dictation`, `model-sources`) ведут
 * на новые (OLD_IDS). Справа — выбранный раздел: его
 * подключения карточками (имя, адрес, хвост ключа, «Модели», меню «⋯»: изменить, профиль (в «Чате»,
 * connection-profile.js), убрать из раздела, удалить подключение целиком), галочки моделей и одна модель по умолчанию (радио);
 * «+ Адрес для раздела» — уже заведённое подключение или новый адрес (у шлюзов srvllm и s06 — галочка «Добавить
 * во все разделы этого шлюза», отмечена, пока у учётки нет подключений). Галочка и радио сохраняются
 * сразу; отказ — словами в строке статуса раздела.
 * В «Проектах» порядок карточек API и MCP задаёт порядок подключений в меню моделей.
 *
 * Модели: у шлюза srvllm вне чата — его встроенный перечень (`catalog`), прочее — после «Обновить
 * модели» (`GET …/found`, через сервер). Список прямого подключения берёт браузер (modelsOf: токен и
 * адрес — из одного ответа /token, токен живёт только в памяти запроса; сервис без CORS — словами).
 * Отмеченная модель, которой нет в найденном списке, остаётся отмеченной с пометкой «не найдена».
 * Подключение, убранное из списка администратора (`dropped`), спрашивается у сервера: он скажет это словами.
 *
 * «Проверить» и паспорт под шапкой карточки, «Пробный ответ» у отмеченных моделей чата не-srvllm
 * подключений — passport.js; найденные проверкой модели встают в найденные. Только в своих настройках.
 *
 * В «Речи» своих настроек — ещё «Голоса» (образцы для озвучки srvllm): запись 5–15 с файлом или
 * с микрофона, текст из ASR с возможностью правки и имя; voice-editor.js редактирует голос и его образцы.
 *
 * settingsView — и для панели администратора (базы API — /api/admin/users/<id>/…, разделы
 * переключаются на месте, из «Учётки» — только «Голосовой ввод»; личных настроек, голосов и прямого списка моделей нет). На телефоне без раздела
 * в адресе — список разделов, с разделом — его экран со ссылкой «‹ Настройки». */
import { message, tr } from './i18n.js';
import { api, loadMe, me } from './api.js';
import { emailBlock } from './email-settings.js';
import { totpBlock } from './totp-settings.js';
import { accessBlock, emergencyBlock, securityEventsBlock, sessionsBlock } from './account-security.js';
import { accountLookBlock, deviceLookBlock } from './appearance.js';
import { openMobileNavigationEditor } from './mobile-navigation.js';
import { DEFAULT_TIMEZONE } from './time.js';
import { mirrorsBlock } from './mirror-list.js';
import { ntfyBlock } from './ntfy-settings.js';
import { notifyPrefsBlock } from './notify-prefs.js';
import { soundBlock } from './sound.js';
import { connectionForm, editConnection, SECTION_NAMES, sectionsText } from './connection-form.js';
import { profileDialog } from './connection-profile.js';
import { reorderConnections } from './connection-order.js';
import { holdVoiceEditor } from './voice-editor.js';
import { check, passportBlock, probe, PROBE_WARNING } from './passport.js';
import { agentDownload, androidInstaller, button, el, field, openDialog, showError, words } from './ui.js';
import { icon } from './icons.js';
import { pageVersion } from './stale.js';
import { modelLabel, orderModels, orderSourceGroups, sourceGroup } from './models.js';
import { editModelOptions } from './model-options.js';
import { chatMcpBlock, agentMcpBlock } from './mcp-settings.js';
import { rolesBlock } from './roles.js';
import { skillsBlock } from './skills.js';
import { knowledgeBlock } from './knowledge.js';
import { statsBlock } from './chat-stats.js';
import { glossaryBlock } from './translate-glossary.js';
import { smtpSettings } from './smtp-settings.js';
import { httpsSettings } from './https-settings.js';
import { cleanerAccessBlock } from './cleaner-access.js';
import { NAVIGATION, NAMES, navigationId } from './sections-meta.js';
import { sectionTabs } from './section-tabs.js';
import { diskSettingsBlock } from './yandex-disk.js';
import { say, status } from './settings-fields.js';
import { agentsBlock, codeDefaultsBlock } from './settings-agents.js';
import { computerPinBlock, lockBlock, passwordBlock } from './settings-security.js';
import { accountNameBlock, deleteAccountBlock, memoryBlock, storageBlock, wipeBlock } from './settings-data.js';
import { dictationLanguageBlock, exaBlock, voicesBlock } from './settings-input.js';
import { notifyBlock } from './settings-notifications.js';

export { modelLabel };
export { sizeText, filesText, recordsText, momentText, queueText } from './settings-fields.js';

export const CORS = tr("Сервис не разрешает запросы из браузера (CORS) — подключите его через сервер");

const SEARCH_FROM = 8;

/* принудительный режим Cleaner (cleaner_route.forced): переключатель внешнего подключения включён и заблокирован */
const cleanerLocked = () => tr("Администратор требует Cleaner для всех внешних моделей: переключатель включён и заблокирован.");

/* ---- модели прямого подключения ------------------------------------------------ */

export async function directModelItems(conn) {
  let token;
  let url;
  try {
    ({ token, models_url: url } = await api('GET', `/api/connections/${conn.id}/token`));
  } catch (err) {
    if (err.status === 403 || err.status === 404) throw new Error(tr("Токен этого подключения браузеру не выдаётся"));
    throw err;
  }
  let response;
  try {
    response = await fetch(url, { headers: { Authorization: `Bearer ${token}` },
      credentials: 'omit', referrerPolicy: 'no-referrer', cache: 'no-store' });
  } catch (err) {
    if (err instanceof TypeError) throw new Error(CORS);
    throw err;
  }
  if (response.status === 401 || response.status === 403) throw new Error(tr("Сервис не принял токен ({0})", response.status));
  if (!response.ok) throw new Error(tr("Сервис не отдал список моделей ({0})", response.status));
  let data;
  try {
    data = (await response.json()).data;
  } catch {
    throw new Error(tr("Сервис ответил не списком моделей"));
  }
  return (Array.isArray(data) ? data : []).filter(m => typeof m?.id === 'string');
}

/** Имена моделей своего подключения: через сервер — GET /api/connections/<id>/models, прямое — браузер. */
export async function modelsOf(conn) {
  if (conn.proxied) return (await api('GET', `/api/connections/${conn.id}/models`)).items.map((m) => m.id);
  return (await directModelItems(conn)).map(m => m.id);
}

/** «Нижняя панель» телефона — тот же редактор, что в листе «Ещё» (mobile-navigation.js); на широком экране скрыт. */
function mobileNavBlock() {
  const open = button(tr("Настроить нижнюю панель"), { class: 'btn', id: 'appearance-mobile-nav-open',
    'aria-haspopup': 'dialog' }, () => openMobileNavigationEditor(open));
  return el('section', { class: 'block appearance-mobile-nav' }, el('h2', {}, tr("Нижняя панель")),
    el('p', { class: 'muted small scope-note' }, tr("Это устройство — этот браузер и учётка.")),
    el('p', { class: 'muted small' }, tr("На телефоне: все разделы в один ряд или 3–4 основных и «Ещё». Та же настройка — в листе «Ещё».")), open);
}

function deviceZone() {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || null;
  } catch {
    return null;
  }
}

function offsetOf(zone) {
  try {
    const name = new Intl.DateTimeFormat('en-US', { timeZone: zone, timeZoneName: 'longOffset' })
      .formatToParts(Date.now()).find((part) => part.type === 'timeZoneName')?.value || '';
    return name === 'GMT' ? 'UTC+00:00' : name.replace('GMT', 'UTC');
  } catch {
    return '';
  }
}

function timezoneBlock(refreshTimes) {
  // пояс этого устройства — первым, у каждого — смещение сейчас: искать среди четырёхсот имён IANA вслепую не нужно
  const device = deviceZone();
  const zones = [...new Set([DEFAULT_TIMEZONE, 'UTC', me.timezone, device,
    ...(Intl.supportedValuesOf?.('timeZone') || [])].filter(Boolean))].sort();
  if (device) zones.unshift(...zones.splice(zones.indexOf(device), 1));
  const label = (zone) => {
    const name = zone === DEFAULT_TIMEZONE ? tr("Москва (Europe/Moscow)") : zone;
    const offset = offsetOf(zone);
    return `${offset ? `${offset} · ` : ''}${name}${zone === device ? tr(" — это устройство") : ''}`;
  };
  const select = el('select', { class: 'input', id: 'timezone' }, ...zones.map((zone) =>
    el('option', { value: zone }, label(zone))));
  select.value = me.timezone || DEFAULT_TIMEZONE;
  const note = status('timezone-status');
  const save = button(tr("Сохранить"), { class: 'btn', id: 'timezone-save' }, async () => {
    save.disabled = select.disabled = true;
    try {
      const profile = await api('PATCH', '/api/me', { timezone: select.value });
      me.timezone = profile.timezone;
      refreshTimes();
      document.dispatchEvent(new Event('studio-me'));
      say(note, tr("Часовой пояс сохранён"), 'ok');
    } catch (err) {
      say(note, words(err), 'error');
    } finally {
      save.disabled = select.disabled = false;
    }
  });
  return el('section', { class: 'block' }, el('h2', {}, tr("Часовой пояс")),
    el('p', { class: 'muted small scope-note' }, tr("Вся учётка — на всех ваших устройствах.")),
    el('p', { class: 'muted small' }, tr("Для дат, времени и поиска на всех ваших устройствах, а также календарной даты в контексте чата — через сервер, напрямую и через Cleaner. По умолчанию — Москва.")),
    field(tr("Часовой пояс"), select, select.id), el('div', { class: 'row' }, save, note));
}

/** Разделы и их вкладки — в порядке рельса; «Учётка» — личные группы. */
const ACCOUNT_IDS = ['appearance', 'skills', 'security', 'notifications', 'data', 'input'];

const OLD_IDS = { other: 'security', dictation: 'input', 'model-sources': 'chat' };

const PERSONAL = new Set(['code', 'appearance', 'skills', 'security', 'notifications', 'data', 'smtp', 'https']);   // ответ разделов их не перерисовывает

export function settingsView(host, { sections: base, connections: connBase, section = null, hash = false,
  other = false, direct = false, voices = false, onChange = null, shared = false, access = null, profiles = false }) {
  const names = { ...SECTION_NAMES, cleaner: tr("Очистка данных · Cleaner"), code: NAMES.code, appearance: tr("Оформление"),
    skills: tr("Навыки"), security: tr("Профиль и защита"), notifications: tr("Уведомления"), data: tr("Данные"), smtp: 'SMTP',
    https: tr("Домен и HTTPS"), input: other ? tr("Ввод и интернет") : tr("Голосовой ввод") };
  // панель администратора (other = false): разделы без «Агентов» и Cleaner, из «Учётки» — только голосовой ввод
  const sectionGroups = NAVIGATION.flatMap(({ id, name, sections }) => {
    const members = sections.filter((s) => (s.settings !== false && (other || s.id !== 'code'))
      || (other && s.id === 'cleaner'));
    return members.length ? [{ id, name: names[id] || name, members: members.map((s) => s.id) }] : [];
  });
  const sectionIds = sectionGroups.flatMap(({ members }) => members);
  const accountIds = other ? [...ACCOUNT_IDS, ...(me?.is_admin ? ['smtp'] : []), ...(me?.managed_https ? ['https'] : [])] : ['input'];
  const ids = [...sectionIds, ...accountIds];
  const nav = el('nav', { class: 'settings-nav', 'aria-label': tr("Разделы настроек") });
  const panel = el('div', { class: 'settings-panel' });
  const tabs = sectionTabs('#/settings/', hash ? null : show);
  const back = hash ? el('a', { class: 'settings-back', href: '#/settings' }, tr("‹ Настройки"))
    : button(tr("‹ Разделы"), { class: 'btn-link settings-back' }, () => show(null));
  const download = other ? agentDownload() : null;
  const root = el('div', { class: 'settings' }, ...(download ? [download] : []), nav,
    el('div', { class: 'settings-pane' }, back, tabs.node, panel));
  const note = el('p', { class: 'status section-status', 'aria-live': 'polite' });
  const found = new Map();        // `<раздел>:<подключение>` → модели, возвращённые API
  const checkErrors = new Map();  // подключение → отказ последней проверки (в блоке паспорта)
  const checking = new Set();     // подключения, которые проверяются сейчас
  const opened = new Set();       // `<раздел>:<подключение>` — паспорт раскрыт
  let data = { sections: [] };
  let dictationHost = null;
  let releaseRequest = null;
  const start = moved(section);
  let current = ids.includes(start) ? start : null;

  /** Прежний адрес («Прочее», голосовой ввод) — на новое место; в адресной строке — заменой, без новой записи. */
  function moved(id) {
    if (!(id in OLD_IDS)) return id;
    if (hash) history.replaceState(history.state, '', `#/settings/${OLD_IDS[id]}`);
    return OLD_IDS[id];
  }

  const accountGroups = accountIds.map((id) => ({ id, name: names[id], members: [id] }));
  for (const [title, list] of [[tr("Разделы"), sectionGroups], [tr("Учётка"), accountGroups]]) {
    if (!shared) nav.append(el('h2', { class: 'settings-group' }, title));
    for (const { id, name, members: [first] } of list) {
      const link = el('a', { href: `#/settings/${first}`, 'data-section': id }, name);
      if (!hash) {
        link.addEventListener('click', (event) => {
          event.preventDefault();
          show(first);
        });
      }
      nav.append(link);
    }
  }

  let searchFocus = null;
  if (other) {
    const search = el('input', { type: 'search', class: 'input', placeholder: tr("Найти настройку"),
      'aria-label': tr("Найти настройку") });
    const results = el('div', { class: 'settings-results' });
    const aliases = { speech: 'озвучить озвучка голос speak speech synthesis voice text to speech',
      transcribe: 'расшифровать расшифровка запись transcribe recording transcription',
      appearance: 'цвет акцент color colour accent', chat: 'чаты chats api mcp подключения порядок connections order', input: 'диктовка dictation',
      security: 'прочее other' };
    nav.prepend(search, results);
    search.oninput = () => {
      const query = search.value.trim().toLowerCase();
      results.replaceChildren();
      if (!query) return;
      for (const id of ids) {
        const group = sectionGroups.find(g => g.members.includes(id));
        const title = [group?.name, names[id]].filter((s, i, a) => s && a.indexOf(s) === i).join(' → ');
        if (!(title + ' ' + (aliases[id] || '')).toLowerCase().includes(query)) continue;
        const link = el('a', { href: '#/settings/' + id }, title);
        link.onclick = event => {
          if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
          const control = id === 'appearance' ? 'input[name="appearance-accent"]:checked'
            : id === 'speech' && /голос|voice/i.test(query) ? '#voice-add'
            : 'button:not(:disabled), select:not(:disabled), input:not(:disabled)';
          searchFocus = { id, control };
          if (!hash || location.hash === link.hash) {
            event.preventDefault();
            show(id);
          }
        };
        results.append(link);
      }
    };
  }
  if (other && pageVersion) nav.append(el('p', { class: 'muted small', id: 'studio-version' }, `Studio ${pageVersion}`));

  async function changed() {
    await reload();
    if (onChange) await onChange();
  }

  function sectionOf(id) {
    return data.sections.find((s) => s.id === id);
  }

  async function saveModels(s, conn, names, box) {
    const checked = names.filter((m) => box.querySelector(`input.model-check[value="${CSS.escape(m)}"]`).checked);
    await putModels(s, conn, checked);
  }

  async function putModels(s, conn, models) {
    try {
      await api('PUT', `${base}/${s.id}/links/${conn.id}`, { models });
      say(note, '');
    } catch (err) {
      say(note, words(err), 'error');
    }
    await changed();
  }

  async function saveDefault(s, conn, model) {
    try {
      await api('PUT', `${base}/${s.id}/default`, { connection_id: conn.id, model });
      say(note, '');
    } catch (err) {
      say(note, words(err), 'error');
    }
    await changed();
  }

  async function refresh(s, conn) {
    say(note, tr("Загружаю список моделей…"));
    try {
      // прямое подключение: список берёт браузер; через сервер, убранное из списка (и в панели) — GET …/found
      const items = direct && !conn.proxied && !conn.dropped ? await modelsOf(conn)
        : (await api('GET', `${base}/${s.id}/links/${conn.id}/found`)).items;
      found.set(`${s.id}:${conn.id}`, items);
      say(note, shared ? '' : items.length ? tr("Найдено моделей: {0}", items.length) : tr("Сервис не назвал ни одной модели"));
    } catch (err) {
      say(note, words(err), 'error');
    }
    render();
  }

  async function runCheck(s, conn) {
    checking.add(conn.id);
    checkErrors.delete(conn.id);
    render();
    try {
      const answer = await check(conn, !conn.proxied && !conn.dropped);
      for (const [section, items] of Object.entries(answer.found)) found.set(`${section}:${conn.id}`, items);
      opened.add(`${s.id}:${conn.id}`);
    } catch (err) {
      checkErrors.set(conn.id, words(err));
    }
    checking.delete(conn.id);
    await reload();                  // паспорт — в подключении
  }

  function tryModel(s, conn, model) {
    const send = button(tr("Отправить"), { class: 'btn btn-accent', id: 'probe-send' });
    const fail = el('p', { class: 'error' });
    const dialog = openDialog(host, { id: 'probe-dialog', title: tr("Пробный ответ"), actions: [send], body: [
      el('p', {}, tr("Модель «{0}» подключения «{1}».", modelLabel(model), conn.name)), el('p', {}, PROBE_WARNING), fail] });
    send.addEventListener('click', async () => {
      send.disabled = true;
      try {
        await probe(conn, model, !conn.proxied && !conn.dropped);
        dialog.close();
        opened.add(`${s.id}:${conn.id}`);
        await reload();
      } catch (err) {
        fail.textContent = words(err);
        send.disabled = false;
      }
    });
  }

  function remove(conn) {
    const yes = button(tr("Удалить"), { class: 'btn btn-danger', id: 'conn-delete-confirm' });
    const fail = el('p', { class: 'error' });
    const used = sectionsText(conn.sections);
    const chats = el('p', { class: 'muted', id: 'conn-delete-chats' });
    // их можно сразу перевести на другую модель «Чата» (POST /api/chats/move до удаления); умолчание раздела — выбрано
    const chat = sectionOf('chat');
    const move = el('select', { class: 'input', id: 'conn-delete-move' }, el('option', { value: '' }, tr("не переводить")),
      ...(chat?.links || []).filter(({ connection: c }) => c.id !== conn.id)
        .flatMap(({ connection: c, models }) => models.map((m) => el('option', { value: `${c.id}:${m}` }, `${modelLabel(m)} · ${c.name}`))));
    const preferred = chat?.default ? `${chat.default.connection_id}:${chat.default.model}` : '';
    if ([...move.options].some((o) => o.value === preferred)) move.value = preferred;
    const moveRow = field(tr("Перевести диалоги на"), move, 'move');
    moveRow.hidden = true;
    const dialog = openDialog(host, { id: 'conn-delete-dialog', title: tr("Удалить подключение?"), actions: [yes], body: [
      el('p', {}, `«${conn.name}» — ${conn.base_url}`),
      el('p', { class: 'muted' }, used ? tr("Подключение участвует в разделах: {0}. Оно уйдёт из всех.", used) : tr("Подключение не участвует ни в одном разделе.")),
      chats, moveRow, fail] });
    // свои диалоги на подключении (в панели администратора чужих диалогов нет): после удаления их ход попросит
    // выбрать модель (`connections.delete` обнуляет `connection_id`)
    let count = 0;
    function loadChats() {
      fail.replaceChildren();
      yes.disabled = true;
      api('GET', '/api/chats').then(({ items }) => {
        count = items.filter((c) => c.connection_id === conn.id).length;
        if (count) chats.textContent = tr("Диалогов на этом подключении: {0}. Они останутся, но продолжить их можно будет только с другой моделью.", count);
        moveRow.hidden = !count || move.options.length < 2;
        yes.disabled = false;
      }).catch(err => { fail.replaceChildren(words(err), ' ', button(tr('Повторить'), { type: 'button' }, loadChats)); });
    }
    if (direct) loadChats();
    yes.addEventListener('click', async () => {
      yes.disabled = true;
      try {
        if (count && !moveRow.hidden && move.value) {
          const [connId, ...rest] = move.value.split(':');
          await api('POST', '/api/chats/move', { from_connection_id: conn.id, connection_id: Number(connId), model: rest.join(':') });
        }
        await api('DELETE', `${connBase}/${conn.id}`);
        dialog.close();
        await changed();
      } catch (err) {
        fail.textContent = words(err);
        yes.disabled = false;
      }
    });
  }

  /* «Через Cleaner» в меню «⋯» подключения (cleaner_route.routes): внешнему `openai`, пока администратор настроил
   * Cleaner (`cleaner_offer`). В принудительном режиме (`cleaner_locked`) включён и заблокирован — с пояснением. */
  function cleanerSwitch(conn) {
    if (!conn.cleaner_offer) return null;
    const box = el('input', { type: 'checkbox', class: 'link-cleaner', checked: conn.via_cleaner || conn.cleaner_locked,
      disabled: conn.cleaner_locked });
    box.addEventListener('change', async () => {
      box.disabled = true;
      try {
        await api('PATCH', `${connBase}/${conn.id}`, { via_cleaner: box.checked });
        say(note, '');
      } catch (err) {
        box.checked = !box.checked;
        box.disabled = false;
        say(note, words(err), 'error');
        return;
      }
      await changed();
    });
    return el('div', { class: 'link-cleaner-row' }, el('label', { class: 'check' }, box, tr("Через Cleaner")),
      el('p', { class: 'muted small link-cleaner-note' }, conn.cleaner_locked ? cleanerLocked()
        : tr("Текст уходит модели через Cleaner: чувствительные данные заменяются, ключ подключения остаётся в Studio. Только чат и перевод, без картинок.")));
  }

  function linkCard(s, link) {
    const conn = link.connection;
    const inherited = conn.shared && !shared;
    const known = found.get(`${s.id}:${conn.id}`);
    const offer = [...new Set([...(link.catalog || []), ...(known || [])])];
    const names = [...link.models, ...offer.filter((m) => !link.models.includes(m))];
    const label = (m) => link.model_options?.[m]?.label || link.model_labels?.[m] || modelLabel(m);
    const box = el('ul', { class: 'models' });
    for (const m of orderModels(names, label)) {
      const checked = link.models.includes(m);
      const check = el('input', { type: 'checkbox', class: 'model-check', value: m, checked });
      const radio = el('input', { type: 'radio', class: 'model-default', name: `default-${s.id}`, value: m,
        'data-conn': String(conn.id), 'aria-label': tr("По умолчанию: {0}", label(m)), disabled: !checked || (inherited && conn.dropped),
        checked: !!s.default && s.default.connection_id === conn.id && s.default.model === m });
      check.addEventListener('change', () => saveModels(s, conn, names, box));
      radio.addEventListener('change', () => saveDefault(s, conn, m));
      // Cleaner отправляет пробу через предпросмотр чата; srvllm занял бы карту.
      const tryable = direct && !inherited && checked && s.id === 'chat' && conn.kind !== 'srvllm' && !conn.cleaner;
      box.append(el('li', { class: 'model', 'data-model': m },
        inherited ? el('span', { class: 'model-name' }, label(m)) : el('label', { class: 'check model-name' }, check, label(m)),
        known && checked && !known.includes(m) ? el('span', { class: 'tag model-missing' }, tr("не найдена")) : null,
        tryable ? button(tr("Пробный ответ"), { class: 'btn btn-sm model-probe' }, () => tryModel(s, conn, m)) : null,
        shared ? null : el('label', { class: 'model-default-label', title: tr("По умолчанию") }, radio,
          el('span', { class: 'small muted' }, tr("по умолчанию")))));
    }
    let search = null;
    if (names.length > SEARCH_FROM) {
      search = el('input', { class: 'input model-search', type: 'search', placeholder: tr("Поиск модели"), 'aria-label': tr("Поиск модели") });
      search.addEventListener('input', () => {
        const q = search.value.trim().toLowerCase();
        for (const li of box.children) li.hidden = !!q && !`${li.dataset.model} ${label(li.dataset.model)}`.toLowerCase().includes(q);
      });
    }
    const actions = el('div', { class: 'link-actions', hidden: true },
      button(tr("Изменить"), { class: 'btn btn-sm link-edit' }, () => editConnection(host, connBase, conn, changed)),
      !conn.cleaner && !conn.routed ? button(tr("Настройки модели"), { class: 'btn btn-sm link-model-options' },
        () => editModelOptions(host, `${base}/${s.id}/links/${conn.id}/model-options`, s.id, link, names, changed)) : null,
      // профиль (profiles.py) — для хода чата: системный текст, параметры, подсказки; у Cleaner его нет
      profiles && s.id === 'chat' && !conn.cleaner ? button(tr("Профиль"), { class: 'btn btn-sm link-profile' },
        () => profileDialog(host, `${connBase}/${conn.id}/profile`, conn, { shared, onSaved: changed })) : null,
      button(tr("Убрать из раздела"), { class: 'btn btn-sm link-remove' }, async () => {
        try {
          await api('DELETE', `${base}/${s.id}/links/${conn.id}`);
          say(note, '');
        } catch (err) {
          say(note, words(err), 'error');
        }
        await changed();
      }),
      button(tr("Удалить подключение"), { class: 'btn btn-sm btn-danger link-delete' }, () => remove(conn)),
      inherited ? null : cleanerSwitch(conn));
    const menu = button(icon('more'), { class: 'btn btn-sm link-menu', 'aria-label': tr("Ещё"), title: tr("Ещё"),
      'aria-expanded': 'false' }, () => {
      actions.hidden = !actions.hidden;
      menu.setAttribute('aria-expanded', String(!actions.hidden));
    });
    const key = `${s.id}:${conn.id}`;
    const busy = checking.has(conn.id);
    const passport = direct && (conn.passport || busy || checkErrors.has(conn.id))
      ? passportBlock({ conn, section: s.id, models: link.catalog || link.models, label: modelLabel,
        error: checkErrors.get(conn.id), busy, open: opened.has(key),
        onToggle: (open) => (open ? opened.add(key) : opened.delete(key)) }) : null;
    const checkButton = direct && !inherited ? button(tr("Проверить"), { class: 'btn btn-sm link-check', disabled: busy },
      () => runCheck(s, conn)) : null;
    const refreshButton = button(tr("Модели"), { class: 'btn btn-sm link-refresh',
      title: tr("Загрузить список моделей") }, () => refresh(s, conn));
    let manual = null;
    if (!inherited && !conn.cleaner && !conn.routed) {
      const model = el('input', { class: 'input', name: 'model', maxlength: '200', autocomplete: 'off', required: true,
        placeholder: tr("ID модели"), 'aria-label': tr("ID модели") });
      manual = el('form', { class: 'row link-manual' }, model,
        button(tr("Добавить модель"), { class: 'btn btn-sm', type: 'submit' }));
      manual.addEventListener('submit', async event => {
        event.preventDefault();
        const id = model.value.trim();
        if (!id || link.models.includes(id)) return;
        const submit = manual.querySelector('button');
        submit.disabled = true;
        try { await putModels(s, conn, [...link.models, id]); }
        finally { submit.disabled = false; }
      });
    }
    const summary = shared ? el('p', { class: 'link-model-summary muted small' },
      known ? tr("Выбрано: {0} · API вернуло: {1}", link.models.length, known.length)
        : tr("Выбрано: {0} · загрузите список из API", link.models.length)) : null;
    return el('li', { class: 'link', 'data-conn': String(conn.id) },
      el('div', { class: 'link-head' },
        el('div', { class: 'link-main' },
          el('b', { class: 'link-name' }, conn.name),
          inherited ? null : el('span', { class: 'link-url' }, conn.base_url),
          el('span', { class: 'link-hint' },
            conn.cleaner ? el('span', { class: 'tag' }, tr("Cleaner (своя учётка Cleaner)")) : null,
            inherited ? el('span', { class: 'tag server' }, tr("Общее подключение")) : null,
            shared ? el('span', { class: 'tag server link-source' }, tr("Список из API")) : null,
            conn.routed ? el('span', { class: 'tag server link-routed' }, tr("через Cleaner"))
              : inherited || shared ? null : el('span', { class: `tag${conn.proxied ? ' server' : ''}` },
                conn.proxied ? tr("через сервер") : tr("из браузера")),
            conn.profile_set && s.id === 'chat' ? el('span', { class: 'tag link-profile-set' }, tr("профиль")) : null,
            inherited ? null : el('span', {}, tr(" ключ {0}", message(conn.token_hint))))),
        inherited ? null : el('div', { class: 'link-buttons' }, checkButton, refreshButton,
          // общее подключение в панели администратора: кому из учёток оно доступно (группы, access.py)
          shared && access ? button(tr("Доступ"), { class: 'btn btn-sm link-access' }, () => access(conn)) : null, menu)),
      passport, inherited ? null : actions,
      inherited && conn.cleaner_locked ? el('p', { class: 'muted small link-cleaner-note' }, cleanerLocked()) : null, summary, search,
      names.length ? box : shared ? null : el('p', { class: 'muted small' }, inherited ? tr("Нет доступных моделей")
        : tr("Нажмите «Модели» и отметьте нужные")), manual);
  }

  async function addLink(s, cleaner = false) {
    let conns = [];
    let first = false;                     // у учётки ещё нет подключений — «во все разделы» отмечена
    try {
      const items = (await api('GET', connBase)).items;
      first = !items.length;
      // accepts — разделы, которые подключение примет по виду (sections.accepts): s06 в «Фото», OpenAI-совместимое
      // в «Видео» и Cleaner вне чата и перевода в выборе не предлагаются
      conns = items.filter((c) => (!c.shared || shared) && !c.sections.includes(s.id) && (!cleaner || c.cleaner) && c.accepts.includes(s.id));
    } catch (err) {
      say(note, words(err), 'error');
      return;
    }
    const select = el('select', { class: 'input', name: 'existing' },
      ...conns.map((c) => el('option', { value: String(c.id) }, `${c.name} — ${c.base_url}`)),
      el('option', { value: 'new' }, tr("Новый адрес…")));
    select.value = conns.length ? String(conns[0].id) : 'new';
    const form = connectionForm(null, { cleaner, offerCleaner: !cleaner && data.cleaner_sections?.includes(s.id),
      everywhere: cleaner ? null : first, shared });
    form.el.hidden = select.value !== 'new';
    select.addEventListener('change', () => { form.el.hidden = select.value !== 'new'; });
    const box = el('div', {}, field(tr("Подключение"), select, 'existing'), form.el);
    const save = button(tr("Добавить"), { class: 'btn btn-accent', id: 'link-save' });
    const dialog = openDialog(host, { id: 'link-dialog', title: tr("Адрес для раздела «{0}»", names[s.id]), body: [box], actions: [save] });
    save.addEventListener('click', async () => {
      if (save.disabled) return;
      save.disabled = true;
      try {
        if (select.value === 'new') {
          await api('POST', connBase, { ...form.value(), sections: [...new Set([s.id, ...form.sections()])] });
        }
        else await api('POST', `${base}/${s.id}/links`, { connection_id: Number(select.value) });
        dialog.close();
        await changed();
      } catch (err) {
        if (select.value === 'new') form.showError(err);
        else showError(box, err, {}, 'existing');
      } finally {
        save.disabled = false;
      }
    });
  }

  function sectionBlock(s, cleaner = false) {
    if (cleaner) s = { ...s, links: s.links.filter((l) => l.connection.cleaner) };
    const reorder = other && !cleaner && s.id === 'chat';
    const groups = s.links.map(link => ({ ...sourceGroup('API', link.connection), link }));
    const cards = (reorder ? orderSourceGroups(groups) : groups).map(group => ({ ...group, node: linkCard(s, group.link) }));
    const list = el('ul', { class: 'links' }, ...(cards.length ? cards.map(({ node }) => node)
      : [el('li', { class: 'muted' }, tr("В разделе пока нет подключений"))]));
    if (reorder) reorderConnections(list, cards, note);
    const add = button(cleaner ? tr("+ Подключить Cleaner") : tr("+ Адрес для раздела"),
      { class: 'btn', id: cleaner ? `cleaner-add-${s.id}` : 'link-add' }, () => addLink(s, cleaner));
    const title = el('h2', {}, names[s.id]);
    return el('section', { class: 'block section-panel', 'data-section': s.id },
      ...(shared ? [el('div', { class: 'block-head' }, title, add), note, list]
        : [title, list, el('div', { class: 'row' }, add),
          cleaner ? el('a', { class: 'small', href: `#/settings/${s.id}` }, tr("Все модели раздела")) : note]));
  }

  function renderDictation() {
    const s = sectionOf('dictation');
    dictationHost.replaceChildren(s ? sectionBlock(s) : note);
  }

  function render() {
    const shown = current || ids[0];
    tabs.setActive(shown);
    root.dataset.view = current ? 'panel' : 'nav';
    if (download) {
      download.hidden = !!current;
      if (!current && !download.querySelector('#agent-download-android')) {
        releaseRequest ||= api('GET', '/api/agent/android-release', undefined, { unlock: false })
          .then(({ android_release }) => {
            if (android_release) download.querySelector('#agent-install-linux-command').before(androidInstaller());
          }).catch(() => null).finally(() => { releaseRequest = null; });
      }
    }
    for (const a of nav.children) {
      if (a.dataset.section === navigationId(shown)) a.setAttribute('aria-current', 'page');
      else a.removeAttribute('aria-current');
    }
    if (shown === 'input' && dictationHost) {
      renderDictation();
      return;
    }
    dictationHost = null;
    const group = (id, ...blocks) => panel.replaceChildren(el('div', { class: 'section-panel', 'data-section': id }, ...blocks));
    if (shown === 'cleaner') {
      panel.replaceChildren(el('div', { class: 'section-panel', 'data-section': 'cleaner' },
        cleanerAccessBlock(),
        el('section', { class: 'block' }, el('h2', {}, tr("Очистка данных · Cleaner")),
          el('p', {}, tr("Личные подключения и модели по умолчанию для чата и перевода.")),
          el('details', { class: 'small' }, el('summary', {}, tr("Как подключить и использовать")),
          el('p', { class: 'muted' }, tr("В Cleaner откройте «Ключи» и создайте ключ с доступом к облачному подключению и его моделям. У каждого пользователя должна быть своя учётная запись Cleaner. Адрес сервиса разрешает администратор Studio.")),
          el('p', { class: 'muted' }, tr("«Проверить» проверяет связь и доступ к моделям. Перед отправкой из чата вы увидите очищенный текст; в переводе очистка выполняется автоматически. Настройки по умолчанию действуют для новых диалогов и переводов. Адрес и ключ можно изменить через меню «⋯» подключения.")))),
        ...['chat', 'translate'].map((id) => sectionOf(id)).filter(Boolean).map((s) => sectionBlock(s, true)), note));
      return;
    }
    if (shown === 'code') {
      let pendingAgents = null;
      const agents = () => pendingAgents ||= api('GET', '/api/agents').finally(() => { pendingAgents = null; });
      panel.replaceChildren(el('div', { class: 'section-panel', 'data-section': 'code' },
        codeDefaultsBlock(agents), agentMcpBlock(agents), computerPinBlock(), agentsBlock(host, agents),
        mirrorsBlock(host)));
      return;
    }
    if (shown === 'smtp' && other && me?.is_admin) {
      group('smtp', smtpSettings());
      return;
    }
    if (shown === 'https' && other && me?.managed_https) {
      group('https', httpsSettings());
      return;
    }
    if (shown === 'input') {
      dictationHost = el('div', { class: 'dictation-settings' });
      renderDictation();
      group('input', dictationHost, dictationLanguageBlock(), ...(other ? [exaBlock()] : []));
      return;
    }
    if (shown === 'appearance') {
      group('appearance', accountLookBlock(), deviceLookBlock(), mobileNavBlock(), timezoneBlock(() => {}));
      return;
    }
    if (shown === 'skills') {
      group('skills', skillsBlock({ changed: () => loadMe().catch(() => null) }));
      return;
    }
    if (shown === 'security') {
      group('security', accountNameBlock(), emailBlock(), totpBlock(host), passwordBlock(), lockBlock(), sessionsBlock(host), accessBlock(host), emergencyBlock(host),
        securityEventsBlock());
      return;
    }
    if (shown === 'notifications') {
      group('notifications', notifyBlock(), soundBlock(), notifyPrefsBlock(), ntfyBlock());
      return;
    }
    if (shown === 'data') {
      const storage = storageBlock(host);
      group('data', ...(me?.yandex_disk ? [diskSettingsBlock()] : []), storage.el, wipeBlock(host, storage.reload), deleteAccountBlock(host));
      return;
    }
    const s = sectionOf(shown);
    if (!s) {
      panel.replaceChildren(note);
      return;
    }
    panel.replaceChildren(sectionBlock(s), ...(other && s.id === 'chat' ? [rolesBlock(), chatMcpBlock(),
      memoryBlock(host), statsBlock(host), knowledgeBlock()] : []),
      ...(voices && s.id === 'speech' ? [voicesBlock(host)] : []), ...(other && s.id === 'translate' ? [glossaryBlock()] : []));
  }

  function show(id) {
    id = moved(id);
    const next = ids.includes(id) ? id : null;
    if (next !== current) say(note, '');
    current = next;
    render();
    if (searchFocus?.id === next) {
      const { control } = searchFocus;
      searchFocus = null;
      requestAnimationFrame(() => {
        if (root.isConnected && current === next) (panel.querySelector(control) || back).focus();
      });
    }
  }

  async function reload() {
    try {
      data = await api('GET', base);
    } catch (err) {
      say(note, words(err), 'error');
    }
    // Ответ разделов обновляет только голосовой ввод: личные блоки и «Агенты» сохраняют поля и свои ответы.
    if (dictationHost) renderDictation();
    else if (!PERSONAL.has(current || ids[0])) render();
  }

  render();
  return { el: root, show, reload };
}

/* ---- маршрут ---------------------------------------------------------------------- */

let screen = null;

export function mount(view, ctx) {
  screen = settingsView(view, { sections: '/api/sections', connections: '/api/connections', section: ctx.id,
    hash: true, other: true, direct: true, voices: true, profiles: true, onChange: () => loadMe().catch(() => null) });
  view.append(el('header', { class: 'head' }, el('h1', {}, tr("Настройки"))), el('div', { class: 'page wide' }, screen.el));
  screen.reload();
}

export function update(ctx) {
  if (screen) screen.show(ctx.id);
}

/** Роутер перед сменой адреса: открытый редактор голоса с несохранённым возвращает адрес и спрашивает (жест «назад»
 * iOS Safari иначе размонтировал бы настройки без вопроса). true — переход задержан. */
export function hold() {
  return holdVoiceEditor();
}

export function unmount() {
  screen = null;
}
