import { api } from './api.js';
import { button, el, words } from './ui.js';
import { local as l } from './document-actions.js';

const jobs = '/api/media-workbench/jobs';
const stamp = sec => [Math.floor(sec / 3600), Math.floor(sec / 60) % 60, sec % 60]
  .map(part => String(part).padStart(2, '0')).join('-');

export async function mediaTask(action, files, opts, signal, status) {
  const request = (method, url, body, headers) => api(method, url, body, { signal, headers });
  const wait = async (path, label) => {
    status(label);
    for (;;) {
      const row = await request('GET', path);
      if (row.state === 'done') return row;
      if (!['working', 'queued', 'running', 'waiting'].includes(row.state))
        throw new Error(row.reason || row.detail || row.state);
      await new Promise(resolve => setTimeout(resolve, 1500));
    }
  };
  async function job(body, inputs, label) {
    status(label);
    const task = await request('POST', jobs, body);
    const path = jobs + '/' + task.id;
    try {
      for (const [i, file] of inputs.entries()) {
        await request('PUT', path + '/input', file, { 'x-studio-filename': encodeURIComponent(i + '-' + file.name) });
      }
      await request('POST', path + '/start');
    } catch (e) {
      await api('DELETE', path + '?uploading_only=true').catch(() => {});
      throw e;
    }
    const stop = () => { void api('DELETE', path, undefined, { keepalive: true }).catch(() => {}); };
    signal.addEventListener('abort', stop, { once: true });
    let result;
    try { result = await wait(path, label); }
    finally { signal.removeEventListener('abort', stop); }
    if (!result.files?.length) throw new Error(l('Нет файлов результата', 'No output'));
    return path;
  }
  const get = path => request('GET', path + '/result?file=0');
  if (action === 'probe') return get(await job({ kind: 'edit', edit: { operation: 'probe' } }, files, 'FFprobe'));
  let speed = 1;
  if (action === 'dub') {
    if (!!files.length === !!opts.query) throw new Error(l('Выберите один источник видео', 'Select one video source'));
    const start = opts.startSec || 0;
    const label = l('Подготовка видео', 'Preparing video');
    const clip = files.length ? await job({ kind: 'edit', edit: { operation: 'clip', start: stamp(start),
      length: opts.length ? stamp(opts.length) : null } }, files, label)
      : await job({ kind: 'download', download: { urls: [opts.query], trim_start: stamp(start),
        trim_end: opts.length ? stamp(start + opts.length) : null, playlist_end: 1 } }, [], label);
    const transcribe = await request('POST', clip + '/result/0/transcribe');
    const transcript = await wait('/api/transcripts/' + transcribe.id, l('Расшифровка', 'Transcribing'));
    const translate = await request('POST', '/api/translate', { text: transcript.segments.map(s => s.text).join('\n'),
      source_lang: 'auto', target_lang: 'ru' });
    const translation = await wait('/api/translate/' + translate.id, l('Перевод', 'Translating'));
    const text = translation.result_lang === 'ru' ? translation.parts.map(p => p.text + (p.sep || '')).join('')
      : transcript.segments.map(s => s.text).join('\n');
    const read = await request('POST', '/api/speeches/read', { text, origin: { kind: 'translate', id: translate.id } });
    const speech = await wait('/api/speeches/' + read.chat_id, l('Озвучка', 'Synthesizing speech'));
    if (speech.duration && transcript.duration) speed = Math.max(1, speech.duration / transcript.duration);
    const audio = await request('GET', '/api/media/' + encodeURIComponent(speech.media_id));
    files = [new File([await (await get(clip)).blob()], 'clip.mp4'), new File([await audio.blob()], 'ru.mp3')];
  }
  if (files.length !== 2) throw new Error(l('Выберите видео и звук', 'Select video and audio'));
  return get(await job({ kind: 'edit', edit: { operation: opts.mix, track_speed: speed } }, files, l('Монтаж', 'Muxing')));
}

// Three corresponding landmarks control position, scale and rotation. Pixels stay on the device.
export async function faceEditor(host, files, offer) {
  if (files.length !== 2) throw new Error(l('Выберите две фотографии', 'Choose two photos'));
  const sources = await Promise.all(files.map(file => createImageBitmap(file)));
  const note = el('p');
  const points = [[], []];
  const preview = el('canvas');
  const names = [l('левый глаз на экране', 'left eye on screen'), l('правый глаз', 'right eye'), l('центр рта', 'mouth center')];
  const save = button(l('Сохранить PNG', 'Save PNG'), { class: 'btn', hidden: true },
    () => preview.toBlob(blob => { if (blob) offer(blob, 'portrait.png'); }));
  function render() {
    const [src, dst] = sources;
    preview.width = dst.width;
    preview.height = dst.height;
    const ctx = preview.getContext('2d');
    ctx.drawImage(dst, 0, 0);
    const frame = ([a, b, mouth]) => {
      const dx = b.x - a.x, dy = b.y - a.y;
      const x = (a.x + b.x)/2, y = (a.y + b.y)/2;
      if (Math.abs(dx * (mouth.y-y) - dy * (mouth.x-x)) < 10) throw new Error(l('Отметьте три разные точки', 'Mark three distinct points'));
      return new DOMMatrix([dx, dy, mouth.x - x, mouth.y - y, x, y]);
    };
    const from = frame(points[0]);
    const to = frame(points[1]);
    const layer = el('canvas', { width: dst.width, height: dst.height });
    const paint = layer.getContext('2d');
    paint.setTransform(to.multiply(from.inverse()));
    paint.drawImage(src, 0, 0);
    paint.setTransform(to);
    paint.translate(0, .35);
    paint.scale(1.02, 1.28);
    paint.globalCompositeOperation = 'destination-in';
    const fade = paint.createRadialGradient(0, 0, .6, 0, 0, 1);
    fade.addColorStop(0, 'black');
    fade.addColorStop(1, 'transparent');
    paint.fillStyle = fade;
    paint.fillRect(-2, -2, 4, 4);
    ctx.drawImage(layer, 0, 0);
    save.hidden = preview.hidden = false;
  }
  const update = () => {
    const i = points[0].length === 3 ? 1 : 0;
    note.textContent = points[i].length === 3 ? '' : (i ? l('Фото 2 · ', 'Photo 2 · ') : l('Фото 1 · ', 'Photo 1 · ')) + names[points[i].length];
    if (!note.textContent) {
      try { render(); } catch (e) { note.textContent = words(e); }
    }
  };
  const views = sources.map((image, i) => {
    const canvas = el('canvas', { width: image.width, height: image.height });
    const ctx = canvas.getContext('2d');
    ctx.drawImage(image, 0, 0);
    canvas.onclick = e => {
      if (points[i].length === 3 || (i && points[0].length !== 3)) return;
      const box = canvas.getBoundingClientRect();
      const p = { x: (e.clientX - box.left) * image.width/box.width, y: (e.clientY-box.top) * image.height/box.height };
      points[i].push(p);
      ctx.beginPath();
      ctx.arc(p.x, p.y, 5*image.width/box.width, 0, 2*Math.PI);
      ctx.fillStyle = 'orange';
      ctx.fill();
      update();
    };
    return canvas;
  });
  const reset = button(l('Начать заново', 'Reset'), { class: 'btn btn-sm' }, () => {
    points.forEach((p, i) => { p.length = 0; views[i].getContext('2d').drawImage(sources[i], 0, 0); });
    save.hidden = preview.hidden = true;
    update();
  });
  preview.hidden = true;
  host.append(reset, note, ...views, preview, save);
  update();
}
