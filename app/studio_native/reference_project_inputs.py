"""Загрузка фото из формы и загрузки проекта, встроенные изображения, проверка версии пакета моста."""
import json

from .reference_multipart import photo_fields
from .reference_version_data import agent_zip_release, android_manifest


def photo_form(raw, content_type, with_mask, max_upload, decode, error, missing, brush):
    extra = {} if with_mask else None
    try:
        fields, image = decode(raw, content_type, extra_files=extra, max_upload=max_upload)
    except error as e:
        if str(e) != missing:
            raise
        extra = {} if with_mask else None
        try:
            fields, source = decode(raw, content_type, extra_files=extra, file_fields=("source_media_id",))
        except error:
            if extra and "mask" in extra:
                raise error(brush, 422) from None
            raise e from None                   # ни файла, ни фото истории
        image = None
    else:
        source = None
    try:
        return photo_fields(fields, source), image, (extra or {}).get("mask")
    except ValueError as exc:
        raise error(str(exc)) from None


def preview_web_kind(path):
    if path.lower().endswith((".html", ".htm")):
        return "html"
    if path.lower().endswith(".svg"):
        return "svg"


def preview_raster(mime, data):
    return '<img alt="Визуализация" style="max-width:100%;height:auto" src="data:' + mime + ';base64,' + data["data"] + '">'


class PreviewImages:
    def __init__(self, total, single):
        self.remaining = total
        self.single = single
        self.items = []

    @property
    def limit(self):
        return min(self.single, self.remaining)

    def append(self, urls, data, mime, size):
        if not 0 <= size <= self.limit:
            raise ValueError("size")
        self.remaining -= size
        self.items.append((urls, f'data:{mime};base64,{data["data"]}'))
        return self.remaining > 0


def package_info(archive, digest, size):
    prefix = 'studio-agent/' if 'studio-agent/studio_agent/__init__.py' in archive.namelist() else ''
    info = archive.getinfo(prefix + 'studio_agent/__init__.py')
    if info.file_size > 4096:
        raise ValueError("version")
    return agent_zip_release(archive.read(info), digest, size)


def package_manifest(text, size):
    data = json.loads(text)
    if android_manifest(data, size):
        return data
