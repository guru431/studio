import { api } from './api.js';
import { tr } from './i18n.js';
import { kick } from './jobs.js';
import { readSSE } from './sse.js';
import { duration } from './time.js';
import { button, el, openDialog, words } from './ui.js';

export function compareModels(host, choices, text, project, openChat) {
  const selectors = [0, 1, 2].map((index) => el('select', { class: 'input' },
    index === 2 ? el('option', { value: '' }, tr("Две модели")) : null,
    ...choices.map(({ label }, value) => el('option', { value: String(value) }, label))));
  selectors[1].value = '1';
  selectors[2].value = '';
  const results = el('div', { class: 'chat-model-results', 'aria-live': 'polite' });
  const notice = el('p', { class: 'error', role: 'status' });
  const start = button(tr("Запустить сравнение"), { class: 'btn btn-accent' });
  const dialog = openDialog(host, { id: 'chat-model-comparison', title: tr("Сравнить модели"), actions: [start],
    body: [el('p', {}, tr("Один и тот же текст будет отправлен в отдельный диалог каждой модели.")),
      ...selectors.map((select, i) => el('label', {}, tr("Модель {0}", i + 1), select)), notice, results] });
  const controller = new AbortController();
  const { signal } = controller;
  dialog.addEventListener('close', () => controller.abort(), { once: true });
  const parameters = new Map([
    ['temperature', tr("Температура")], ['top_p', 'top_p'], ['top_k', 'top_k'], ['min_p', 'min_p'],
    ['thinking_token_budget', tr("Бюджет рассуждений")], ['reasoning_effort', tr("Уровень рассуждений")],
  ]);

  async function run({ label, pair }) {
    const answer = el('pre', { class: 'att-text', hidden: true });
    const status = el('p', { class: 'muted small' }, tr("Модель отвечает…"));
    const choose = button(tr("Открыть чат"), { class: 'btn btn-sm', hidden: true });
    const settings = el('div', { class: 'muted small' });
    results.append(el('section', { class: 'msg-compare-item' }, el('h3', { class: 'msg-compare-head' }, label),
      status, settings, answer, choose));
    try {
      const chat = await api('POST', '/api/chats', { ...pair, ...(project ? { project_id: project } : {}) }, { signal });
      if ((!chat.proxied && !chat.mcp_model_sid) || chat.cleaner) {
        await api('DELETE', `/api/chats/${chat.id}`);
        throw new Error(tr("Для сравнения нужно подключение через сервер"));
      }
      choose.hidden = false;
      choose.addEventListener('click', () => { dialog.close(); openChat(chat.id); });
      const reply = await api('POST', `/api/chats/${chat.id}/turns`, { request_id: crypto.randomUUID(), text }, { signal });
      if (reply instanceof Response) {
        kick();
        for await (const { event } of readSSE(reply)) {
          if (event === 'done' || event === 'pending' || signal.aborted) break;
        }
      }
      const history = await api('GET', `/api/chats/${chat.id}`, undefined, { signal });
      const final = history.messages.at(-1);
      if (!final || final.role !== 'assistant') return;
      answer.textContent = final.content;
      answer.hidden = !answer.textContent;
      const measured = [];
      if (Number.isFinite(final.gen_ms)) measured.push(tr("Генерация: {0}", duration(final.gen_ms)));
      if (final.usage) measured.push(tr("Токены ввода / вывода: {0} / {1}", final.usage.in ?? '—', final.usage.out ?? '—'));
      status.textContent = final.error || (final.pending ? tr("Модель ждёт ответа в чате") :
        measured.join(' · ') || (final.status === 'streaming' ? tr("Модель отвечает…") : tr("Готово")));
      status.classList.toggle('error', final.status === 'error');
      if (final.status === 'done') choose.textContent = tr("Продолжить с этим ответом");
      return { settings, route: chat.mcp_model_sid ? 'MCP' : 'API', values: final.applied_parameters || {} };
    } catch (error) {
      if (signal.aborted) return;
      status.textContent = words(error);
      status.classList.add('error');
    }
  }

  start.addEventListener('click', async () => {
    const ids = selectors.map((select) => select.value).filter(Boolean);
    if (ids.length < 2 || new Set(ids).size !== ids.length) {
      notice.textContent = tr("Выберите разные модели или подключения");
      return;
    }
    notice.textContent = '';
    start.disabled = true;
    for (const select of selectors) select.disabled = true;
    const reports = (await Promise.all(ids.map((id) => run(choices[Number(id)])))).filter(Boolean);
    const fields = [...parameters].filter(([key]) => reports.some(report => Object.hasOwn(report.values, key)));
    for (const { settings, route, values } of reports) {
      settings.append(el('p', {}, tr("Маршрут: {0}", route)));
      if (!fields.length) settings.append(el('p', {}, tr("Параметры не сообщены")));
      else settings.append(el('ul', {}, ...fields.map(([key, title]) => {
        const text = `${title} · ${Object.hasOwn(values, key) ? values[key] : tr("Не сообщено")}`;
        return el('li', {}, new Set(reports.map(report => report.values[key])).size > 1 ? el('strong', {}, text) : text);
      })));
    }
  });
}
