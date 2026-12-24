"""Звук студии через ffmpeg debian (спека 2026-10-20-studio-sections-voice-design, 6.3–6.5).

- Длительность — у самого ffmpeg (`-progress pipe:1`, последнее `out_time_us`): ffprobe не нужен, и
  запись браузера (webm без длительности в заголовке) тоже меряется.
- Команды — argv-списком (`asyncio.create_subprocess_exec`, без оболочки), `-nostdin -hide_banner
  -loglevel error`, окружение — без окружения службы (`_env`). Только звук: аппаратное ускорение GPU тут ни при чём.
- Перед распознаванием запись сжимается всегда: mp3 16 кГц моно 32 кбит/с (COMPRESS) — 20 минут
  ≈ 5 МБ; это и шлюзу (slot-gate держит тело в памяти), и внешним сервисам (у OpenAI — 25 МБ).
- Временные файлы — `state.CFG.tmp_dir` (локальный диск рядом с базой, не шара): имена даёт
  `temp()`, удаляет их вызывающий в finally; при старте службы каталог чистится (`clean_tmp`).
- В журнал — только программа и код выхода: вывод ffmpeg (в нём путь к файлу) — нет. AudioError —
  слова для человека, без имён и путей.
"""
import asyncio
from async_file import file_io
import logging
import os
import uuid
from asyncio.subprocess import DEVNULL, PIPE
from pathlib import Path

import state
import media_spool
from studio_native import core

FFMPEG = "ffmpeg"
TIMEOUT_SEC = 900
BASE = [FFMPEG, "-nostdin", "-hide_banner", "-loglevel", "error", "-y"]
# A filename or MIME type is not a format check. Allow self-contained media inputs only.
INPUT = ["-protocol_whitelist", "file", "-format_whitelist",
         "aac,ac3,aiff,amr,ape,asf,avi,caf,dts,eac3,flac,flv,matroska,webm,mov,mp4,m4a,3gp,3g2,mj2,"
         "mp3,mpeg,mpegts,ogg,rm,wav,wv,w64", "-i"]
COMPRESS = ["-vn", "-ac", "1", "-ar", "16000", "-c:a", "libmp3lame", "-b:a", "32k"]
WAV = ["-vn", "-ac", "1", "-ar", "24000", "-c:a", "pcm_s16le"]

log = logging.getLogger("studio")


class AudioError(Exception):
    def __init__(self, message: str = "не удалось прочитать запись"):
        super().__init__(message)


def _env() -> dict:
    """Окружение ffmpeg — по образцу web._env: без окружения службы (там STUDIO_DATA_KEY), а он разбирает
    загруженные записи. PATH — службы: по нему ищется сам ffmpeg (на машине разработки — не /usr/bin);
    Windows (тесты) без SYSTEMROOT процессы не запускает."""
    env = {"PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"), "LANG": "C.UTF-8", "HOME": "/nonexistent"}
    if os.name == "nt":
        env["SYSTEMROOT"] = os.environ.get("SYSTEMROOT", r"C:\Windows")
    return env


async def _run(argv: list[str]) -> bytes:
    try:
        proc = await asyncio.create_subprocess_exec(*argv, stdin=DEVNULL, stdout=PIPE, stderr=PIPE, env=_env())
    except OSError:
        log.warning("звук: %s не запустился", argv[0])
        raise AudioError("обработка звука недоступна") from None
    try:
        out, _err = await asyncio.wait_for(proc.communicate(), TIMEOUT_SEC)
    except BaseException as e:                   # таймаут, отмена задания, остановка службы
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
        await proc.wait()
        if isinstance(e, TimeoutError):
            log.warning("звук: %s дольше %d с", argv[0], TIMEOUT_SEC)
            raise AudioError("запись обрабатывается слишком долго") from None
        raise
    if proc.returncode != 0:
        log.warning("звук: %s — код %d", argv[0], proc.returncode)
        raise AudioError()
    return out


def temp(suffix: str) -> Path:
    """Новое имя временного файла."""
    return state.CFG.tmp_dir / f"{uuid.uuid4().hex}{suffix}"


def clean_tmp() -> None:
    """При старте: каталог временных файлов есть и пуст (прерванные задания оставили своё)."""
    folder = state.CFG.tmp_dir
    folder.mkdir(parents=True, exist_ok=True)
    for f in folder.iterdir():
        f.unlink(missing_ok=True)
    if (root := media_spool.root()) is not None:
        import audio_worker
        audio_worker.clear(root)


