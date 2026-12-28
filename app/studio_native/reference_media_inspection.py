"""Проверка утилиты, файлов MP3, первого кадра и расширенных частей MIME."""
from .reference_audio_transport import audio_compatible
from .reference_audio_wire import audio_mp3_format
from .reference_bounded_body import picture_encoded
from .reference_picture_pipeline import video_frame, video_motion
from .reference_stream_digests import stream_sha256
from .reference_version_data import approved_digest
from .reference_web_requests import approved_files


def approved_program(directory, executable):
    manifest = directory / "current.sha256"
    if directory.resolve() != directory or manifest.is_symlink() or manifest.stat().st_size > 256:
        raise ValueError()
    digest = approved_digest(manifest.read_text(encoding="ascii"))
    program = directory / ("yt-dlp-" + digest)
    if program.is_symlink() or not executable(program):
        raise ValueError()
    metadata = [path.stat() for path in (directory, manifest, program)]
    size = metadata[-1].st_size
    if not approved_files(metadata, size):
        raise ValueError()
    with program.open("rb") as stream:
        if stream_sha256(stream, 256 << 10) != digest or stream.tell() != size:
            raise ValueError()
    return str(program)


def audio_mp3_file(path):
    try:
        with open(path, "rb") as stream:
            return audio_mp3_format(stream)
    except OSError:
        return None


def audio_mp3_files(paths):
    return audio_compatible(audio_mp3_file(path) for path in paths)


def video_prepare_frame(data, source, body, ops, blur, render, error):
    if body.orientation != "source":
        frame = video_frame(source, body.orientation, ops, blur)
        data = picture_encoded(frame, "PNG", {})
    else:
        frame = source
    try:
        return data, video_motion(frame, body, render)
    except ValueError as exc:
        raise error(str(exc)) from None


def mime_fallback(raw, content_type, error, parse, entry):
    try:
        message = parse(b"Content-Type: " + content_type.encode("ascii") + b"\r\nMIME-Version: 1.0\r\n\r\n" + raw)
    except UnicodeError:
        raise error("некорректный Content-Type", 400) from None
    if not message.is_multipart() or message.defects:
        raise error("некорректный multipart", 400)
    parts = list(message.iter_parts())
    return len(parts), map(entry, parts)
