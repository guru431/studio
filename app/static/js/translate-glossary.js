import { tr } from './i18n.js';
/* «Настройки → Перевод», блок `#translate-glossary`: тон перевода и глоссарий учётки (translate.py
 * `GET/PUT /api/translate/glossary`). Глоссарий — поле строками «термин = перевод» (разделитель — первый «=», «→» или
 * табуляция); сервер хранит пары по порядку и отдаёт их обратно, в указание модели идут только встретившиеся в куске. */
import { api } from './api.js';
import { button, el, field, words } from './ui.js';

const SPLIT = /\s*(?:=|→|\t)\s*/;

function parse(text) {
  const pairs = [];
  const lines = text.split('\n');
  for (let i = 0; i < lines.length; i += 1) {
    const line = lines[i].trim();
    if (!line) continue;
    const m = SPLIT.exec(line);
    const term = m && line.slice(0, m.index).trim();
    const translation = m && line.slice(m.index + m[0].length).trim();
    if (!term || !translation) {
      throw new Error(tr("Строка {0}: нужно «термин = перевод»", i + 1));
    }
    pairs.push({ term, translation });
  }
  return pairs;
}

export function glossaryBlock() {
  const tone = el('select', { class: 'input', id: 'translate-tone' },
    el('option', { value: '' }, tr("Как в исходнике")), el('option', { value: 'formal' }, tr("Официально")),
    el('option', { value: 'plain' }, tr("Просто")));
  const terms = el('textarea', { class: 'input', id: 'translate-glossary-terms', rows: '6', spellcheck: 'false',
    placeholder: tr("Acme Corp = АО «Акме»") });
  const note = el('p', { class: 'status', id: 'translate-glossary-status', 'aria-live': 'polite' });
  const save = button(tr("Сохранить"), { class: 'btn', id: 'translate-glossary-save' });
  const say = (text, kind) => {
    note.textContent = text;
    note.classList.toggle('error', kind === 'error');
    note.classList.toggle('ok', kind === 'ok');
  };
  const changes = new Map([[tone, 0], [terms, 0]]);
  const dirty = () => say(tr("Остались несохранённые изменения"));
  for (const field of changes.keys()) field.addEventListener('input', () => {
    changes.set(field, changes.get(field) + 1);
    dirty();
  });
  const show = (data, original) => {
    if (changes.get(tone) === original.get(tone)) tone.value = data.tone;
    if (changes.get(terms) === original.get(terms)) {
      terms.value = data.glossary.map(p => p.term + ' = ' + p.translation).join('\n');
    }
    return [...changes].every(([field, version]) => original.get(field) === version);
  };
  const initial = new Map(changes);
  const load = () => api('GET', '/api/translate/glossary').then(data => show(data, initial));
  // Не отправляем пустое соседнее поле, пока не получили сохранённые значения.
  let ready = load().catch(err => {
    ready = null;
    say(words(err), 'error');
  });
  save.addEventListener('click', async () => {
    save.disabled = true;
    try {
      await ready;
      if (!ready) {
        await load();
        ready = Promise.resolve();
      }
      const original = new Map(changes);
      const body = { tone: tone.value, glossary: parse(terms.value) };
      if (show(await api('PUT', '/api/translate/glossary', body), original)) say(tr("Сохранено"), 'ok');
      else dirty();
    } catch (err) {
      say(words(err), 'error');
    } finally {
      save.disabled = false;
    }
  });
  return el('section', { class: 'block', id: 'translate-glossary' }, el('h2', {}, tr("Глоссарий и тон")),
    field(tr("Тон перевода"), tone, 'tone'), field(tr("Термины — по одному на строке: «термин = перевод»"), terms, 'glossary'),
    el('p', { class: 'muted small' }, tr("Термины и имена переводятся одинаково во всех кусках документа. Модель получает только пары, которые встретились в переводимом куске, — через Cleaner вместе с текстом и его очисткой.")),
    el('div', { class: 'row' }, save, note));
}
