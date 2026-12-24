"""CommonMark для экспорта. Объединение соседних текстовых токенов за один проход."""
from markdown_it import MarkdownIt
from studio_native import core


def _join_fragments(state):
    core.join_fragments(state.tokens)


def parser(**options):
    instance = MarkdownIt("commonmark", options)
    instance.inline.ruler2.at("fragments_join", _join_fragments)
    return instance
