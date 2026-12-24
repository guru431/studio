"""Sampling parameters that a chat can override on API and MCP models."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from studio_native import core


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
    return core.reported_params(raw)


def catalogue(raw):
    return core.sampling_catalog(raw)
