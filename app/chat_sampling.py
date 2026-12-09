"""Sampling parameters that a chat can override on API and MCP models."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


DEFAULT_MODES = {"thinking_token_budget": ("automatic", "unlimited"), "reasoning_effort": ("template",)}


class SamplingParams(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    temperature: float | None = Field(None, ge=0, le=2, allow_inf_nan=False)
    top_p: float | None = Field(None, gt=0, le=1, allow_inf_nan=False)
    reasoning_effort: Literal["low", "medium", "high"] | None = None
    top_k: int | None = Field(None, ge=-1)
    min_p: float | None = Field(None, ge=0, le=1, allow_inf_nan=False)
    thinking_token_budget: int | None = Field(None, ge=0)


class ReportedParams(SamplingParams):
    reasoning_effort: Literal["none", "minimal", "low", "medium", "high", "xhigh", "max"] | None = None


def reported(raw):
    """Retain only well-typed parameter values explicitly reported by a provider."""
    if not isinstance(raw, dict):
        return {}
    values = {}
    for key in ReportedParams.model_fields.keys() & raw.keys():
        try:
            values.update(ReportedParams.model_validate({key: raw[key]}).model_dump(exclude_none=True))
        except ValueError:
            continue
    return values


def catalogue(raw):
    if not isinstance(raw, dict):
        return {}
    fields = {}
    for key in ReportedParams.model_fields.keys() & raw.keys():
        spec = raw[key]
        if isinstance(spec, dict) and (type(spec.get("supported")) is bool or spec.get("supported") is None):
            supported = spec.get("supported")
            default = reported({key: spec.get("default")}).get(key) if supported is not False else None
            fields[key] = {"supported": supported, "default": default}
            mode = spec.get("default_mode")
            if default is None and supported is True and mode in DEFAULT_MODES.get(key, ()):
                fields[key]["default_mode"] = mode
    return fields
