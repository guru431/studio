"""Streaming unpacker run inside the media sandbox. Never use member-provided extraction helpers."""
from pathlib import Path
import shutil
import subprocess
import tarfile
import zipfile

from studio_native import core


def unpack(source, destination, *, max_files, budget, reserve):
    core.worker_unpack(source, destination, (max_files, budget, reserve),
                       (zipfile.ZipFile, tarfile.open, subprocess, shutil.disk_usage))


def run(source, destination, max_files, budget, reserve):
    unpack(Path(source), Path(destination), max_files=int(max_files), budget=int(budget), reserve=int(reserve))
