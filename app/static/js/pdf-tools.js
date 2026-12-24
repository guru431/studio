import { api } from './api.js';
import { tr } from './i18n.js';
import { saveFile } from './save.js';
import { button, el, field, words } from './ui.js';

export const PDF_ACTIONS = new Map([
  ['info', tr("Сведения о PDF")],
  ['text', tr("Извлечь текстовый слой PDF")],
  ['tables', tr("Таблицы из текстового слоя в Excel")],
  ['merge', tr("Склеить PDF")],
  ['split', tr("Разделить PDF")],
  ['rotate', tr("Повернуть страницы PDF")],
  ['delete', tr("Удалить страницы PDF")],
  ['compress', tr("Сжать PDF")],
  ['png', tr("PDF в картинки")],
  ['spread', tr("Разрезать развороты")],
]);

const PAGE_HELP = {
  tables: tr("Столбцы определяются по пробелам или вертикальным чертам. Проверьте результат по исходнику."),
  png: tr("Введите номера и диапазоны через запятую. Пустое поле — все страницы."),
  text: tr("Введите номера и диапазоны через запятую. Пустое поле — все страницы."),
  spread: tr("Укажите номера разворотов или оставьте поле пустым. Страницы, у которых ширина не превышает высоту более чем на 15%, останутся целыми."),
  split: tr("Введите диапазоны через запятую. Точка с запятой разделяет файлы. Пустое поле — отдельный PDF на каждую страницу."),
  rotate: tr("Введите номера и диапазоны через запятую. Пустое поле — все страницы."),
  delete: tr("Введите номера и диапазоны страниц, которые нужно удалить."),
};

function resultName(response) {
  const header = response.headers.get('Content-Disposition') || '';
  const utf8 = /filename\*=UTF-8''([^;]+)/i.exec(header)?.[1];
  return utf8 ? decodeURIComponent(utf8) : /filename="([^"]+)"/i.exec(header)?.[1] || 'result.pdf';
}

