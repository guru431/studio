import { api } from './api.js';
import { button, el, words } from './ui.js';
import { tr } from './i18n.js';

const jobs = '/api/media-workbench/jobs';
function stamp(seconds) {
  const sec = Math.round(seconds);
  return [Math.floor(sec / 3600), Math.floor(sec / 60) % 60, sec % 60]
    .map(part => String(part).padStart(2, '0')).join('-');
}

export async function mediaTask(action, files, opts, signal, status) {
  const request = (method, url, body, headers) => api(method, url, body, { signal, headers });
  const wait = async (path, label) => {
    status(label);
    // У обработчика до четырёх часов на задание, оставляем час на очередь.
    const deadline = AbortSignal.timeout(5 * 60 * 60 * 1000);
    const active = AbortSignal.any([signal, deadline]);
    try {
      for (;;) {
        const row = await api('GET', path, undefined, { signal: active });
        if (row.state === 'done') return row;
        if (!['working', 'queued', 'running', 'waiting'].includes(row.state))
          throw new Error(row.reason || row.detail || row.state);
        active.throwIfAborted();
        await new Promise((resolve, reject) => {
          const abort = () => { clearTimeout(timer); reject(active.reason); };
          const timer = setTimeout(() => {
            active.removeEventListener('abort', abort);
            resolve();
          }, 1500);
          active.addEventListener('abort', abort, { once: true });
        });
      }
    } catch (err) {
      if (deadline.aborted) throw new Error(tr("Время ожидания истекло. Проверьте задание в истории раздела."));
      throw err;
    }
  };
  async function job(body, inputs, label) {
    status(label);
    const task = await request('POST', jobs, body).catch(error => {
      if (error.code !== 'media_confirm' || !window.confirm(words(error))) throw error;
      return request('POST', jobs, body, { 'x-studio-confirmed': '1' });
    });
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
    if (!result.files?.length) throw new Error(tr("Нет файлов результата"));
    return path;
  }
  const get = path => request('GET', path + '/result?file=0');
  if (action === 'probe') return get(await job({ kind: 'edit', edit: { operation: 'probe' } }, files, 'FFprobe'));
  if (action === 'site-info') {
    const probe = await job({ kind: 'download', download: { urls: [opts.query], metadata_only: true } }, [], 'yt-dlp');
    return (await get(probe)).json();
  }
  if (action === 'captions' || action === 'with-video') {
    const download = { urls: [opts.query], playlist_end: 1 };
    if (!opts.include_video) Object.assign(download, { quality: 'audio', audio_format: 'wav' });
    const clip = await job({ kind: 'download', download }, [], tr("Подготовка видео"));
    const video = opts.include_video ? clip + '/result?file=0' : null;
    if (action === 'with-video') return video;
    const transcript = await request('POST', clip + '/result/0/transcribe');
    const base = '/api/transcripts/' + transcript.id;
    await wait(base, tr("Расшифровка"));
    const format = async type => (await request('GET', base + '/export?format=' + type)).text();
    return { video, text: await format('txt'), srt: await format('srt'), language: tr("Расшифровка"), automatic: true };
  }
  let speed = 1;
  if (action === 'dub') {
    if (!!files.length === !!opts.query) throw new Error(tr("Выберите один источник видео"));
    const start = opts.startSec || 0;
    const vot = opts.dubbing === 'vot';
    const timed = vot || opts.dubbing === 'timed' || opts.dubbing === 'samples';
    const headers = { 'x-studio-confirmed': '1', 'x-studio-dub': opts.dubbing,
      'x-studio-language': vot ? 'auto' : opts.spoken || 'auto',
      'x-studio-mix': opts.mix, 'x-studio-volume': String(opts.original_volume ?? 0.3) };
    if (timed) {
      if (opts.length > 600) throw new Error(tr("Для озвучки по репликам выберите до 600 секунд"));
      if (vot && (files.length || start || opts.length)) throw new Error(tr("Выберите публичную ссылку YouTube без обрезки"));
      const question = vot ? tr("Передать публичную ссылку YouTube Яндексу? При сбое или плохом звуке Studio использует внутреннюю озвучку.") :
        opts.dubbing === 'samples' ?
        tr("У вас есть согласие на использование голосов из видео? Временные образцы будут переданы внутренней модели озвучки.") :
        tr("Отправить видео на расшифровку, перевод и озвучку по репликам?");
      if (!window.confirm(question)) throw new DOMException('Aborted', 'AbortError');
      if (files.length && !start && !opts.length) {
        return request('POST', '/api/transcripts', files[0], { ...headers, 'x-studio-name': encodeURIComponent(files[0].name) });
      }
    }
    const label = tr("Подготовка видео");
    if (vot) {
      const info = await request('POST', '/api/my-files/tools/reference/video-info', { query: opts.query });
      if (!info.public || info.live || !info.audio || !info.duration || info.duration > 600 || /^ru(-|$)/i.test(info.language))
        throw new Error(tr("Нужен публичный ролик до 600 секунд с нерусской звуковой дорожкой"));
      opts.query = info.url;
      let prepared;
      try {
        prepared = await job({ kind: 'download', download: { urls: [info.url], recorded_only: true, playlist_end: 1,
          translate: true, voice: 'tts', target_lang: 'ru', translation_mode: 'dual_track' } }, [], label);
      } catch (e) {
        if (signal.aborted || e.name === 'AbortError' || (e.status && e.code !== 'media_vot')) throw e;
      }
      if (prepared) return request('POST', prepared + '/result/0/transcribe', undefined, headers);
      headers['x-studio-dub'] = 'timed';
    }
    const clip = files.length ? await job({ kind: 'edit', edit: { operation: 'clip', start: stamp(start),
      length: opts.length ? stamp(opts.length) : null } }, files, label)
      : await job({ kind: 'download', download: { urls: [opts.query], trim_start: stamp(start),
        trim_end: opts.length ? stamp(start + opts.length) : null, playlist_end: 1, ...(timed ? { recorded_only: true } : {}) } }, [], label);
    if (timed) return request('POST', clip + '/result/0/transcribe', undefined, headers);
    const transcribe = await request('POST', clip + '/result/0/transcribe');
    const transcript = await wait('/api/transcripts/' + transcribe.id, tr("Расшифровка"));
    const translate = await request('POST', '/api/translate', { text: transcript.segments.map(s => s.text).join('\n'),
      source_lang: 'auto', target_lang: 'ru' });
    const translation = await wait('/api/translate/' + translate.id, tr("Перевод"));
    const text = translation.result_lang === 'ru' ? translation.parts.map(p => p.text + (p.sep || '')).join('')
      : transcript.segments.map(s => s.text).join('\n');
    const read = await request('POST', '/api/speeches/read', { text, origin: { kind: 'translate', id: translate.id } });
    const speech = await wait('/api/speeches/' + read.chat_id, tr("Озвучка"));
    if (speech.duration && transcript.duration) speed = Math.max(1, speech.duration / transcript.duration);
    const audio = await request('GET', '/api/media/' + encodeURIComponent(speech.media_id));
    files = [new File([await (await get(clip)).blob()], 'clip.mp4'), new File([await audio.blob()], 'ru.mp3')];
  }
  if (files.length !== 2) throw new Error(tr("Выберите видео и звук"));
  const edit = { operation: opts.mix, track_speed: speed };
  if (opts.mix === 'mix' && opts.original_volume != null) edit.original_volume = opts.original_volume;
  if (opts.track_language) edit.track_language = opts.track_language;
  return get(await job({ kind: 'edit', edit }, files, tr("Монтаж")));
}

