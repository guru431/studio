import { message, tr } from './i18n.js';
import { el, plural } from './ui.js';
import { partNode } from './chat-parts.js';
import { knowledgeStep } from './chat-knowledge-sources.js';
import { answerSteps } from './chat-status.js';

const THINK_TAIL = 600;          // знаков свёрнутого бегущего рассуждения: в три строки помещается меньше

const WEB_KINDS = ['search', 'page', 'youtube'];

const TOOL_WORDS = { search: tr("Ищу"), page: tr("Читаю"), youtube: tr("Субтитры"), mcp: 'MCP', part: tr("Часть"),
  ask: tr("Вопрос модели"), todo: tr("План работы"), memory: tr("Память"), knowledge: tr("Знания"),
  table: tr("Расчёт по таблице"), document: tr("Документ") };
// встроенные инструменты (chat_tools.KIND_OF): подпись события — имя функции, на плашке — только слово вида
const BUILTIN_KINDS = ['ask', 'todo', 'memory', 'knowledge', 'document', 'table'];

const TOOL_MARKS = { youtube: '▶', mcp: '🧩', part: '📑', ask: '❓', todo: '📋', memory: '🧠', knowledge: '📚', document: '📄', table: '🧮' };

/* плашка скана: сервер шлёт `page` — страниц с итогом, а показываем ту, что распознаётся сейчас */
function scanLine({ page, pages }) {
  return tr("📄 Распознаю скан · стр. {0} из {1}", Math.min(page + 1, pages), pages);
}

/* строка хода инструмента: «Ищу: запрос»; подпись YouTube сервер начинает словом «субтитры» */
function toolLine({ kind, label }) {
  const what = TOOL_WORDS[kind] || tr("Инструмент");
  let text = BUILTIN_KINDS.includes(kind) ? '' : String(label || '');
  if (kind === 'youtube') text = text.replace(/^субтитры\s+/, '');
  return text ? `${what}: ${text}` : `${what}…`;
}


function isWebLink(url) {
  try {
    return ['http:', 'https:'].includes(new URL(url).protocol);
  } catch {
    return false;                                       // не адрес — текстом
  }
}

/* ссылка — только http(s) и в новую вкладку без Referer: сайты не узнают адрес студии */
function sourceLink(url, text) {
  const name = text || url || '';
  return isWebLink(url) ? el('a', { href: url, target: '_blank', rel: 'noopener noreferrer' }, name)
    : el('span', {}, name);
}

/* страница и ролик с ошибкой — адрес, который составила модель (и, может быть, отвергла студия), —
   текстом, не ссылкой */
function stepLink(s) {
  return s.error ? el('span', {}, s.title || s.url || '') : sourceLink(s.url, s.title);
}

/* «Источники (N)» — число ссылок (найденное поиском, страница, ролик), а не шагов */
function linkCount(steps) {
  const urls = steps.flatMap((s) => {
    if (s.kind === 'search') return (Array.isArray(s.results) ? s.results : []).map((x) => x && x.url);
    return s.error ? [] : [s.url];
  });
  return urls.filter(isWebLink).length;
}

function duration(sec) {
  const s = Math.max(0, Math.round(Number(sec) || 0));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const rest = String(s % 60).padStart(2, '0');
  return h ? `${h}:${String(m).padStart(2, '0')}:${rest}` : `${m}:${rest}`;
}

