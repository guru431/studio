"""Подсчёт кода без комментариев и встроенных ресурсов. Содержимое остаётся на компьютере."""

import codecs
from html.parser import HTMLParser

from .native import core

MARKUP = {".html", ".htm", ".svelte", ".vue", ".astro"}
BLOCK = 128 * 1024
PARSER_BUFFER_MAX = 8 * 1024 * 1024
SourceLimit = core.SourceLimit


class _EmbeddedCode(HTMLParser):
    """HTMLParser пропускает разметку и комментарии, различает текст и содержимое script/style."""

    def __init__(self, scan):
        super().__init__(convert_charrefs=False)
        self.scan = scan

    def handle_starttag(self, tag, attrs):
        self.scan.start(tag, attrs)

    def handle_endtag(self, tag):
        self.scan.end(tag)

    def handle_data(self, data):
        self.scan.data(data.encode("latin-1"))


def count(stream, suffix, deadline, monotonic):
    prefix = stream.read(4096)
    stream.seek(0)
    decoder = None
    if prefix.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        decoder = codecs.getincrementaldecoder("utf-16")()
        prefix = codecs.getincrementaldecoder("utf-16")().decode(prefix).encode("utf-8")
    elif b"\0" in prefix:
        return 0
    elif prefix.startswith(codecs.BOM_UTF8):
        prefix = prefix[len(codecs.BOM_UTF8):]
        stream.seek(len(codecs.BOM_UTF8))
    if core.generated_source(prefix):
        return 0
    markup = suffix in MARKUP
    scan = core.SourceScan(suffix, prefix, markup, PARSER_BUFFER_MAX)
    parser = _EmbeddedCode(scan) if markup else None
    while True:
        if monotonic() >= deadline:
            raise TimeoutError
        raw = stream.read(BLOCK)
        chunk = decoder.decode(raw, final=not raw).encode("utf-8") if decoder else raw
        html = scan.feed(chunk, not raw)
        if html:
            # Latin-1 даёт ровно один символ на байт исходника, включая UTF-8.
            parser.feed(html.decode("latin-1"))
            if len(parser.rawdata) > PARSER_BUFFER_MAX:
                raise SourceLimit("превышен предел разбора разметки")
        if not raw:
            break
    if parser is not None:
        parser.close()
    return scan.finish()
