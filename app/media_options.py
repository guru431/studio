"""Typed form values handed to the two Linux runners from video-tools."""
import re
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

Clock = Annotated[str, Field(pattern=r"^\d{2,3}-[0-5]\d-[0-5]\d$")]
Resolution = Annotated[str, Field(pattern=r"^[1-9]\d{1,3}x[1-9]\d{1,3}$")]
Extensions = Annotated[str, Field(pattern=r"^[a-zA-Z0-9]{1,10}(,[a-zA-Z0-9]{1,10})*$", max_length=350)]
Destination = Annotated[str, Field(max_length=480, pattern=r'^[^\x00-\x1f\x7f\\:*?"<>|]*$')]
DEFAULT_FORMATS = "3gp,avi,flv,mp4,mpg,mpeg,wmv,mov,asf,mkv,m4v,webm,mts,m2ts,vob,m4b,mp3,wma,ogg,m4a,aac,wav,flac,opus"
SOURCE_MAX = 100


class Options(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


def http_url(value):
    if not value or len(value) > 4096 or any(c.isspace() or ord(c) < 33 for c in value) or "\\" in value:
        raise ValueError("URL")
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.username is not None:
        raise ValueError("HTTP(S) URL")
    _ = parts.port
    return parts


def proxy_parts(value):
    if not value or len(value) > 1100 or any(c.isspace() or ord(c) < 33 or c in "\\\x7f" for c in value):
        raise ValueError("proxy")
    parts = urlsplit(value)
    if (parts.scheme not in ("http", "https", "socks4", "socks4a", "socks5", "socks5h")
            or not parts.hostname or parts.path or parts.query or parts.fragment or parts.port == 0
            or "%" in parts.hostname or "@" in parts.hostname):
        raise ValueError("proxy")
    return parts


class ProxySettings(Options):
    proxy_url: str = Field(max_length=1100)

    @field_validator("proxy_url")
    @classmethod
    def valid_proxy(cls, value):
        if value:
            proxy_parts(value)
        return value


class Download(Options):
    urls: list[str] = Field(min_length=1, max_length=30)
    quality: Literal["audio", "360", "480", "720", "1080", "1440", "2160", "subs_ru", "subs_en"] = "1080"
    format_preset: Literal["auto", "avc1_best", "avc1_https", "avc1_m3u8", "avc1_https_60fps",
                           "avc1_m3u8_60fps", "avc1_https_60fps_hdr", "old_combo"] = "auto"
    audio_format: Literal["best", "mp3", "m4a", "opus"] = "best"
    sponsorblock: Literal["off", "mark", "remove"] = "off"
    subtitles: Literal["off", "sidecar", "embed"] = "off"
    playlist_start: int | None = Field(None, ge=1, le=100000)
    playlist_end: int | None = Field(None, ge=1, le=100000)
    trim_start: Clock | None = None
    trim_end: Clock | None = None
    exact: bool = False
    cookies: bool = False
    translate: bool = False
    target_lang: Literal["ru", "en", "kk"] = "ru"
    voice: Literal["live", "tts"] = "live"
    translation_mode: Literal["mix", "dual_track", "replace"] = "mix"
    proxy: Literal["default", "configured", "direct", "custom"] = "default"
    proxy_url: str = Field("", max_length=1100)

    @field_validator("urls")
    @classmethod
    def urls_are_http(cls, urls):
        for url in urls:
            http_url(url)
        return list(dict.fromkeys(urls))

    @model_validator(mode="after")
    def check_ranges(self):
        if self.playlist_end is not None and self.playlist_end < (self.playlist_start or 1):
            raise ValueError("playlist")
        if self.trim_end and _seconds(self.trim_end) <= _seconds(self.trim_start or "00-00-00"):
            raise ValueError("trim")
        if self.proxy == "custom":
            proxy_parts(self.proxy_url)
        elif self.proxy_url:
            raise ValueError("proxy")
        return self


def _seconds(value):
    hours, minutes, seconds = map(int, value.split("-"))
    return hours * 3600 + minutes * 60 + seconds


def cut_ranges(spec):
    """Return pairs of millisecond positions in the user's order."""
    def position(text):
        if not re.fullmatch(r"(?:[0-9]{1,3}:)?[0-9]{1,3}:[0-5][0-9](?:\.[0-9]{1,3})?|[0-9]{1,7}(?:\.[0-9]{1,3})?", text):
            raise ValueError("time")
        base, _, fraction = text.partition(".")
        parts = list(map(int, base.split(":")))
        if len(parts) == 3 and parts[1] > 59:
            raise ValueError("minutes")
        return sum(n * 60**i for i, n in enumerate(reversed(parts))) * 1000 + int(fraction.ljust(3, "0"))

    intervals = []
    for pair in spec.split(";"):
        start, sep, end = pair.strip().replace("–", "-").partition("-")
        a = position(start.strip())
        b = position(end.strip()) if end.strip() else None
        if not sep or (b is not None and b <= a) or len(intervals) >= 50:
            raise ValueError("cut")
        intervals.append((a, b))
    return intervals


class Edit(Options):
    operation: Literal["probe", "clip", "cut", "mix", "replace", "add"] | None = None
    ranges: str = Field("", max_length=2000)
    accurate: bool = True
    track_speed: float = Field(1, ge=0.5, le=10, allow_inf_nan=False)
    original_volume: float = Field(0.3, ge=0, le=1, allow_inf_nan=False)
    track_language: str = Field("", pattern=r"^([a-z]{3})?$")
    audio_only: bool = False
    merge_files: bool = False
    create_frame: bool = False
    copy_codecs: bool = False
    extract_audio_copy: bool = False
    overwrite_existing: bool = False
    dry_run: bool = False
    enable_log: bool = False
    keep_aspect_ratio: bool = True
    threads: int | None = Field(4, ge=1, le=16)
    hw_accel: Literal["off", "intel", "nvidia"] = "off"
    gpu_preset: Literal["p1", "p2", "p3", "p4", "p5", "p6", "p7", "veryfast", "faster", "fast",
                        "medium", "slow", "slower", "veryslow"] | None = None
    gpu_tune: Literal["hq", "ll", "ull", "lossless"] | None = None
    gpu_rc: Literal["vbr", "cbr", "constqp"] | None = None
    audio_codec: Literal["aac", "libmp3lame", "libopus", "flac", "libvorbis"] | None = "aac"
    audio_channels: int | None = Field(2, ge=1, le=8)
    audio_bitrate: int | None = Field(128, ge=8, le=1536)
    sampling_rate: int | None = Field(48000, ge=8000, le=192000)
    normalize: Literal["loudnorm", "dynaudnorm"] | None = None
    video_codec: Literal["libx264", "libx265", "libsvtav1", "h264_nvenc", "hevc_nvenc", "av1_nvenc",
                         "h264_qsv"] | None = "libx264"
    resolution: Resolution | None = "1920x1080"
    video_bitrate: int | None = Field(None, ge=32, le=500000)
    framerate: float | None = Field(30, gt=0, le=240, allow_inf_nan=False)
    quality: int | None = Field(23, ge=0, le=51)
    rotation: Literal[0, 1, 2, 3] | None = None
    subtitles: Literal["burn", "meta"] | None = None
    container: Literal["mp4", "mkv", "webm", "avi", "ts"] | None = "mp4"
    speed: float | None = Field(None, gt=0, le=100, allow_inf_nan=False)
    start: Clock | None = None
    length: Clock | None = None
    split_by_silence: bool = False
    silence_duration: float = Field(2.0, gt=0, le=600, allow_inf_nan=False)
    silence_threshold: str = Field("-30dB", pattern=r"^-?\d{1,3}(?:\.\d{1,3})?dB$")
    save_old_extension: bool = False
    format_files_in: Extensions = DEFAULT_FORMATS
    subtitles_style: str = Field("FontName=Arial,FontSize=24,PrimaryColour=&HFFFFFF&", max_length=500)
    remote: bool = False
    remote_prefer: Literal["auto", "gpu", "cpu"] = "auto"
    remote_wait: int = Field(1800, ge=1, le=86400)
    asr: bool = False
    asr_lang: Literal["ru", "en"] = "ru"
    diarize: bool = True
    speakers: int | None = Field(None, ge=1, le=50)

    @field_validator("subtitles_style")
    @classmethod
    def check_style(cls, value):
        if value and not all(re.fullmatch(r"[A-Za-z]+=[\w &.+-]+", field) for field in value.split(",")):
            raise ValueError("ASS style")
        return value

    @model_validator(mode="after")
    def check_modes(self):
        if self.operation == "cut":
            cut_ranges(self.ranges)
        if sum((self.audio_only, self.create_frame, self.extract_audio_copy, self.copy_codecs)) > 1:
            raise ValueError("edit mode")
        if self.length and not _seconds(self.length):
            raise ValueError("duration")
        if self.resolution and max(map(int, self.resolution.split("x"))) > 8192:
            raise ValueError("resolution")
        return self


class EditPreset(Options):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]
    destination: Destination = ""
    edit: Edit


class NewJob(Options):
    kind: Literal["download", "edit", "doctor-download", "doctor-edit"]
    destination: Destination = ""
    fresh: bool = False
    sources: list[Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]] = Field(default_factory=list, max_length=SOURCE_MAX)
    library_audio: bool = False
    download: Download | None = None
    edit: Edit | None = None

    @model_validator(mode="after")
    def check_kind(self):
        if self.library_audio and (len(self.sources) != 1 or not self.edit
                                   or self.edit.operation not in {"mix", "add", "replace"}):
            raise ValueError("library audio requires a local video")
        if self.sources and self.kind != "edit":
            raise ValueError("sources")
        if (self.kind == "download") != (self.download is not None) or (self.kind == "edit") != (self.edit is not None):
            raise ValueError("job kind")
        return self
