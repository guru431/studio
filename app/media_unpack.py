"""Streaming unpacker run inside the media sandbox. Never use member-provided extraction helpers."""
from pathlib import Path
import shutil
import subprocess
import tarfile
import zipfile

from studio_native import core


def unpack(source, destination, *, max_files, budget, reserve):
    limits = max_files, budget, reserve

    def streamed(stream):
        with tarfile.open(fileobj=stream, mode="r|*") as archive:
            core.media_extract(archive, False, destination, limits, shutil.disk_usage)

    if source.suffix.lower() == ".zip":
        with zipfile.ZipFile(source) as archive:
            core.media_extract(archive, True, destination, limits, shutil.disk_usage)
    elif source.suffix.lower() == ".7z":
        with subprocess.Popen(["/usr/bin/bsdtar", "-cf", "-", "--format=pax", "@" + str(source)],
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
            try:
                streamed(proc.stdout)
                while proc.stdout.read(65536):
                    pass
                if proc.wait():
                    raise ValueError()
            finally:
                if proc.poll() is None:
                    proc.kill()
    else:
        with source.open("rb") as stream:
            streamed(stream)


def run(source, destination, max_files, budget, reserve):
    unpack(Path(source), Path(destination), max_files=int(max_files), budget=int(budget), reserve=int(reserve))