export function stepNode(s, { ended = false, sources = false } = {}) {
  if (s.kind === 'part') return partNode(s, { ended });   // часть ответа (chat-parts.js)
  const li = el('li', { class: `web-step web-${s.kind}` });
  if (s.kind === 'search') {
    li.append(s.query ? tr("Поиск: «{0}»", s.query) : tr("Поиск"));
    const results = Array.isArray(s.results) ? s.results : [];
    if (results.length) {
      li.append(el('ul', {}, ...results.map((x) => el('li', {}, sourceLink(x.url, x.title),
        x.published ? el('span', { class: 'muted' }, ` · ${x.published}`) : null))));
    }
  } else if (s.kind === 'page') li.append(tr("Страница: "), stepLink(s));
  else if (s.kind === 'youtube') {
    const about = [s.channel, s.duration ? duration(s.duration) : '', s.lang].filter(Boolean).join(' · ');
    li.append(tr("Ролик: "), stepLink(s), about ? el('span', { class: 'muted' }, ` · ${about}`) : null);
  } else if (s.kind === 'mcp') li.append(['MCP', s.server, s.tool].filter(Boolean).join(' · '));   // без tool — сервер не ответил
  else if (s.kind === 'ask') li.append(s.question ? tr("Вопрос: «{0}»", s.question) : tr("Вопрос модели"));
  else if (s.kind === 'knowledge') knowledgeStep(li, s, { buttons: sources });   // куски — кнопками под ответом
  else if (s.kind === 'duplicate') li.append(tr("Повтор пропущен: {0}", s.tool));   // chat.DUPLICATE
  else if (s.kind === 'todo') li.append(tr("План работы"));                        // chat_tools.TODO_WRITE
  else if (s.kind === 'document') li.append(tr("Документ"));
  else if (s.kind === 'table') li.append(tr("Расчёт по таблице"));
  else if (s.kind === 'memory') li.append(s.refused || s.error || s.note ? tr("Память")
    : s.action === 'forget' ? tr("Память: запись удалена") : tr("Память: запись добавлена"));
  else li.append(tr("Инструмент"));
  if (s.error) li.append(el('span', { class: 'error' }, ` — ${message(s.error)}`));
  else if (s.note) li.append(el('span', { class: 'muted web-note-step' }, ` — ${message(s.note)}`));   // mcp_client.TRIMMED
  else if (s.refused) li.append(el('span', { class: 'muted' }, ` — ${tr("Вызов отклонён")}`));
  if (s.artifact_store_warning) li.append(el('span', { class: 'muted' }, ` — ${message(s.artifact_store_warning)}`));
  return li;
}

const count = (n, forms) => `${n} ${plural(n, forms)}`;

/* план ответа (`todo_write`, `messages.todo`): «План: N из M» и шаги с отметкой состояния; тот же план не
   перерисовывается (`p.planKey`) — опрос и дельты текста его не пересоздают */
const TODO_STATES = { done: tr("сделано"), in_progress: tr("в работе"), pending: tr("впереди") };

export function paintTodo(p, items) {
  const list = Array.isArray(items) ? items.filter((i) => i && typeof i.text === 'string' && TODO_STATES[i.status]) : [];
  const key = JSON.stringify(list);
  if (key === p.planKey) return;
  p.planKey = key;
  if (!list.length) {
    p.plan.replaceChildren();
    return;
  }
  const done = list.filter((i) => i.status === 'done').length;
  p.plan.replaceChildren(el('div', { class: 'chat-todo', role: 'group', 'aria-label': tr("План работы") },
    el('p', { class: 'chat-todo-head' }, tr("План: {0} из {1}", done, list.length)),
    el('ol', {}, ...list.map((i) => el('li', { class: `todo-${i.status}` },
      el('span', { class: 'sr' }, `${TODO_STATES[i.status]}: `), i.text)))));
}

/* плашка над ответом: «🌐 Интернет (Exa): 2 поиска, 1 страница · ▶ YouTube: 1 ролик — 1 ошибка»; YouTube идёт
   не через Exa — своей частью, вызов несуществующего инструмента — «неверный вызов» */
