"""Keep a bounded set of exact excerpts alongside an in-place chat summary."""

from studio_native import core


def retain(summary, seed, turns, limit, documents, opening=""):
    """Only copy data present in the selected model input. Store complete entries within the existing budget."""
    return core.retain(summary, seed, turns, limit, documents, opening)
