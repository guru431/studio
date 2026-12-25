"""Разбор вывода медиаутилит."""
import re


def worker_lines(data):
    lines = re.split(rb"[\r\n]+", data)
    tail = lines.pop()[-6000:]
    return [line for line in lines if line], tail


def worker_line(line):
    return re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", line.decode("utf-8", "replace"))


def youtube_login(line):
    return bool(re.search(r"^ERROR: \[youtube(?::tab)?\][^\r\n]*Sign in to confirm you[’']re not a bot", line, re.I | re.M))


def extraction_error(line):
    return "Unable to extract" in line or "Unsupported URL" in line


def worker_output(line, paths, secrets, event, used):
    for path in paths:
        line = line.replace(path + "/", "")
    for secret in secrets:
        line = line.replace(secret, "***")
    line = line[:3000]
    out = {}
    if "larger than max-filesize" in line:
        out["reason"] = "quota"
    if event:
        return out
    if youtube_login(line):
        out["youtube_login"] = True
    if "HTTP Error 403" in line or "HTTP Error 429" in line:
        out["download_error"] = "blocked"
    if extraction_error(line):
        out["download_error"] = "extractor"
    if "No space left on device" in line or "Disk quota exceeded" in line:
        out["reason"] = "space"
    if used < 1024*1024:
        out["data"] = (line+"\n").encode()[:1024*1024-used].decode("utf-8", "ignore").encode()
    if "Команда: " in line or "[DRY-RUN]" in line:
        out["command"] = line.split("Команда: ", 1)[-1]
    return out
