"""Editable connection model metadata. IDs are provider-defined, including aliases."""
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from studio_native import core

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
        return core.model_text(value)

    @field_validator("voices")
    @classmethod
    def valid_voices(cls, value):
        return core.model_voices(value)


def for_section(conn, section):
    return conn.model_options.get(section, {}) if conn is not None else {}


def get(conn, section, model):
    return for_section(conn, section).get(model, {})


def api_id(conn, section, model):
    return core.model_api_id(for_section(conn, section), model)


def operation(conn, section, format):
    return core.model_operation(for_section(conn, section), format)


def discovered(conn, section, ids):
    """Prefer a configured display ID when the provider exposes its wire ID."""
    return core.discovered_models(for_section(conn, section), ids)
