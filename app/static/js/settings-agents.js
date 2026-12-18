/* Помощники, компьютеры и история подключений. */
import { tr } from './i18n.js';
import { api, loadMe, me } from './api.js';
import { ENGINE_NAMES, STUDIO_DEFAULTS, accessChoices, accessLabel, fillEfforts, engineOrder } from './code-options.js';
import { button, el, field, openDialog, words } from './ui.js';
import { momentText, say, status } from './settings-fields.js';

function enginePriorityBlock(defaults) {
  const order = engineOrder(defaults);
  const rows = el('ol', { id: 'code-engine-order', class: 'code-engine-order' });
  const note = status('code-engine-order-status');
  function paint() {
    rows.replaceChildren(...order.map((engine, index) => {
      const move = (step) => {
        [order[index], order[index + step]] = [order[index + step], order[index]];
        note.textContent = '';
        paint();
        const controls = rows.children[index + step].querySelectorAll('button');
        const target = controls[step < 0 ? 0 : 1];
        (target.disabled ? controls[step < 0 ? 1 : 0] : target).focus();
      };
      const up = button('↑', { class: 'btn btn-sm code-engine-up', disabled: index === 0,
        'aria-label': tr("Поднять {0}", ENGINE_NAMES[engine]) }, () => move(-1));
      const down = button('↓', { class: 'btn btn-sm code-engine-down', disabled: index === order.length - 1,
        'aria-label': tr("Опустить {0}", ENGINE_NAMES[engine]) }, () => move(1));
      return el('li', { 'data-engine': engine }, el('span', { class: 'code-engine-name' }, `${index + 1}. ${ENGINE_NAMES[engine]}`),
        el('div', { class: 'code-engine-order-controls' }, up, down));
    }));
  }
  const save = button(tr("Сохранить приоритет"), { id: 'code-engine-order-save', class: 'btn' }, async () => {
    save.disabled = true;
    for (const control of rows.querySelectorAll('button')) control.disabled = true;
    try {
      const code_defaults = Object.fromEntries(order.map((engine, index) => [engine, { priority: index + 1 }]));
      const answer = await api('PATCH', '/api/me', { code_defaults });
      me.code_defaults = answer.code_defaults;
      say(note, tr("Приоритет агентов сохранён"), 'ok');
    } catch (err) {
      say(note, words(err), 'error');
    } finally {
      save.disabled = false;
      paint();
    }
  });
  paint();
  return el('section', { class: 'block code-engine-priority' }, el('h3', {}, tr("Приоритет агентов")),
    el('p', { class: 'muted small' }, tr("Порядок доступных агентов действует во всех списках выбора и при автоматическом создании чата на ваших устройствах.")), rows, save, note);
}

