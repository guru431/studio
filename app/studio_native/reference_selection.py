"""Разрешённая разметка выделенного фрагмента и блок для повторного разбора Markdown."""
import html
import re


TAGS = set('div span p br hr h1 h2 h3 h4 h5 h6 strong b em i del s u code pre blockquote '
           'ul ol li table thead tbody tfoot tr th td a sub sup'.split())
VOID = {'br', 'hr'}
DROP = {'script', 'style', 'iframe', 'object', 'svg', 'math', 'template', 'button', 'form'}
CLASSES = re.compile(r'(?:hljs(?:-[\w-]+)?|language-[\w+#-]+|class_|function_|language_|chat-export-plain)\Z')


class Selection:
    @staticmethod
    def tags():
        return TAGS.copy()

    def __init__(self):
        self.parts = []
        self.stack = []
        self.blocked = []
        self.has_text = False
        self.nodes = 0

    def start(self, tag, attrs):
        self.nodes += 1
        if self.nodes > 20000 or len(self.stack) + len(self.blocked) > 128:
            raise ValueError("large")
        if tag in DROP:
            self.blocked.append(tag)
        if self.blocked or tag not in TAGS:
            return
        safe = {}
        for key, value in attrs:
            if value is None:
                continue
            if key == 'href' and tag == 'a' and re.match(r'^(?:https?://|mailto:)', value, re.I):
                safe[key] = value
            elif key in {'title', 'alt'}:
                safe[key] = value
            elif key == 'class':
                safe[key] = ' '.join(c for c in value.split() if CLASSES.fullmatch(c))
            elif key == 'align' and tag in {'th', 'td', 'p', 'div'} and value in {'left', 'center', 'right'}:
                safe[key] = value
            elif ((key == 'start' and tag == 'ol') or (key == 'value' and tag == 'li')
                  or (key in {'colspan', 'rowspan'} and tag in {'th', 'td'})) and re.fullmatch(r'-?\d{1,6}', value):
                safe[key] = value
        self.parts.append('<' + tag + ''.join(f' {key}="{html.escape(value, quote=True)}"'
                                             for key, value in safe.items()) + '>')
        if tag not in VOID:
            self.stack.append(tag)

    def end(self, tag):
        if self.blocked:
            if tag in self.blocked:
                while self.blocked.pop() != tag:
                    pass
            return
        if tag in self.stack:
            while self.stack:
                current = self.stack.pop()
                self.parts.append('</' + current + '>')
                if current == tag:
                    break

    def data(self, data):
        if not self.blocked:
            self.has_text |= bool(data.strip())
            # Keep blank lines in pre-wrap user messages through md2pdf's second Markdown pass;
            # a CR (also from &#13;) ends a line there as well.
            self.parts.append(html.escape(re.sub(r'\r\n?', '\n', data)).replace('\n', '&#10;'))

    def finish(self):
        if not self.has_text:
            raise ValueError("empty")
        return ''.join(self.parts) + ''.join('</' + tag + '>' for tag in reversed(self.stack))


def html_block(body: str) -> str:
    # md2pdf parses this file again as CommonMark with raw HTML: the <div> block ends at the first
    # blank line, and the rest would become Markdown again (images fetched, code re-formatted).
    # Newlines inside <pre> become character references; blank lines elsewhere are insignificant.
    # markdown-it ends a line at CR as well (`&#13;` in model text arrives here as a raw CR) and
    # turns NUL into U+FFFD: normalise the same way first, or the block check below refuses.
    body = re.sub(r'\r\n?', '\n', body).replace('\0', '�')
    body = re.sub(r'<pre\b.*?</pre>', lambda match: match[0].replace('\n', '&#10;'), body, flags=re.S)
    body = re.sub(r'\n\s*\n', '\n', body)
    return '<div>\n' + body + '</div>\n'
