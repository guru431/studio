"""Text files delivered by a chat answer, including standalone HTML and SVG from older model prompts."""
import re

from markdown_it import MarkdownIt

from media import WEB_PREVIEW_MAX
from studio_native import core


MAX_FILES = 16
PARSER = MarkdownIt("commonmark").disable(["emphasis", "balance_pairs", "fragments_join"])
WEB_FILENAME = re.compile(r"\.(?:html?|svg)(?=$|[)\s`])", re.IGNORECASE)


def collect(answer, requested=""):
    """Only completed, named file blocks or complete web documents are materialized. Ordinary snippets stay in chat."""
    files = core.answer_files(answer, requested, MAX_FILES, WEB_PREVIEW_MAX, PARSER)
    return [(name, "text/plain", data) for name, data in files]
