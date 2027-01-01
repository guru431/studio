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
        self.version, self.assets = core.static_directory(directory, mimetypes.guess_type)

    async def check_config(self):
        # Каталог уже прочитан при создании; после обмена директорий нужны прежние байты снимка.
        return

    async def get_response(self, path, scope):
        return core.static_response(self.assets, path, scope)
