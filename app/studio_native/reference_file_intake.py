"""Пакеты установщиков, изображение истории и проба моделей Studio CLI."""
import hashlib
import io
import zipfile

from .reference_binary import base64_text
from .reference_bounded_body import picture_encoded, picture_history
from .reference_cli import cli_probe
from .reference_project_inputs import package_info


def history_picture_file(file, limit, error):
    with file.open("rb") as source:
        if file.stat().st_size <= limit:
            data = source.read(limit + 1)
            if len(data) <= limit:
                return data
    raise error(f"фото должно быть непустым и не больше {limit // (1024 * 1024)} МиБ", 413)


def history_picture_fit(raw, maximum, history, module, transpose):
    try:
        with module.open(io.BytesIO(raw)) as picture:
            image = picture_history(picture, maximum, history, transpose)
            if image is None:
                return raw
    except (OSError, ValueError, module.DecompressionBombError):
        return raw
    return picture_encoded(image, "PNG", {"compress_level": 1})


def desktop_package_info(path, size):
    with path.open("rb") as source:
        data = source.read(size + 1)
    if len(data) != size:
        raise ValueError("size")
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        return package_info(archive, hashlib.sha256(data).hexdigest(), size)


def desktop_package(path, limit, read, bad_zip):
    try:
        stat = path.stat()
        if not 0 < stat.st_size <= limit:
            return None
        return read(path, stat.st_mtime_ns, stat.st_size).copy()
    except (OSError, ValueError, KeyError, bad_zip):
        return None


def android_package(apk, read):
    try:
        path = apk.resolve(strict=True)
        stat = path.stat()
        manifest = read(path, stat.st_mtime_ns, path.with_suffix(".json").stat().st_mtime_ns, stat.st_size)
    except (OSError, ValueError, TypeError, RuntimeError):
        return None
    return (path, manifest) if manifest else None


def cli_probe_body(kind, model):
    encoded = None
    if kind == "vision":
        from PIL import Image
        image = io.BytesIO()
        Image.new("RGB", (64, 64), "blue").save(image, format="PNG")
        encoded = base64_text(image.getvalue())
    return cli_probe(kind, model, encoded)
