"""Explicit text file labels used by local models. No filesystem operations."""

import re


FILENAME = re.compile(r'[^<>:"/\\|?*\x00-\x1f\x7f-\x9f]{1,160}\.[a-z0-9]{1,16}', re.I)
BINARY = {".pdf", ".docx", ".xlsx", ".pptx", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".mp3", ".mp4", ".zip"}
TAGS = {"file", "block", "studio", "studio-block", "studio:block", "studio:file"}
ATTRIBUTE = re.compile(r"""\s+([a-z]+)=(?:"([^"<>]*)"|'([^'<>]*)'|([^\s'"<>]+))""")


def safe_name(name):
    return bool(
        not name.startswith(".")
        and FILENAME.fullmatch(name)
        and name[name.rfind(".") :].lower() not in BINARY
    )


def requested_name(name, requested):
    return (
        safe_name(name)
        and re.search(r"(?<![\w./\\-])" + re.escape(name) + r"(?![\w-]|\.\w)", requested) is not None
    )


def leading_filename(language, line, requested):
    language = language.lower()
    extensions = {"md", "markdown"} if language in ("md", "markdown") else {language}
    if line.rpartition(".")[2].lower() in extensions and requested_name(line, requested):
        return line


def _attribute_name(attrs):
    name = None
    while attrs:
        match = ATTRIBUTE.match(attrs)
        if not match:
            return None
        key, *values = match.groups()
        if key in ("name", "file", "filename"):
            if name is not None:
                return None
            name = next(v for v in values if v is not None)
        elif key not in ("format", "lang", "mode"):
            return None
        attrs = attrs[match.end() :]
    return name


def alternate_fence(info, requested):
    label, _, rest = info.partition(" ")
    if rest.startswith("— ") and not requested_name(rest, requested):
        return leading_filename(label, rest[2:].strip(), requested)
    if label in TAGS and rest:
        name = _attribute_name(" " + rest)
    else:
        language, sep, name = info.partition(":")
        if not sep or not re.fullmatch(r"[a-zA-Z0-9_+-]+", language):
            return None
    return name if name and requested_name(name, requested) else None


def wrapped_files(answer, requested, maximum, byte_limit):
    """Recognize a whole response made of requested, closed wrappers. Payloads stay literal."""
    prefix = answer.lstrip()
    if not prefix.startswith("<"):
        return None
    first = re.match(r"<([\w.:-]+)(?=[\s>])", prefix)
    if not first or first[1] not in TAGS and not safe_name(first[1]):
        return None
    files, seen = [], set()
    lines = iter(answer.splitlines(keepends=True))
    for line in lines:
        if not line.strip():
            continue
        opening = re.fullmatch(r"<([\w.:-]+)([^<>]*)>", line.strip())
        if not opening or len(files) >= maximum:
            return []
        tag, attrs = opening.groups()
        name = _attribute_name(attrs.rstrip()) if tag in TAGS else tag if not attrs else None
        if not name or not requested_name(name, requested) or name.casefold() in seen:
            return []
        closing = "</" + tag + ">"
        body = []
        for line in lines:
            if line.strip() == closing:
                break
            body.append(line)
        else:
            return []
        data = "".join(body).encode("utf-8")
        if not data.strip() or len(data) > byte_limit:
            return []
        seen.add(name.casefold())
        files.append((name, data))
    return files