async def _operate(operation, sources, destination=None, **options):
    if (root := media_spool.root()) is not None:
        import audio_worker
        return await audio_worker.request(root, operation, sources, destination, options)
    return await transcode(operation, sources, destination, **options)


EXPORTS = {"mp3": ("libmp3lame", "audio/mpeg"), "wav": ("pcm_s16le", "audio/wav"), "opus": ("libopus", "audio/ogg"),
           "flac": ("flac", "audio/flac"), "aac": ("aac", "audio/aac"), "pcm": ("pcm_s16le", "application/octet-stream")}


def validate_dub(options, count):
    if set(options) != {"cues", "duration", "mix", "volume"}:
        raise ValueError()
    cues, duration, volume = options["cues"], options["duration"], options["volume"]
    if (type(duration) is not int or not 1 <= duration <= 600000 or options["mix"] not in ("mix", "add", "replace")
            or type(volume) not in (int, float) or not 0 <= volume <= 1
            or not isinstance(cues, list) or not 1 <= len(cues) == count-2 <= 80):
        raise ValueError()
    for a, b, speed in cues:
        if (type(a) is not int or type(b) is not int or not 0 <= a < b <= duration+60000
                or type(speed) not in (int, float) or not 1 <= speed <= 8):
            raise ValueError()


def voiceover(sources, destination, options):
    validate_dub(options, len(sources))
    cues = options["cues"]
    end = max(options["duration"], max(c[1] for c in cues))/1000
    caption = sources[1].as_posix()
    if any(c in caption for c in "'\n\r,;[]"):
        raise AudioError()
    caption = caption.replace(":", r"\:")
    cmd = [*BASE, *INPUT, str(sources[0])]
    filters, tracks, active = [], [], []
    for i, (start, stop, speed) in enumerate(cues, 1):
        cmd.extend([*INPUT, str(sources[i+1])])
        filters.append(f"[{i}:a:0]aresample=24000,atempo={speed},atrim=duration={(stop-start)/1000},"
                       f"asetpts=PTS-STARTPTS,adelay={start}:all=1[cue{i}]")
        tracks.append(f"[cue{i}]")
        active.append(f"between(t,{start/1000},{stop/1000})")
    filters.append("".join(tracks) + f"amix=inputs={len(tracks)}:normalize=0,apad=whole_dur={end}[read]")
    mix = options["mix"]
    if mix == "mix":
        filters.extend([f"[0:a:0]volume={options['volume']}:enable='{'+'.join(active)}'[bed]",
                        "[bed][read]amix=inputs=2:duration=longest:normalize=0,alimiter[out]"])
    video = ("scale='min(iw,1920)':'min(ih,1080)':force_original_aspect_ratio=decrease:force_divisible_by=2,"
             f"tpad=stop_mode=clone:stop_duration={end},subtitles=filename='{caption}'")
    return [*cmd, "-filter_complex", ";".join(filters), "-map", "0:V:0", "-vf", video,
            *(["-map", "0:a:0"] if mix == "add" else []), "-map", "[out]" if mix == "mix" else "[read]",
            "-metadata:s:a:" + ("1" if mix == "add" else "0"), "language=rus", "-metadata", "comment=Synthetic voice",
            "-t", str(end), "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "veryfast", "-c:a", "aac",
            "-movflags", "+faststart", str(destination)]


