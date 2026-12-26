"""Ephemeral, session-bound HTML previews. No file content or paths are written to disk.

The fragment may load libraries from the CDN hosts below. Studio serves its own lucide and image scripts when needed,
and includes project image data in the document itself."""
import secrets
from collections.abc import Sequence
from html.parser import HTMLParser

import clock
from studio_native import core

TTL = 300
MAX_BYTES = 10 * 1024 * 1024
MAX_IMAGE_BYTES = 20 * 1024 * 1024  # decoded total of the images referenced by one HTML document
MAX_IMAGES = 24
MAX_IMAGE_REFERENCES = 128  # includes different URLs for the same file
MAX_IMAGE_TAGS = 2048
IMAGE_SUFFIXES = ('.png', '.jpg', '.jpeg', '.webp', '.gif')
# One preview per user, as with the project PDF cache; token is only a lookup key.
VIEWS: dict[int, tuple] = {}
CDNS = ('https://cdnjs.cloudflare.com https://cdn.jsdelivr.net https://esm.sh '
        'https://unpkg.com https://persistent.oaistatic.com/plugins/visualize/')
FONTS = 'https://fonts.googleapis.com https://fonts.gstatic.com https://fonts.bunny.net'
LUCIDE = '/static/vendor/lucide.min.js'
IMAGE_SCRIPT = '/static/js/code-visualization-images.js'


# 'self' allows the Studio static scripts in the sandboxed frame.
def frame_policy(external=False):
    return core.preview_policy(external, CDNS, FONTS)


def forget(user_id: int, session: str) -> None:
    kept = VIEWS.get(user_id)
    if kept and kept[1] == session:
        del VIEWS[user_id]


def expire() -> None:
    now = clock.NOW()
    for user_id, kept in list(VIEWS.items()):
        if kept[-1] <= now:
            del VIEWS[user_id]


def keep(user_id: int, session: str, aid: int, pid: str, text: str, source: str | None = '', *, external=False) -> str:
    expire()
    token = secrets.token_hex(16)
    VIEWS[user_id] = (token, session, aid, pid, text, source, external, clock.NOW() + TTL)
    return token


class _ImageReferences(HTMLParser):
    # These elements contain text when scripts are enabled in the preview, including on older Python versions.
    CDATA_CONTENT_ELEMENTS = frozenset(HTMLParser.CDATA_CONTENT_ELEMENTS) | {
        'textarea', 'title', 'noscript', 'xmp', 'iframe', 'noembed', 'noframes',
    }

    def __init__(self, directory: str, path_max: int):
        super().__init__()
        self.references = core.ImageReferences(directory, path_max, MAX_IMAGES, MAX_IMAGE_REFERENCES, IMAGE_SUFFIXES)
        self.tags: list[tuple[int, int, int, str]] = []

    def handle_starttag(self, tag, attrs):
        if tag not in ("img", "a") or len(self.tags) >= MAX_IMAGE_TAGS:
            return
        original = self.get_starttag_text()
        replacement = self.references.rewrite(tag, attrs, original)
        if replacement is None:
            return
        self.tags.append((*self.getpos(), len(original), replacement))


def relative_images(fragment: str, source: str, project_dir: str, path_max: int) -> tuple[str, dict[str, list[str]]]:
    """Only paths below the bridge's project root, using the HTML's directory as the base."""
    directory = core.preview_directory(source, project_dir)
    if directory is None:
        return fragment, {}
    parser = _ImageReferences(directory, path_max)
    parser.feed(fragment)
    parser.close()
    return core.preview_fragment(fragment, parser.tags), parser.references.mapping()


def document(fragment: str, images: Sequence[tuple[list[str], str]] = ()) -> str:
    # The same font/color variables used by Codex fragments; all styles stay in the frame.
    header = '''<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="referrer" content="no-referrer"><title>Визуализация</title>
<style>:root{color-scheme:light dark;--color-background-primary:light-dark(#fff,#202020);
--color-background-secondary:light-dark(#f4f4f4,#292929);--color-background-tertiary:light-dark(#eee,#333);
--color-text-primary:light-dark(#202020,#eee);--color-text-secondary:light-dark(#666,#aaa);
--color-text-tertiary:light-dark(#888,#888);--color-border-primary:light-dark(#ccc,#555);
--color-border-secondary:light-dark(#ddd,#444);--color-border-tertiary:light-dark(#eee,#333);
--font-sans:system-ui,sans-serif;--font-mono:ui-monospace,monospace;
--border-radius-md:8px;--border-radius-lg:12px;--border-radius-xl:16px}
*{box-sizing:border-box}body{margin:0;padding:12px;font:14px var(--font-sans);
color:var(--color-text-primary);background:var(--color-background-primary)}
button,input,select,textarea{font:inherit}svg{max-width:100%}</style>
</head><body>'''
    return core.preview_document(header, fragment, images, LUCIDE, IMAGE_SCRIPT)
