/* Только разбор текста в памяти. DOM и обязательная очистка остаются в странице. */
import '../vendor/marked.min.js';
import { codexFileCitationExtension } from './code-file-links.js';
import { visualizationExtension } from './visualization-markup.js';

const parser = new globalThis.marked.Marked({ gfm: true })
  .use({ extensions: [visualizationExtension, codexFileCitationExtension] });
const documentParser = new globalThis.marked.Marked({ gfm: true });

self.onmessage = ({ data: { id, text, document } }) => {
  try {
    self.postMessage({ id, tokens: (document ? documentParser : parser).lexer(text) });
  } catch {
    self.postMessage({ id, tokens: null });
  }
};
