"""A formatting-only HTML allowlist for an owner's selected chat fragment."""
from html.parser import HTMLParser

from fastapi import HTTPException

from studio_native import core

TAGS = core.Selection.tags()

# Print on a light page, with the same hierarchy, spacing and syntax colours as chat Markdown.
# No user CSS, fonts, images or other resources reach the converter.
CSS = """
.chat-export { font-family: Arial, sans-serif; font-size: 11pt; line-height: 1.5; color: #202124; overflow-wrap: anywhere; }
.chat-export p, .chat-export ul, .chat-export ol, .chat-export blockquote, .chat-export table, .chat-export pre { margin: 0 0 .75em; }
.chat-export h1, .chat-export h2, .chat-export h3, .chat-export h4 { margin: 1em 0 .5em; border: 0; padding: 0; }
.chat-export h1 { font-size: 1.35em; } .chat-export h2 { font-size: 1.2em; }
.chat-export h3, .chat-export h4 { font-size: 1.05em; }
.chat-export ul, .chat-export ol { padding-left: 1.4em; } .chat-export li { margin: .2em 0; }
.chat-export blockquote { padding-left: 12px; border-left: 3px solid #b8bcc3; color: #555b65; }
.chat-export a { color: inherit; text-decoration: underline; }
.chat-export code { font-family: Consolas, 'Courier New', monospace; font-size: .9em; background: #f1f3f5; }
.chat-export pre { padding: 12px 14px; background: #f1f3f5; white-space: pre-wrap; overflow-wrap: anywhere; }
.chat-export pre code { padding: 0; background: none; font-size: 10pt; }
.chat-export table { border-collapse: collapse; width: 100%; }
.chat-export th, .chat-export td { border: 1px solid #b8bcc3; padding: 6px 10px; }
.chat-export th { background: #f1f3f5; }
.chat-export [align="left"] { text-align: left; } .chat-export [align="center"] { text-align: center; }
.chat-export [align="right"] { text-align: right; }
.chat-export-plain { white-space: pre-wrap; margin-bottom: .75em; }
.hljs-keyword, .hljs-doctag, .hljs-type, .hljs-template-tag { color: #a32756; }
.hljs-title { color: #7040a0; } .hljs-string, .hljs-regexp { color: #126334; }
.hljs-number, .hljs-literal, .hljs-attr, .hljs-attribute, .hljs-variable, .hljs-meta, .hljs-operator { color: #7e460d; }
.hljs-built_in, .hljs-symbol { color: #775600; } .hljs-comment, .hljs-quote { color: #626a73; }
.hljs-emphasis { font-style: italic; } .hljs-strong { font-weight: bold; }
"""


class SelectionHTML(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.selection = core.Selection()

    def handle_starttag(self, tag, attrs):
        try:
            self.selection.start(tag, attrs)
        except ValueError:
            raise HTTPException(413, {'code': 'selection_large', 'message': 'выделите меньший фрагмент'}) from None

    def handle_endtag(self, tag):
        self.selection.end(tag)

    def handle_data(self, data):
        self.selection.data(data)


def selection_html(fragment: str) -> str:
    parser = SelectionHTML()
    parser.feed(fragment)
    parser.close()
    try:
        body = parser.selection.finish()
    except ValueError:
        raise HTTPException(422, {'code': 'selection_empty', 'message': 'сначала выделите текст в чате'}) from None
    return '<style>' + CSS + '</style><div class="chat-export">' + body + '</div>'