async def transcode(operation, sources, destination, *, start=None, length=None, speed=1, runner=_run, **options):
    """Build the same fixed FFmpeg commands in the isolated worker and on the systemd profile."""
    if operation == "dub":
        return await runner(voiceover(sources, destination, options))
    if operation == "original_voice":
        return await runner([*BASE, *INPUT, str(sources[0]), "-map", "0:a:0", *COMPRESS, str(destination)])
    if operation == "vot_voice":
        return await runner([*BASE, *INPUT, str(sources[0]), "-map", "0:a:m:language:rus", *WAV, "-t", "605", str(destination)])
    if operation == "video_check":
        return await runner([*BASE, *INPUT, str(sources[0]), "-map", "0:V:0", "-map", "0:a:0", "-t", "0.5",
                             "-f", "null", "-"])
    if operation == "probe":
        return await runner([*BASE, *INPUT, str(sources[0]), "-vn", "-f", "null", "-progress", "pipe:1", "-nostats", "-"])
    if operation == "last_frame":
        return await runner([*BASE, "-sseof", "-1", *INPUT, str(sources[0]), "-map", "0:V:0", "-an",
                             "-fps_mode", "passthrough", "-update", "1", str(destination)])
    if operation in ("concat", "concat_video"):
        listing = destination.with_suffix(".txt")
        text = "".join("file '{}'\n".format(str(p).replace("'", "'\\''")) for p in sources)
        try:
            await file_io(listing.write_text, text, "utf-8")
            formats = "concat,mp3" if operation == "concat" else "concat,mov,mp4,m4a,3gp,3g2,mj2"
            return await runner([*BASE, "-protocol_whitelist", "file", "-format_whitelist", formats,
                                 "-f", "concat", "-safe", "0", "-i", str(listing), "-c", "copy", str(destination)])
        finally:
            await remove_temp(listing)
    argv = [*BASE]
    if start is not None:
        argv += ["-ss", f"{start:.3f}"]
    if operation == "cut":
        argv += ["-t", f"{length:.3f}"]
    for source in sources:
        argv += [*INPUT, str(source)]
    if operation.startswith("speech-"):
        suffix = operation.removeprefix("speech-")
        argv += ["-vn", "-af", f"atempo={speed}", "-c:a", EXPORTS[suffix][0]]
        if suffix == "pcm":
            argv += ["-f", "s16le", "-ac", "1", "-ar", "24000"]
    elif operation == "join":
        joined = "".join(f"[{i}:a]" for i in range(len(sources))) + f"concat=n={len(sources)}:v=0:a=1[a]"
        argv += ["-filter_complex", joined, "-map", "[a]", "-ac", "1", "-c:a", "libmp3lame", "-q:a", "4"]
    elif operation == "wav":
        argv += [*WAV, "-t", f"{length:.3f}"]
    elif operation == "cut":
        # Исходник уже CBR MP3. Второе кодирование добавляет задержку ещё одного кодировщика.
        argv += ["-vn", "-c:a", "copy"]
    else:
        argv += COMPRESS
    return await runner([*argv, str(destination)])


async def probe(path: Path) -> float:
    """Длительность, с: запись декодируется в никуда, время — из отчёта `-progress`."""
    out = await _operate("probe", [path])
    times = [line.split("=", 1)[1] for line in out.decode("ascii", "replace").splitlines()
             if line.startswith("out_time_us=")]
    try:
        seconds = int(times[-1]) / 1e6
    except (IndexError, ValueError):
        raise AudioError() from None
    if seconds <= 0:
        raise AudioError("в записи нет звука")
    return seconds


async def compress(src: Path, dst: Path) -> None:
    await _operate("compress", [src], dst)


async def cut(src: Path, start: float, length: float, dst: Path) -> None:
    """Часть записи с `start` длиной `length`, с — сжатая, как `compress` (длинная «Расшифровка» частями).
    `src` — уже итог `compress` (CBR mp3): поиск в нём точный, в webm без индекса и VBR mp3 — приблизительный."""
    await _operate("cut", [src], dst, start=start, length=length)


async def to_wav(src: Path, dst: Path, *, max_sec: float, start: float = 0) -> float:
    """Образец голоса: WAV PCM 16 бит моно 24 кГц, от start и не длиннее max_sec."""
    await _operate("wav", [src], dst, start=start or None, length=max_sec)
    return await probe(dst)


async def mp3_of(parts: list[Path], dst: Path) -> None:
    """Части (WAV или mp3) по порядку — один mp3."""
    await _operate("join", parts, dst)


def mp3_format(path: Path) -> "tuple | None":
    """Версия MPEG, слой, индекс частоты и «моно» первого кадра mp3 (после тега ID3v2); не mp3 или не читается — None."""
    try:
        with open(path, "rb") as f:
            f.seek(core.mp3_offset(f.read(10)))
            return core.mp3_header(f.read(4096))
    except OSError:
        return None


async def join_mp3(parts: list[Path], dst: Path) -> None:
    """mp3 записей озвучки по порядку — один mp3: одного вида (`mp3_format`) — без перекодирования (демультиплексор
    concat, `-c copy`), иначе (разные частоты моделей чата) — `mp3_of`. Список частей — рядом с `dst`, уходит сразу."""
    formats = await file_io(lambda: {mp3_format(p) for p in parts})
    if len(formats) != 1 or None in formats:
        await mp3_of(parts, dst)
        return
    await _operate("concat", parts, dst)





async def remove_temp(*paths: Path) -> None:
    """Убрать все части, даже если во время уборки пришла ещё одна отмена."""
    def remove():
        for path in paths:
            try:
                path.unlink(missing_ok=True)
            except OSError as e:
                log.warning("звук: временный файл не удалён (%s)", type(e).__name__)

    await file_io(remove)
