import { locale, tr } from './i18n.js';
import { el } from './ui.js';
import { me } from './api.js';

/* Подписи моделей шлюза — единственная таблица страницы: настройки и поля разделов (settings.js `modelLabel`),
 * цепочка и лента фото (chain.js), «Поиск» (search.js). Копия подписей картинок на сервере — `jobs.MODEL_NAMES`
 * (строки «В работе»), её сверяет tests/test_docs.py. Прочие модели (прямые подключения) — своим id. */
export const LABELS = { lustify: 'Lustify', flux: 'FLUX', wan: 'Wan', 'wan-2.2': 'Wan 2.2', whisperx: 'WhisperX', 'qwen3-tts': 'Qwen3-TTS',
  'large-v3': 'Whisper large-v3', 'whisper-small': 'Whisper small', small: 'Whisper small',
  'whisper-large-v3-turbo': 'Whisper large-v3-turbo',
  'f5-tts': 'F5-TTS', 'silero-tts-ru': 'Silero TTS', gigaam: 'GigaAM', snofs: 'SNOFS Krea 2', 'big-love': 'Big Love Eryn1',
  fineview: 'FineView QW21', h3: 'H3 · DR34ML4Y', muse: 'Muse 3.5 Krea 2',
  'jib-moss': 'Jib Mix Moss V2', fineporn: 'FinePorn v5', 'moody-krea': 'Moody Krea v8',
  'hunyuan-ocr': 'HunyuanOCR', 'paddleocr-vl-1.6': 'PaddleOCR-VL 1.6', zimage: 'Z-Image Turbo', chroma: 'Chroma',
  'gemma4-abl': 'Gemma 4' };

const MODEL_ALIASES = new Map([
  ['flux-3-image-klein', 'flux'], ['snofs-krea2-v1.6', 'snofs'],
  ['fineview-qw21', 'fineview'], ['jib-moss-v2', 'jib-moss'], ['wan2.2-remix-i2v-v3', 'wan'],
  ['minimax-h3-dr34ml4y', 'h3'], ['tencent/HunyuanOCR', 'hunyuan-ocr'], ['ocr-ru', 'paddleocr-vl-1.6'],
]);

export function canonicalModel(id) {
  return MODEL_ALIASES.get(id) || id;
}

/** Подпись модели: короткие имена шлюза — словами, прочие — как есть. */
export function modelLabel(id) {
  const canonical = canonicalModel(id);
  return Object.hasOwn(LABELS, canonical) ? LABELS[canonical] : id;
}

export function orderModels(models, label = modelLabel) {
  const { compare } = new Intl.Collator(locale(), { numeric: true, sensitivity: 'base' });
  return [...models].sort((a, b) => compare(label(a), label(b)));
}

export function sourceTitle(type, source) {
  return source.shared ? tr("{0} (общее): {1}", type, source.name) : tr("{0} (личное): {1}", type, source.name);
}

export function sourceGroup(type, source) {
  return { key: `${type.toLowerCase()}:${source.id}`, title: sourceTitle(type, source), shared: !!source.shared };
}

export function orderSourceGroups(groups, order = me?.model_source_order || []) {
  const rank = new Map(order.map((key, index) => [key, index]));
  return [...groups].sort((a, b) => {
    const savedOrder = (rank.get(a.key) ?? rank.size) - (rank.get(b.key) ?? rank.size);
    if (savedOrder) return savedOrder;
    // У новых подключений порядок одинаков в настройках и в меню любого раздела.
    const [aType, aId] = a.key.split(':');
    const [bType, bId] = b.key.split(':');
    return aType.localeCompare(bType) || Number(a.shared) - Number(b.shared) || Number(aId) - Number(bId);
  });
}

export function sourceOptions(type, source, options) {
  const { key, title, shared } = sourceGroup(type, source);
  return el('optgroup', { label: title, 'data-model-source': key, 'data-model-shared': String(shared) }, ...options);
}

export function apiModelOptions(links, option) {
  return links.filter(link => link.models.length).map(link =>
    sourceOptions('API', link.connection, link.models.map(model => option(link, model))));
}

export function modelChoiceOptions(choices) {
  const groups = new Map();
  choices.forEach(({ connection, server, label }, index) => {
    const type = server ? 'MCP' : 'API';
    const source = server || connection;
    const key = `${type}:${source.id}`;
    if (!groups.has(key)) groups.set(key, { type, source, options: [] });
    groups.get(key).options.push(el('option', { value: String(index) }, label));
  });
  return [...groups.values()].map(({ type, source, options }) => sourceOptions(type, source, options));
}
