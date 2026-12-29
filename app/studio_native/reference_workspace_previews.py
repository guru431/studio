"""Ответы API файлов рабочего места, размеры и коды отказов."""
import io

from .reference_agent_files import project_image_payload, project_pdf_text, project_preview_text
from .reference_project_delivery import project_upload_options, project_verified_image
from .reference_remote_files import bridge_bytes


def workspace_read_text(data, maximum, too_large, _refuse, odd):
    try:
        return project_preview_text(data, maximum, False)
    except ValueError:
        raise _refuse(502, "bridge", odd) from None
    except OverflowError:
        raise _refuse(413, "too_large", too_large) from None


def workspace_raw(data, limit, words, _refuse, odd):
    try:
        return bridge_bytes(data, limit)
    except OverflowError:
        raise _refuse(413, "too_large", words) from None
    except ValueError:
        raise _refuse(502, "bridge", odd) from None


def workspace_picture(data, inline, limit, _refuse, odd):
    try:
        return project_image_payload(data, inline, limit)
    except OverflowError:
        raise _refuse(413, 'too_large', 'Изображение больше 10 МиБ') from None
    except ValueError:
        raise _refuse(502, 'bridge', odd) from None


def workspace_image(raw, max_bytes, Image, _refuse):
    try:
        mime = project_verified_image(raw, max_bytes, Image.open, io.BytesIO)
        if mime is None:
            raise _refuse(415, 'not_image', 'Формат изображения не поддерживается')
    except OverflowError as error:
        if str(error) == 'bytes':
            raise _refuse(413, 'too_large', 'Изображение больше 10 МиБ') from None
        raise _refuse(413, 'too_large', 'Изображение больше 16 мегапикселей') from None
    except (Image.DecompressionBombError, Image.DecompressionBombWarning):
        # больше MAX_IMAGE_PIXELS Pillow, то есть и 16 Мп; предупреждение — ошибка, если фильтр
        # catch_warnings копии image_upload остался на процесс от перекрывшихся потоков
        raise _refuse(413, 'too_large', 'Изображение больше 16 мегапикселей') from None
    except (OSError, ValueError, SyntaxError):
        raise _refuse(415, 'not_image', 'Изображение не читается') from None
    return raw, mime


def workspace_upload(request, aid, raw, require_capability, own_agent, _refuse, messages):
    words, invalid = messages
    if raw is None:
        raise _refuse(413, "too_large", words)
    if "x-studio-transfer" in request.headers:
        require_capability(aid, "file_upload_parts")
    try:
        options = project_upload_options(request.headers, len(raw))
    except ValueError:
        raise _refuse(422, "invalid", invalid) from None
    if "transfer" in options and own_agent(request, aid)["user_id"] != request.state.user.id:
        raise _refuse(422, "invalid", invalid)
    return options


def workspace_pdf_mime(header, _refuse, invalid):
    mime = header.partition(";")[0].strip().lower()
    if mime not in ("text/plain", "text/markdown"):
        raise _refuse(415, "invalid", invalid)
    return mime == "text/markdown"


def workspace_pdf_source(raw, _refuse, too_large, invalid):
    if raw is None:
        raise _refuse(413, "too_large", too_large)
    try:
        text = project_pdf_text(raw)
    except ValueError as exc:
        if str(exc) == "empty":
            raise _refuse(422, "empty", "Нет текста для экспорта в PDF") from None
        raise _refuse(422, "invalid", invalid) from None
    return text
