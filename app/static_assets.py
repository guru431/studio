"""Неизменяемый снимок версии: обмен каталогов при выкладке не меняет старые ответы."""
import mimetypes
from pathlib import Path

from starlette.exceptions import HTTPException
from starlette.responses import Response
from starlette.staticfiles import StaticFiles
from studio_native import core


def module_preloads(assets: dict) -> dict[str, list[str]]:
    """Only static dependencies from this snapshot. Lazy tools stay lazy."""
    sections = ('chat', 'photo', 'video', 'speech', 'transcribe', 'ocr', 'translate', 'cleaner', 'owui',
                'code', 'code-chat', 'search', 'settings', 'admin')
    return core.snapshot_preloads(assets, sections)


class Snapshot(StaticFiles):
    def __init__(self, directory: Path):
        super().__init__(directory=directory)
        root = directory.resolve()
        entries = ((path.relative_to(directory).as_posix(), path.read_bytes())
                   for path in sorted(directory.rglob('*')) if path.is_file() and path.resolve().is_relative_to(root))
        self.version, self.assets = core.static_snapshot(entries, mimetypes.guess_type)

    async def check_config(self):
        # Каталог уже прочитан при создании; после обмена директорий нужны прежние байты снимка.
        return

    async def get_response(self, path, scope):
        try:
            status, body, mime, headers = core.static_reply(self.assets, path, scope)
        except ValueError as exc:
            raise HTTPException(status_code=exc.args[0]) from None
        return Response(body, status_code=status, media_type=mime, headers=headers)
