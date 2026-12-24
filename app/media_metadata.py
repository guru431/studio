"""Read yt-dlp metadata through the Media broker and publish only the fields used in the dialog."""
import json
from pathlib import Path
import subprocess
import sys


def summary(data):
    automatic = data.get("automatic_captions") or {}
    return {"title": data.get("title"), "channel": data.get("channel") or data.get("uploader"),
            "duration": data.get("duration"), "subtitles": sorted(k for k in data.get("subtitles") or {} if k != "live_chat"),
            "automatic": sorted(automatic), "translated": sorted(k for k, formats in automatic.items()
                if any("tlang=" in str(f.get("url", "")) for f in formats if isinstance(f, dict))),
            "quality": sorted({f["height"] for f in data.get("formats") or []
                               if isinstance(f, dict) and type(f.get("height")) is int and f["height"] > 0})}


if __name__ == "__main__":
    try:
        binary, proxy, target = sys.argv[1:]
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
    except Exception:
        sys.exit(1)