export function codeDefaultsBlock(agents = () => api('GET', '/api/agents')) {
  const note = status('code-defaults-status');
  const rows = el('div', { id: 'code-defaults-rows' });
  const block = el('section', { class: 'block code-defaults-block' }, el('h2', {}, tr("Помощники")),
    el('p', { class: 'muted small' }, tr("Модель, усилие и права для новых чатов на всех ваших устройствах. Начатые чаты сохраняют свой выбор. Показаны текущие настройки подключённого компьютера; в проекте они уточняются при открытии чата.")),
    rows, note);

  async function load() {
    try {
      const [{ items, studio }, profile] = await Promise.all([agents(), loadMe()]);
      const forms = [...(studio ? ['studio'] : []), 'codex', 'claude', 'opencode', 'deepseek', 'antigravity', 'pi'].map((engine) => {
        const fixedModel = engine === 'studio';
        const catalogs = fixedModel ? [studio]
          : items.filter((a) => a.online).map((a) => engine === 'claude' ? a : a[engine]).filter(Boolean);
        const models = new Map();
        const native = fixedModel ? { ...studio.defaults, ...STUDIO_DEFAULTS } : catalogs.find((c) => c.defaults)?.defaults || {};
        for (const catalog of catalogs) {
          for (const model of catalog.models || []) models.set(model.id, model.label || model.id);
        }
        const saved = profile.code_defaults?.[engine] || {};
        if (saved.model && !models.has(saved.model)) models.set(saved.model, tr("{0} (сейчас недоступна)", saved.model));
        const prefix = `code-defaults-${engine}`;
        const model = el('select', { class: 'input', id: `${prefix}-model`, disabled: fixedModel },
          el('option', { value: '' }, (engine === 'deepseek' && models.get(native.model)) || native.model || (catalogs.length ? tr("Не получено") : tr("Компьютер не на связи"))),
          ...[...models].map(([id, label]) => el('option', { value: id }, label)));
        const effort = el('select', { class: 'input', id: `${prefix}-effort` });
        model.value = saved.model || '';
        fillEfforts(effort, catalogs, model.value, native.effort, { value: saved.effort, keepSaved: true });
        model.addEventListener('change', () => fillEfforts(effort, catalogs, model.value, native.effort));
        const access = el('select', { class: 'input', id: `${prefix}-access` },
          el('option', { value: '' }, accessLabel(engine, native.access)),
          ...accessChoices(engine, catalogs.some(c => c.features?.includes('rights')) || !!saved.access)
            .map(([value, label]) => el('option', { value }, label)));
        access.value = saved.access || '';
        return { engine, model, effort, access, node: el('div', { class: 'block' },
          el('h3', {}, ENGINE_NAMES[engine]), el('div', { class: 'grid3' },
            field(tr("Модель"), model, `${prefix}-model`), field(tr("Усилие"), effort, `${prefix}-effort`),
            field(tr("Права доступа"), access, `${prefix}-access`))) };
      });
      const save = button(tr("Сохранить"), { class: 'btn', id: 'code-defaults-save' }, async () => {
        save.disabled = true;
        try {
          const code_defaults = Object.fromEntries(forms.map(({ engine, model, effort, access }) => [engine,
            { model: model.value || null, effort: effort.value || null, access: access.value || null }]));
          const answer = await api('PATCH', '/api/me', { code_defaults });
          me.code_defaults = answer.code_defaults;
          say(note, tr("Умолчания сохранены — применятся к новым чатам"), 'ok');
        } catch (err) {
          say(note, words(err), 'error');
        } finally {
          save.disabled = false;
        }
      });
      rows.replaceChildren(enginePriorityBlock(profile.code_defaults), ...forms.map((f) => f.node),
        ...(!items.some((a) => a.online) ? [el('p', { class: 'muted small' }, tr("Подключите компьютер, чтобы выбрать его модели и усилия."))] : []),
        el('div', { class: 'row' }, save));
    } catch (err) {
      say(note, words(err), 'error');
    }
  }
  load();
  return block;
}

/* «Компьютеры (Claude Code)»: установщик находится наверху корня настроек (ui.js agentDownload).
 * Мосты учётки (GET /api/agents) — имя, «на связи», значок «PIN»; «Отозвать» — окно и
 * DELETE /api/agents/<id> (мост на связи отключается); «Заменить» (есть другой свой компьютер) — окно с паролем. Чужой компьютер участника (`shared`) — метка «Совместные»
 * и «Покинуть»: DELETE /api/me/access/shared/<id> снимает его выдачи. История подключений (GET /api/agents/events) — только
 * чтение, новые сверху страницами сервера, «Показать ещё» — по `next`. «Важное» (по умолчанию) — фильтр `kinds` сервера:
 * все известные виды, кроме `online`/`offline`; «Всё» — подряд идущие `online`/`offline` одного компьютера — одной строкой
 * «обрывов связи: N» (`eventRows`, и через границу страниц). */
const AGENT_EVENTS = { enroll: tr("привязан"), revoke: tr("отозван"), online: tr("на связи"), offline: tr("связь потеряна"),
  open: tr("открыт"), pin_ok: tr("открыт PIN"), pin_fail: tr("неверный PIN"), session_start: tr("новый чат"),
  member_add: tr("доступ к проекту выдан"), member_remove: tr("доступ к проекту отозван") };

/** Устройство строки (`agent_events.device`) сервер хранит по-русски: `bridge.device` — «браузер|телефон <признак>»,
 * «мост», «аварийный выход», `claude_code.MEMBER` — «участник». Известное — словами интерфейса, прочее — как есть. */
const AGENT_DEVICES = { 'мост': tr("мост"), 'аварийный выход': tr("аварийный выход"), 'участник': tr("участник") };

function agentDevice(device) {
  const tagged = /^(браузер|телефон) ([0-9a-f]{6})$/.exec(device || '');
  if (tagged) return tagged[1] === 'браузер' ? tr("браузер {0}", tagged[2]) : tr("телефон {0}", tagged[2]);
  return Object.hasOwn(AGENT_DEVICES, device) ? AGENT_DEVICES[device] : device;
}

/** Строки истории: серия подряд идущих `online`/`offline` одного компьютера (больше одного события) — одна строка
 * со временем последнего события и числом обрывов; одиночные события — как есть. */
const LINK_KINDS = new Set(['online', 'offline']);

