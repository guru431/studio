"""Read yt-dlp metadata through the Media broker and publish only the fields used in the dialog."""
import json
from pathlib import Path
import subprocess

from studio_native import core


def summary(data):
    if not isinstance(data, dict):
        raise ValueError()
    return core.media_metadata(data)


def run(binary, proxy, target):
    with Path("source.url").open("rb") as source, subprocess.Popen(
            [binary, "--ignore-config", "--no-cache-dir", "--no-playlist", "--proxy", proxy,
             "--batch-file", "-", "--skip-download", "-J"], stdin=source, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL) as proc:
        raw = proc.stdout.read((16 << 20) + 1)
        if len(raw) > 16 << 20:
            proc.kill()
            raise ValueError()
        if proc.wait():
            raise ValueError()
    Path(target).write_text(json.dumps(summary(json.loads(raw))), encoding="utf-8")
