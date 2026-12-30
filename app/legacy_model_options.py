"""Compatibility data for the 92 → 93 migration of configured connections.

The application does not apply these presets to new connections.
"""
from db_migrations import MODEL_OPTIONS_BACKFILL as BACKFILL
from studio_native import core

SLOT, NATIVE, NAMED_WAV = core.legacy_model_options()