function eventRows(items) {
  const rows = [];
  for (const e of items) {
    const last = rows.at(-1);
    if (LINK_KINDS.has(e.kind) && last?.run && last.agent_id === e.agent_id) last.run.push(e);
    else rows.push(LINK_KINDS.has(e.kind) ? { agent_id: e.agent_id, run: [e] } : { event: e });
  }
  return rows.map(({ event, run }) => {
    if (run?.length === 1) [event] = run;
    if (event) return el('li', {}, [momentText(event.created), event.agent_name, AGENT_EVENTS[event.kind] || event.kind,
      agentDevice(event.device), event.ip].filter(Boolean).join(' · '));
    const lost = run.filter((e) => e.kind === 'offline').length;
    return el('li', { class: 'agent-events-run' }, [momentText(run[0].created), run[0].agent_name,
      lost ? tr("обрывов связи: {0}", lost) : AGENT_EVENTS.online].join(' · '));
  });
}

export function agentsBlock(host, agents = () => api('GET', '/api/agents')) {
  const list = el('ul', { class: 'agents', id: 'agents' });
  const events = el('ul', { class: 'agent-events', id: 'agent-events' });
  const note = status('agents-status');
  let next = null;
  let loaded = [];
  let all = false;
  let asked = 0;   // ответ прежнего фильтра, пришедший после переключения, не рисуется
  const important = Object.keys(AGENT_EVENTS).filter((k) => !LINK_KINDS.has(k)).join(',');
  const filter = el('fieldset', { class: 'segment', id: 'agent-events-filter' },
    el('legend', { class: 'sr' }, tr("Какие события показать")));
  for (const [id, text] of [['important', tr("Важное")], ['all', tr("Всё")]]) {
    const input = el('input', { type: 'radio', class: 'sr', name: 'agent-events-filter', value: id,
      id: `agent-events-${id}`, checked: id === 'important' });
    input.addEventListener('change', () => {
      if (!input.checked) return;
      all = id === 'all';
      loadEvents(null);
    });
    filter.append(el('label', { class: 'segment-option' }, input, el('span', {}, text)));
  }
  const more = button(tr("Показать ещё"), { class: 'btn btn-sm', id: 'agent-events-more', hidden: true },
    () => loadEvents(next));

  function revoke(agent) {
    const yes = button(tr("Отозвать"), { class: 'btn btn-danger', id: 'agent-revoke-confirm' });
    const fail = el('p', { class: 'error' });
    const dialog = openDialog(host, { id: 'agent-revoke-dialog', title: tr("Отозвать компьютер?"), actions: [yes], body: [
      el('p', {}, tr("Мост на нём отключится и не войдёт снова без нового входа. История подключений останется.")),
      el('p', { class: 'muted' }, `«${agent.name}»`), fail] });
    yes.addEventListener('click', async () => {
      yes.disabled = true;
      try {
        await api('DELETE', `/api/agents/${agent.id}`);
        dialog.close();
        reload();
      } catch (err) {
        fail.textContent = words(err);
        yes.disabled = false;
      }
    });
  }

  /** «Заменить компьютер»: прежний `agent` получает ключ выбранного нового — id, имя, доступы участников, зеркала и
   * вкладки остаются у прежнего, его мост отключается, строка нового уходит (POST /api/agents/<id>/replace). Что
   * уйдёт с новым — числами сервера для выбранного (GET /api/agents/<id>/replace?new_id=); ответ прежнего выбора
   * после смены не рисуется. */
  function replace(agent, others) {
    const pick = el('select', { class: 'input', id: 'agent-replace-new' },
      ...others.map((a) => el('option', { value: String(a.id) }, a.name)));
    const password = el('input', { class: 'input', id: 'agent-replace-password', type: 'password',
      autocomplete: 'current-password', maxlength: '1024' });
    const yes = button(tr("Заменить"), { class: 'btn btn-danger', id: 'agent-replace-confirm' });
    const fail = el('p', { class: 'error', role: 'status' });
    const losses = el('p', { id: 'agent-replace-losses', hidden: true });
    const dialog = openDialog(host, { id: 'agent-replace-dialog', title: tr("Заменить компьютер?"), actions: [yes], body: [
      el('p', {}, tr("«{0}» получит ключ выбранного компьютера: id, имя, доступы участников, зеркала и вкладки останутся, а мост на прежнем компьютере отключится.", agent.name)),
      el('p', { class: 'muted' }, tr("Строка нового компьютера уйдёт без возврата вместе с его вкладками, отметками чатов, выданными на нём доступами участников, его копиями зеркал и ссылками «Поделиться» на его чаты. У зеркал прежнего компьютера выключится отправка после хода, а первая сверка покажет различия как локальные изменения. Соответствия чатов перенесите командами моста export-chats и import-chats.")),
      field(tr("Новый компьютер"), pick, pick.id), losses, field(tr("Пароль учётки"), password, password.id), fail] });
    let asked = 0;
    async function count() {
      const mine = ++asked;
      yes.disabled = true;
      fail.replaceChildren();
      losses.hidden = true;
      try {
        const n = await api('GET', `/api/agents/${agent.id}/replace?new_id=${Number(pick.value)}`);
        if (mine !== asked) return;
        yes.disabled = false;
        losses.textContent = tr("С выбранным компьютером пропадут: доступов участникам — {0}, копий зеркал — {1}, ссылок «Поделиться» — {2}.",
          n.members, n.mirrors, n.shares) + ' ' + tr("Вкладок {0}, отметок {1}", n.tabs, n.marks);
        losses.hidden = false;
      } catch (err) {
        if (mine === asked) fail.replaceChildren(words(err), button(tr("Повторить"), { class: 'btn' }, count));
      }
    }
    pick.addEventListener('change', count);
    count();
    yes.addEventListener('click', async () => {
      yes.disabled = pick.disabled = true;
      try {
        await api('POST', `/api/agents/${agent.id}/replace`, { new_id: Number(pick.value), password: password.value });
        dialog.close();
        reload();
      } catch (err) {
        fail.textContent = words(err);
        yes.disabled = pick.disabled = false;
      }
    });
  }

  /** Чужой компьютер участника: отозвать его нельзя, можно покинуть выданные проекты (сервер снимает выдачи). */
  function leave(agent) {
    const yes = button(tr("Покинуть"), { class: 'btn btn-danger', id: 'agent-leave-confirm' });
    const fail = el('p', { class: 'error' });
    const dialog = openDialog(host, { id: 'agent-leave-dialog', title: tr("Покинуть совместные проекты?"), actions: [yes], body: [
      el('p', {}, tr("Проекты этого компьютера пропадут из «Агентов», ваши вкладки в них закроются. Вернуть доступ может только владелец компьютера.")),
      el('p', { class: 'muted' }, `«${agent.name}»`), fail] });
    yes.addEventListener('click', async () => {
      yes.disabled = true;
      try {
        await api('DELETE', `/api/me/access/shared/${agent.id}`);
        dialog.close();
        reload();
      } catch (err) {
        fail.textContent = words(err);
        yes.disabled = false;
      }
    });
  }

  async function loadAgents() {
    try {
      const { items } = await agents();
      const own = items.filter((a) => !a.shared);
      list.replaceChildren(...(items.length ? items.map((a) => el('li', { class: 'agent', 'data-id': String(a.id) },
        el('b', { class: 'agent-name' }, a.name),
        el('span', { class: `tag agent-state${a.online ? ' server' : ''}` }, a.online ? tr("на связи") : tr("не на связи")),
        a.has_pin ? el('span', { class: 'tag agent-pin' }, 'PIN') : null,
        a.shared ? el('span', { class: 'tag agent-shared' }, tr("Совместные")) : null,
        !a.shared && own.length > 1 ? button(tr("Заменить"), { class: 'btn btn-sm agent-replace',
          'aria-label': tr("Заменить компьютер: {0}", a.name) }, () => replace(a, own.filter((b) => b.id !== a.id))) : null,
        a.shared ? button(tr("Покинуть"), { class: 'btn btn-sm btn-danger agent-leave' }, () => leave(a))
          : button(tr("Отозвать"), { class: 'btn btn-sm btn-danger agent-revoke' }, () => revoke(a))))
        : [el('li', { class: 'muted small' }, tr("Компьютеров пока нет."))]));
    } catch (err) {
      say(note, words(err), 'error');
    }
  }

  async function loadEvents(before) {
    more.disabled = true;
    try {
      const query = new URLSearchParams(all ? {} : { kinds: important });
      if (before) query.set('before', before);
      const mine = ++asked;
      const page = await api('GET', `/api/agents/events${String(query) ? `?${query}` : ''}`);
      if (mine !== asked) return;
      loaded = before ? [...loaded, ...page.items] : page.items;
      events.replaceChildren(...eventRows(loaded));
      next = page.next;
      more.hidden = next === null;
    } catch (err) {
      say(note, words(err), 'error');
    } finally {
      more.disabled = false;
    }
  }

  function reload() {
    say(note, '');
    loadAgents();
    loadEvents(null);
  }

  reload();
  return el('section', { class: 'block agents-block' }, el('h2', {}, tr("Компьютеры")),
    list, note,
    el('h3', {}, tr("История подключений")), filter, events, el('div', { class: 'row' }, more));
}
