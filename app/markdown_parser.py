"""CommonMark для экспорта. Объединение соседних текстовых токенов за один проход."""
from markdown_it import MarkdownIt


def _join_fragments(state):
    level = 0
    result = []
    parts = []
    for token in state.tokens:
        if token.nesting < 0:
            level -= 1
        token.level = level
        if token.nesting > 0:
            level += 1
        if token.type == "text":
            if not parts:
                result.append(token)
            parts.append(token.content)
        else:
            if parts:
                result[-1].content = "".join(parts)
                parts.clear()
            result.append(token)
    if parts:
        result[-1].content = "".join(parts)
    state.tokens[:] = result


def parser(**options):
    instance = MarkdownIt("commonmark", options)
    instance.inline.ruler2.at("fragments_join", _join_fragments)
    return instance