export function badgeText(steps) {
  const of = (kind) => steps.filter((s) => s.kind === kind).length;
  const searches = [tr("поиск"), tr("поиска"), tr("поисков")];
  const ddgs = steps.filter((s) => s.kind === 'search' && s.provider === 'ddgs').length;
  const exaSearch = of('search') - ddgs;
  const exa = [];
  if (exaSearch) exa.push(count(exaSearch, searches));
  const pages = [tr("страница"), tr("страницы"), tr("страниц")];
  const directPages = steps.filter((s) => s.kind === 'page' && s.provider === 'direct').length;
  if (of('page') > directPages) exa.push(count(of('page') - directPages, pages));
  const parts = [];
  if (ddgs) parts.push(tr("🌐 Интернет (DDGS): {0}", count(ddgs, searches)));
  if (directPages) parts.push(tr("🌐 Страницы: {0}", count(directPages, pages)));
  if (exa.length) parts.push(tr("🌐 Интернет (Exa): {0}", exa.join(', ')));
  if (of('youtube')) parts.push(`▶ YouTube: ${count(of('youtube'), [tr("ролик"), tr("ролика"), tr("роликов")])}`);
  // заметка MCP (`note`: список урезан пределом) — не вызов и не ошибка
  const notes = steps.filter((s) => s.kind === 'mcp' && s.note && !s.error).length;
  if (of('mcp') > notes) parts.push(`MCP: ${of('mcp') - notes}`);
  if (notes) parts.push(count(notes, [tr("заметка MCP"), tr("заметки MCP"), tr("заметок MCP")]));
  if (of('ask')) parts.push(count(of('ask'), [tr("вопрос"), tr("вопроса"), tr("вопросов")]));   // ask_user (chat-pending.js)
  if (of('knowledge')) parts.push(tr("Знания: {0}", count(of('knowledge'), [tr("поиск"), tr("поиска"), tr("поисков")])));
  if (of('document')) parts.push(tr("Документы: {0}", of('document')));
  if (of('table')) parts.push(tr("Расчёт по таблице") + ' · ' + of('table'));
  if (of('duplicate')) parts.push(count(of('duplicate'), [tr("повтор пропущен"), tr("повтора пропущено"), tr("повторов пропущено")]));
  if (of('todo')) parts.push(tr("план"));
  if (of('memory')) parts.push(tr("память: {0}", of('memory')));
  if (of('part')) parts.push(count(of('part'), [tr("часть"), tr("части"), tr("частей")]));   // run_part (chat-parts.js)
  const wrong = steps.filter((s) => !WEB_KINDS.includes(s.kind) && !BUILTIN_KINDS.includes(s.kind)
    && !['mcp', 'duplicate', 'part'].includes(s.kind)).length;
  if (wrong) parts.push(count(wrong, [tr("неверный вызов"), tr("неверных вызова"), tr("неверных вызовов")]));
  const errors = steps.filter((s) => s.error).length;
  return parts.join(' · ') + (errors ? ` — ${count(errors, [tr("ошибка"), tr("ошибки"), tr("ошибок")])}` : '');
}

/* ссылок нет (одни вызовы MCP, ошибки) — заголовок считает вызовы, а не «Источники (0)»; шаг автоматического
   блока «Знаний» (`auto`) — в списке, но не вызов: при одних таких шагах заголовок считает их куски */
export function sourcesNode(steps, ended) {
  const links = linkCount(steps);
  const calls = steps.filter((s) => !s.auto).length;
  const pieces = steps.reduce((n, s) => n + (s.auto && Array.isArray(s.hits) ? s.hits.length : 0), 0);
  return el('details', { class: 'web-steps' },
    el('summary', {}, links ? tr("Источники ({0})", links) : calls ? tr("Вызовы инструментов ({0})", calls)
      : tr("Источники ({0})", pieces)),
    el('ul', { class: 'web-list' }, ...steps.map((s) => stepNode(s, { ended, sources: true }))));
}