/** Локальный выбор файлов, результат запроса хранится до выхода из инструментов. */
export function pdfWorkbench() {
  const operation = el('select', { id: 'pdf-operation', class: 'input' }, ...[...PDF_ACTIONS].map(([value, title]) =>
    el('option', { value }, title)));
  const input = el('input', { id: 'pdf-input', class: 'input', type: 'file', accept: '.pdf,application/pdf' });
  const filesList = el('ol', { id: 'pdf-input-list', class: 'pdf-input-list' });
  const pages = el('input', { id: 'pdf-pages', class: 'input', maxlength: '400', placeholder: '1-3, 5' });
  const pageField = field(tr("Страницы"), pages);
  const help = el('p', { class: 'muted small', id: 'pdf-pages-help' });
  pages.setAttribute('aria-describedby', help.id);
  const angle = el('select', { id: 'pdf-angle', class: 'input' },
    ...[90, 180, 270].map(value => el('option', { value }, `${value}°`)));
  const angleField = field(tr("Поворот по часовой стрелке"), angle);
  const dpi = el('input', { id: 'pdf-dpi', class: 'input', type: 'number', min: 36, max: 600, value: 300 });
  const resolution = field(tr("Разрешение PNG (DPI, до 2200 пикселей по длинной стороне)"), dpi);
  const quality = el('select', { class: 'input', id: 'pdf-quality' },
    ...[['lossless', tr("Без потерь")], ['screen', tr("Экран")], ['ebook', tr("Электронная книга")],
      ['printer', tr("Печать")], ['prepress', tr("Допечатная подготовка")]]
      .map(([value, name]) => el('option', { value }, name)));
  const maxChars = el('input', { class: 'input', type: 'number', min: 1, max: 2000000 });
  const limit = field(tr("Предел знаков"), maxChars);
  const filename = el('input', { class: 'input', maxlength: 120 });
  const nameField = field(tr("Имя файла без расширения"), filename);
  const compression = field(tr("Качество изображений"), quality);
  const rightFirst = el('input', { id: 'pdf-right-first', type: 'checkbox' });
  const order = el('label', { class: 'check' }, rightFirst, tr("Правая половина первой"));
  const notice = el('p', { class: 'muted small', id: 'pdf-tools-status', role: 'status' });
  const output = el('div', { class: 'pdf-tools-result', id: 'pdf-tools-result' });
  const submit = button(tr("Обработать PDF"), { type: 'submit', class: 'btn btn-accent', id: 'pdf-run' });
  const controls = el('fieldset', { class: 'pdf-tool-fields' }, field(tr("Действие"), operation), field('PDF', input),
    filesList, nameField, pageField, help, angleField, order, resolution, compression, limit);
  const preview = button(tr("Состав PDF"), { type: 'submit', class: 'btn', id: 'pdf-preview' });
  const form = el('form', { class: 'pdf-tool-form' }, controls, el('div', { class: 'row' }, submit, preview));
  const node = el('section', { id: 'pdf-tools', class: 'pdf-tools', hidden: true },
    el('div', { class: 'pdf-tools-body' }, el('h2', {}, tr("Инструменты PDF")), form, notice, output));
  let files = [];
  let request = null;

  function move(from, to) {
    [files[from], files[to]] = [files[to], files[from]];
    clearResult();
    paintFiles();
    const arrows = filesList.children[to].querySelectorAll('button');
    const target = arrows[to < from ? 0 : 1];
    (target.disabled ? arrows[to < from ? 1 : 0] : target).focus();
  }

  function paintFiles() {
    const merge = operation.value === 'merge';
    filesList.replaceChildren(...files.map((file, index) => el('li', {}, el('span', {}, file.name), merge
      ? el('div', { class: 'row' },
        button('↑', { class: 'btn btn-sm', title: tr("Выше"), 'aria-label': tr("Выше") + ' · ' + file.name, disabled: index === 0 },
          () => move(index, index - 1)),
        button('↓', { class: 'btn btn-sm', title: tr("Ниже"), 'aria-label': tr("Ниже") + ' · ' + file.name, disabled: index === files.length - 1 },
          () => move(index, index + 1))) : null,
      button(tr("Убрать"), { type: 'button', class: 'btn btn-sm' }, () => {
        files.splice(index, 1);
        input.value = '';
        clearResult();
        paintFiles();
      }))));
    preview.hidden = operation.value === 'info';
    preview.disabled = submit.disabled = request !== null || (merge ? files.length < 2 : files.length !== 1);
    if (!merge && files.length > 1) notice.textContent = tr("Оставьте один файл PDF");
  }

  function paintOperation() {
    input.multiple = operation.value === 'merge';
    input.accept = input.multiple ? '.pdf,.jpg,.jpeg,.png' : '.pdf,application/pdf';
    nameField.hidden = !input.multiple;
    limit.hidden = maxChars.disabled = operation.value !== 'text';
    pageField.hidden = help.hidden = !Object.hasOwn(PAGE_HELP, operation.value);
    help.textContent = PAGE_HELP[operation.value] || '';
    pages.required = operation.value === 'delete';
    angleField.hidden = operation.value !== 'rotate';
    order.hidden = operation.value !== 'spread';
    resolution.hidden = dpi.disabled = operation.value !== 'png';
    compression.hidden = operation.value !== 'compress';
    paintFiles();
  }

  function clearResult() {
    notice.textContent = '';
    output.replaceChildren();
  }

  input.addEventListener('change', () => {
    files = [...input.files];
    clearResult();
    paintFiles();
  });
  for (const control of [pages, angle, rightFirst, dpi, quality, maxChars, filename]) {
    control.addEventListener('input', clearResult);
    control.addEventListener('change', clearResult);
  }
  operation.addEventListener('change', () => {
    history.replaceState(history.state, '', '#/ocr?pdf=' + operation.value);
    pages.value = '';
    clearResult();
    paintOperation();
  });

  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (submit.disabled || request) return;
    clearResult();
    const action = operation.value;
    const body = new FormData();
    for (const file of files) body.append('file', file);
    const params = new URLSearchParams();
    if (Object.hasOwn(PAGE_HELP, action)) params.set('pages', pages.value.trim());
    if (action === 'rotate') params.set('angle', angle.value);
    if (action === 'png') {
      params.set('dpi', dpi.value || '300');
      params.set('single_png', 'true');
    }
    if (action === 'text' && maxChars.value) params.set('max_chars', maxChars.value);
    if (action === 'info') params.set('details', 'true');
    if (action === 'compress') params.set('quality', quality.value);
    if (action === 'spread' && rightFirst.checked) params.set('right_first', 'true');
    const controller = request = new AbortController();
    const inspecting = event.submitter === preview;
    if (inspecting) params.set('preview', 'true');
    controls.disabled = submit.disabled = preview.disabled = true;
    notice.textContent = tr("Обрабатываю PDF…");
    try {
      const result = await api('POST', `/api/ocr/pdf-tools/${action}?${params}`, body,
        { signal: controller.signal });
      if (controller.signal.aborted) return;
      if (inspecting) {
        notice.textContent = '';
        if (result.excluded.length) output.append(el('p', { class: 'error' }, tr("Исключены страницы") + ' ' + result.excluded.join(', ')));
        if (result.rotated?.length) output.append(el('p', {},
          tr("Поворот на {0}°", result.angle) + ' · ' + result.rotated.join(', ')));
        if (action === 'spread') output.append(el('p', {}, result.right_first ? tr("Правая половина первой") : tr("Левая половина первой")));
        for (const part of result.parts) {
          if (action === 'spread') {
            output.append(el('p', {}, tr("Разворотов: {0} → страниц: {1}", part.pages.length, part.pages.length * 2 + result.kept.length)));
            if (result.kept.length) output.append(el('p', {}, tr("Останутся целыми") + ' · ' + result.kept.join(', ')));
          }
          output.append(el('p', {}, part.name + ' · ' + part.pages.join(', ')),
            ...part.images.map(image => el('span', { class: 'pdf-preview' },
              el('img', { alt: part.name, src: 'data:image/png;base64,' + image }))));
        }
      } else if (action === 'info') {
        const count = new Intl.NumberFormat(document.documentElement.lang);
        const info = [[tr("Страниц"), result.pages], [tr("Размер, байт"), result.size],
          [tr("С текстом"), result.text_pages], [tr("Сканы"), result.scan_pages],
          [tr("Без текста и изображений"), result.other_pages]];
        output.append(el('dl', { class: 'pdf-info' }, ...info.flatMap(([label, value]) =>
          [el('dt', {}, label), el('dd', {}, count.format(value))])));
        output.append(el('p', {}, tr("Первая страница, мм") + ' · ' + result.width_mm + ' × ' + result.height_mm));
        for (const [name, value] of Object.entries(result.metadata)) output.append(el('p', {}, name + ' · ' + value));
        notice.textContent = '';
      } else {
        const data = await result.blob();
        if (controller.signal.aborted) return;
        const stem = filename.value.trim().replace(/[\\/:*?"<>|\x00-\x1f]/g, '_');
        const file = new File([data], action === 'merge' && stem ? stem + '.pdf' : resultName(result), { type: data.type });
        output.append(el('span', {}, file.name), button(tr("Скачать"), { class: 'btn btn-accent', id: 'pdf-download' }, () => saveFile(file, node)));
        notice.textContent = action === 'compress' && file.size === files[0].size
          ? tr("Размер не уменьшился. Сохранён исходный файл.") : tr("Файл готов");
      }
    } catch (error) {
      if (!controller.signal.aborted) notice.textContent = words(error);
    } finally {
      if (request === controller) {
        request = null;
        controls.disabled = false;
        paintFiles();
      }
    }
  });

  function reset() {
    request?.abort();
    request = null;
    controls.disabled = false;
    input.value = pages.value = '';
    files = [];
    clearResult();
  }

  return {
    node,
    show(action) {
      const found = PDF_ACTIONS.has(action);
      if (!found || (!node.hidden && action !== operation.value)) reset();
      node.hidden = !found;
      if (found) operation.value = action;
      paintOperation();
      return found;
    },
    destroy: reset,
  };
}
