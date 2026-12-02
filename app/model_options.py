"""Editable connection model metadata. IDs are provider-defined, including aliases."""
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

Capability = Literal["text", "vision", "generate", "edit", "mask", "strength", "seed", "video",
                     "transcribe", "diarize", "dictation", "dictation_ru", "tts", "voices", "ocr",
                     "describe", "translate"]
ImageSize = Annotated[str, Field(pattern=r"^(?:auto|[1-9][0-9]{0,4}x[1-9][0-9]{0,4})$")]


class Options(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    label: str = Field("", max_length=100)
    api_id: str = Field("", max_length=200)
    capabilities: list[Capability] = Field(default_factory=list, max_length=18)
    format: Literal["", "asr_lite", "upscale_fast", "upscale_restore", "description", "named_wav", "video_native"] = ""
    route: str = Field("", max_length=160, pattern=r"^(?:/[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*)?$")
    release_id: str = Field("", max_length=200)
    release_photo: bool = False
    timeout: int | None = Field(None, strict=True, ge=10, le=3600)
    context_window: int | None = Field(None, strict=True, ge=8192, le=4_000_000)
    max_audio_seconds: int | None = Field(None, strict=True, ge=60, le=86400)
    fixed_seconds: int | None = Field(None, strict=True, ge=1, le=30)
    image_sizes: dict[Literal["832x1216", "1024x1024", "1216x832"], ImageSize] = Field(default_factory=dict)
    local: bool | None = Field(None, strict=True)
    transcript: bool | None = Field(None, strict=True)
    voices: dict[str, str] = Field(default_factory=dict, max_length=80)

    @field_validator("label", "api_id", "release_id")
    @classmethod
    def valid_text(cls, value):
        if any(ord(char) < 32 or 0xD800 <= ord(char) <= 0xDFFF for char in value):
            raise ValueError("недопустимые знаки")
        return value

    @field_validator("voices")
    @classmethod
    def valid_voices(cls, value):
        if any(not 0 < len(key) <= 100 or not 0 < len(label) <= 100 for key, label in value.items()):
            raise ValueError("ID и подпись голоса — от 1 до 100 знаков")
        for key, label in value.items():
            cls.valid_text(key)
            cls.valid_text(label)
        return value


def for_section(conn, section):
    return conn.model_options.get(section, {}) if conn is not None else {}


def get(conn, section, model):
    return for_section(conn, section).get(model, {})


def api_id(conn, section, model):
    return get(conn, section, model).get("api_id") or model


def operation(conn, section, format):
    return next((model for model, option in for_section(conn, section).items()
                 if option.get("format") == format), None)


def discovered(conn, section, ids):
    """Prefer a configured display ID when the provider exposes its wire ID."""
    names = {option.get("api_id") or model: model for model, option in for_section(conn, section).items()}
    return list(dict.fromkeys(names.get(model, model) for model in ids))
