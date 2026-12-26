"""Неизменяемый снимок версии: обмен каталогов при выкладке не меняет старые ответы."""
import mimetypes
from functools import cache
from pathlib import Path

from starlette.exceptions import HTTPException
from starlette.responses import Response
from starlette.staticfiles import StaticFiles
from studio_native import core


def module_preloads(directory: Path) -> dict[str, list[str]]:
    """Static dependencies only; lazy tools stay lazy. Paths use the versioned import-map base."""
    root = directory.resolve()

    @cache
    def dependencies(path):
        path = path.resolve()
        if not path.is_relative_to(root) or not path.is_file():
            raise ValueError('Invalid local module dependency')
        targets = core.static_targets(path.read_text(encoding='utf-8'))
        children = [(root if absolute else path.parent) / target for absolute, target in targets]
        return path.relative_to(root).as_posix(), children

    sections = ('chat', 'photo', 'video', 'speech', 'transcribe', 'ocr', 'translate', 'cleaner', 'owui',
                'code', 'code-chat', 'search', 'settings', 'admin')
    result = core.module_graph(root / 'js', dependencies, sections)
    result['markdown'] = ['vendor/marked.min.js', 'vendor/purify.min.js', 'vendor/highlight.min.js']
    return result


class Snapshot(StaticFiles):
    def __init__(self, directory: Path):
        super().__init__(directory=directory)
        self.assets = {}
        root = directory.resolve()
        for path in directory.rglob('*'):
            if path.is_file() and path.resolve().is_relative_to(root):
                raw = path.read_bytes()
                mime = 'text/javascript' if path.suffix in ('.js', '.mjs') else mimetypes.guess_type(path)[0]
                self.assets[path.relative_to(directory).as_posix()] = core.static_entry(raw, mime)

    async def check_config(self):
        # Каталог уже прочитан при создании; после обмена директорий нужны прежние байты снимка.
        return

    async def get_response(self, path, scope):
        try:
            status, body, mime, headers = core.static_reply(self.assets, path, scope)
        except ValueError as exc:
            raise HTTPException(status_code=exc.args[0]) from None
        return Response(body, status_code=status, media_type=mime, headers=headers)
