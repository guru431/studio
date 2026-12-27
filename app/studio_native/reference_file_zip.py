"""Архив выбранных файлов без сжатия, с учётом заголовков и центрального каталога."""
import io
import zipfile

from .reference_disk_archive import zip_time


class StoredZip:
    def __init__(self, maximum):
        self.maximum = maximum
        self.output = io.BytesIO()
        self.archive = zipfile.ZipFile(self.output, "w")

    def add(self, name, data, created):
        if self.archive.fp is None:
            raise ValueError("closed")
        if self.output.tell() + len(data) > self.maximum:
            raise OverflowError("size")
        time, date = zip_time(created, None)
        stamp = (1980 + (date >> 9), (date >> 5) & 15, date & 31, time >> 11, (time >> 5) & 63, (time & 31) * 2)
        info = zipfile.ZipInfo(name, stamp)
        info.external_attr = (0o40775 << 16 | 0x10) if name.endswith("/") else 0o600 << 16
        self.archive.writestr(info, data)

    def finish(self):
        self.archive.close()
        if self.output.tell() > self.maximum:
            raise OverflowError("size")
        return self.output.getvalue()
