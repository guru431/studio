"""Переписывание тегов локальных изображений после разбора HTMLParser."""
from html import escape
import posixpath
import re
from urllib.parse import unquote, urlsplit

IMAGE_ATTRIBUTES = {'img': 'src', 'a': 'href'}
CONTROL = re.compile(r'[\x00-\x1f\x7f-\x9f\ud800-\udfff]')


class ImageReferences:
    def __init__(self, directory, path_max, max_images, max_refs, suffixes):
        self.directory, self.path_max = directory, path_max
        self.max_images, self.max_refs, self.suffixes = max_images, max_refs, suffixes
        self.paths = {}
        self.seen = set()

    def rewrite(self, tag, attrs, original):
        attribute = IMAGE_ATTRIBUTES.get(tag)
        if not attribute:
            return
        value = next((v for name, v in attrs if name == attribute), None)
        if not value or not self._add_reference(value):
            return
        # Remove the original URL before the browser preloader can try it. Preserve the other attributes.
        marker = f'data-studio-visualization-{attribute}'
        kept = [(name, v) for name, v in attrs if name not in (attribute, marker)]
        kept.append((marker, value))
        if tag == 'a':
            kept.append(('href', '#'))
        rendered = ''.join(f' {escape(name)}' if v is None else f' {escape(name)}="{escape(v)}"' for name, v in kept)
        ending = '/>' if original.endswith('/>') else '>'
        return f'<{tag}{rendered}{ending}'

    def _add_reference(self, value: str) -> bool:
        if value in self.seen:
            return True
        if len(self.seen) >= self.max_refs or len(value) > self.path_max or CONTROL.search(value):
            return False
        try:
            url = urlsplit(value)
            path = unquote(url.path, errors='strict')
        except ValueError:
            return False
        if (url.scheme or url.netloc or path.startswith('/') or '\\' in path
                or CONTROL.search(path) or not path.lower().endswith(self.suffixes)):
            return False
        path = posixpath.normpath(posixpath.join(self.directory, path))
        if path.startswith('../') or len(path) > self.path_max:
            return False
        if path not in self.paths and len(self.paths) >= self.max_images:
            return False
        self.paths.setdefault(path, []).append(value)
        self.seen.add(value)
        return True

    def mapping(self):
        return self.paths