export function messageStatus({ unfolded, reading, thinkSec }) {
  /* плашка: идёт инструмент — он с крутилкой; есть шаги с сервера — итог зелёным или красным; вызовы этого хода
     до перечитывания — итог без цвета (ошибок ещё не знаем); нет ничего — плашки нет (ответ по памяти) */
  function paintBadge(p, m, job) {
    const recorded = answerSteps(m);            // только авто-шаг «Знаний» в `tools` — живые `calls` хода
    const tools = recorded.length && recorded === m.tools ? m.tools : null;
    const steps = recorded.filter((step) => !m.pending || !step.waiting);
    // скан: своя вкладка — событие `ocr`, ответ, который читает не она, — `ocr` сообщения с сервера
    const scan = m.status === 'streaming' ? (job ? job.scan : m.ocr) : null;
    const busy = m.status === 'streaming' && job && job.tool;
    p.badge.hidden = !busy && !scan && !steps.length;
    if (p.badge.hidden) return;
    if (busy || scan) {
      p.badge.className = 'web-badge busy';
      p.badge.replaceChildren(el('span', { class: 'spin', 'aria-hidden': 'true' }), busy
        ? `${TOOL_MARKS[job.tool.kind] || '🌐'} ${toolLine(job.tool)}` : scanLine(scan));
    } else {
      p.badge.className = `web-badge${tools ? (tools.some((s) => s.error) ? ' bad' : ' ok') : ''}`;
      p.badge.replaceChildren(badgeText(steps));
    }
    p.badge.disabled = !p.steps;
    p.badge.setAttribute('aria-label', p.steps ? tr("{0} — показать источники", p.badge.textContent) : p.badge.textContent);
  }

  /* строка рассуждения под плашкой: модель думает — «Думает… N с» с крутилкой и бегущим текстом (если он виден),
     свёрнутым до нескольких строк — нажатие (с клавиатуры — Enter или пробел) раскрывает; ответ с рассуждением —
     свёрнутое «💭 Рассуждала N с». Узел строится заново при смене вида (модель думает и после текста) и вместе с
     лентой (конец ответа, опрос), а раскрытое человеком остаётся раскрытым (`unfolded`). Текст — textContent:
     свёрнутому бегущему — хвост THINK_TAIL знаков, раскрытому — дописывается кусками (`p.said` — что уже в узле): не
     раскладывать заново 60 тыс. знаков каждые RENDER_MS */
  function paintThought(p, m, job) {
    const text = m.reasoning || '';
    const busy = m.status === 'streaming' && (job ? !!job.thinking : !m.content && !!text);
    const mode = busy ? 'busy' : text ? 'done' : '';
    const unfold = (on) => (on ? unfolded.add(m.id) : unfolded.delete(m.id));
    if (mode !== p.thought) {
      p.thought = mode;
      p.said = '';
      if (mode === 'busy') {
        const run = el('div', { class: 'think-text', role: 'button', tabindex: '0' });
        const fold = () => {
          const on = unfolded.has(m.id);
          run.classList.toggle('open', on);
          run.setAttribute('aria-expanded', String(on));
          run.title = on ? tr("Свернуть") : tr("Показать целиком");
        };
        const flip = () => {
          unfold(!unfolded.has(m.id));
          p.said = '';
          fold();
          paintThought(p, m, reading(m));
        };
        run.addEventListener('click', flip);
        run.addEventListener('keydown', (e) => {
          if (e.key !== 'Enter' && e.key !== ' ') return;
          e.preventDefault();
          flip();
        });
        fold();
        p.think.replaceChildren(el('div', { class: 'think busy' }, el('p', { class: 'think-line' },
          el('span', { class: 'spin', 'aria-hidden': 'true' }), el('span', { class: 'think-sec' })), run));
      } else if (mode === 'done') {
        const details = el('details', { class: 'think' }, el('summary', {}), el('div', { class: 'think-text' }));
        details.open = unfolded.has(m.id);
        details.addEventListener('toggle', () => unfold(details.open));
        p.think.replaceChildren(details);
      } else p.think.replaceChildren();
    }
    if (!mode) return;
    const box = p.think.querySelector('.think-text');
    const folded = busy && !unfolded.has(m.id);
    const shown = folded ? text.slice(-THINK_TAIL) : text;
    if (p.said !== shown) {
      if (p.said && shown.startsWith(p.said) && box.lastChild) box.lastChild.appendData(shown.slice(p.said.length));
      else box.textContent = shown;
      p.said = shown;
      if (folded) box.scrollTop = box.scrollHeight;     // свёрнутый — виден конец
    }
    if (busy) {
      const sec = job ? thinkSec(job) : m.reasoning_sec;
      p.think.querySelector('.think-sec').textContent = tr("Думает… {0} с", Math.max(0, Math.round(sec || 0)));
    } else p.think.querySelector('summary').textContent = tr("💭 Рассуждала {0} с", Math.max(1, Math.round(m.reasoning_sec || 0)));
  }

  return { paintBadge, paintThought };
}
