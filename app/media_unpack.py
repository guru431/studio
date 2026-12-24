"""Streaming unpacker run inside the media sandbox. Never use member-provided extraction helpers."""
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import zipfile


def unpack(source, destination, *, max_files, budget, reserve):
    seen = set()

    def write(name, size, directory, opener):
        nonlocal budget
        name = name.replace("\\", "/").removeprefix("./").rstrip("/")
        parts = name.split("/")
        if directory and name in (".", ""):
            return
        if (len(parts) > 20 or len(name) > 480 or len(seen) >= max_files or name.casefold() in seen
                or any(not p or p.startswith(".") or p.endswith((" ", ".")) or re.search(r'[\x00-\x1f:*?"<>|]', p)
                       for p in parts) or size < 0 or size > budget):
            raise ValueError()
        seen.add(name.casefold())
        if directory:
            return
        if name.endswith((".part", ".tmp", ".ytdl", ".part-frag")):
            raise ValueError()
        target = destination.joinpath(*parts)
        if not target.resolve().is_relative_to(destination.resolve()):
            raise ValueError()
        target.parent.mkdir(parents=True, exist_ok=True)
        budget -= size
        remaining = size
        with opener() as src, target.open("xb") as out:
            while chunk := src.read(min(remaining+1, 1 << 20)):
                if len(chunk) > remaining or shutil.disk_usage(destination).free < reserve + len(chunk):
                    raise ValueError()
                out.write(chunk)
                remaining -= len(chunk)
        if remaining:
            raise ValueError()

    def streamed(stream):
        with tarfile.open(fileobj=stream, mode="r|*") as archive:
            for entry in archive:
                if not entry.isfile() and not entry.isdir():
                    raise ValueError()
                write(entry.name, entry.size, entry.isdir(), lambda: archive.extractfile(entry))

    if source.suffix.lower() == ".zip":
        with zipfile.ZipFile(source) as archive:
            for item in archive.infolist():
                if stat.S_IFMT(item.external_attr >> 16) not in (0, stat.S_IFREG, stat.S_IFDIR):
                    raise ValueError()
                write(item.filename, item.file_size, item.is_dir(), lambda: archive.open(item))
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


if __name__ == "__main__":
    try:
        unpack(Path(sys.argv[1]), Path(sys.argv[2]), max_files=int(sys.argv[3]), budget=int(sys.argv[4]),
               reserve=int(sys.argv[5]))
    except Exception:
        sys.exit(1)
