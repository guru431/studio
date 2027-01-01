"""Keep a bounded set of exact excerpts alongside an in-place chat summary."""

from studio_native import core


# Only copy data present in the selected model input. Store complete entries within the existing budget.
retain = core.chat_retain_excerpts