// Three corresponding landmarks control position, scale and rotation. Pixels stay on the device.
export async function faceEditor(host, files, offer) {
  if (files.length !== 2) throw new Error(tr("Выберите две фотографии"));
  const sources = await Promise.all(files.map(file => createImageBitmap(file)));
  const note = el('p');
  const points = [[], []];
  const preview = el('canvas');
  const names = [tr("левый глаз на экране"), tr("правый глаз"), tr("центр рта")];
  const save = button(tr("Сохранить PNG"), { class: 'btn', hidden: true },
    () => preview.toBlob(blob => { if (blob) offer(blob, 'portrait.png'); }));
  function render(fromPoints = points[0], targets = [points[1]]) {
    const [src, dst] = sources;
    preview.width = dst.width;
    preview.height = dst.height;
    const ctx = preview.getContext('2d');
    ctx.drawImage(dst, 0, 0);
    const frame = ([a, b, mouth]) => {
      const dx = b.x - a.x, dy = b.y - a.y;
      const x = (a.x + b.x)/2, y = (a.y + b.y)/2;
      if (Math.abs(dx * (mouth.y-y) - dy * (mouth.x-x)) < 10) throw new Error(tr("Отметьте три разные точки"));
      return new DOMMatrix([dx, dy, mouth.x - x, mouth.y - y, x, y]);
    };
    const from = frame(fromPoints).inverse();
    const layer = el('canvas', { width: dst.width, height: dst.height });
    const paint = layer.getContext('2d');
    for (const target of targets) {
      const to = frame(target);
      paint.resetTransform();
      paint.clearRect(0, 0, layer.width, layer.height);
      paint.globalCompositeOperation = 'source-over';
      paint.setTransform(to.multiply(from));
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
    }
    save.hidden = preview.hidden = false;
  }
  const update = () => {
    const i = points[0].length === 3 ? 1 : 0;
    note.textContent = points[i].length === 3 ? '' : (i ? tr("Фото 2 · ") : tr("Фото 1 · ")) + names[points[i].length];
    if (!note.textContent) {
      try { render(); } catch (e) { note.textContent = words(e); }
    }
  };
  const views = sources.map((image, i) => {
    const canvas = el('canvas', { width: image.width, height: image.height });
    const ctx = canvas.getContext('2d');
    ctx.drawImage(image, 0, 0);
    canvas.onclick = e => {
      if (selection.childElementCount || points[i].length === 3 || (i && points[0].length !== 3)) return;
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
  const selection = el('div');
  const detect = button(tr("Найти лица на устройстве"), { class: 'btn btn-sm', hidden: !globalThis.FaceDetector }, async () => {
    detect.disabled = true;
    try {
      const detector = new globalThis.FaceDetector({ maxDetectedFaces: 20 });
      const found = [];
      for (const source of sources) {
        const faces = await detector.detect(source);
        const area = ({ boundingBox: b }) => b.width * b.height;
        if (!faces.length) throw new Error();
        found.push(faces.sort((a, b) => area(b) - area(a)));
      }
      if (!host.isConnected || !detect.isConnected) return;
      reset.click();
      function landmarks({ boundingBox: b, landmarks: marks = [] }) {
        const centers = type => marks.filter(m => m.type === type && m.locations.length).map(m => {
          const mean = key => m.locations.reduce((s, p) => s + p[key], 0) / m.locations.length;
          return { x: mean('x'), y: mean('y') };
        });
        const at = (x, y) => ({ x: b.x + x*b.width, y: b.y + y*b.height });
        const eyes = centers('eye').sort((a, b) => a.x-b.x);
        return [...(eyes.length === 2 ? eyes : [at(.32, .39), at(.68, .39)]), centers('mouth')[0] || at(.5, .74)];
      }
      const picks = [];
      found.forEach((faces, n) => {
        const ctx = views[n].getContext('2d');
        const size = Math.max(12, Math.round(views[n].width/22));
        ctx.font = 'bold ' + size + 'px sans-serif';
        ctx.lineWidth = Math.max(1, size/10);
        ctx.strokeStyle = ctx.fillStyle = 'orange';
        const pick = el('select', { class: 'input', multiple: n === 1,
          'aria-label': n ? tr("Лица назначения") : tr("Исходное лицо") });
        faces.forEach(({ boundingBox: b }, i) => {
          ctx.strokeRect(b.x, b.y, b.width, b.height);
          ctx.fillText(String(i+1), b.x, b.y + size);
          pick.append(el('option', { value: String(i), selected: i === 0 }, tr("Фото {0} · лицо {1}", n+1, i+1)));
        });
        picks.push(pick);
      });
      const apply = () => {
        const targets = Array.from(picks[1].selectedOptions, o => landmarks(found[1][Number(o.value)]));
        save.hidden = preview.hidden = true;
        if (targets.length) render(landmarks(found[0][picks[0].selectedIndex]), targets);
      };
      for (const pick of picks) pick.onchange = apply;
      selection.replaceChildren(...picks);
      note.textContent = '';
      apply();
    } catch {
      note.textContent = tr("Не удалось определить лица. Отметьте глаза и рот вручную.");
    } finally { detect.disabled = false; }
  });
  const reset = button(tr("Начать заново"), { class: 'btn btn-sm' }, () => {
    selection.replaceChildren();
    points.forEach((p, i) => { p.length = 0; views[i].getContext('2d').drawImage(sources[i], 0, 0); });
    save.hidden = preview.hidden = true;
    update();
  });
  preview.hidden = true;
  host.append(detect, reset, note, ...views, selection, preview, save);
  update();
}
