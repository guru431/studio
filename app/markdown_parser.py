"""CommonMark для экспорта. Объединение соседних текстовых токенов за один проход."""
from markdown_it import MarkdownIt
from studio_native import core


_join_fragments = core.markdown_join
parser = core.markdown_parser
