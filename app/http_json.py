"""UTF-8 для JSON-ответов Studio с теми же ограничениями, что у Starlette."""
from fastapi.responses import JSONResponse as BaseJSONResponse

from studio_native import core


class JSONResponse(BaseJSONResponse):
    def render(self, content) -> bytes:
        return core.json_bytes(content, ensure_ascii=False, compact=True, allow_nan=False)
