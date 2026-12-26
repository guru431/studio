"""Выдача событий моста, повторных квитанций и временных HTML-документов."""
import json
from pathlib import PurePosixPath, PureWindowsPath
import posixpath
import re

from .reference_project_files import unsent_messages


def receipt_response(op, data):
    if op == "turn":
        turn_id = data.get("turn")
        return {"repeat": "turn", "turn": turn_id if isinstance(turn_id, str) else None}
    return {**data, "repeat": "steer"}


def without_overlay(data):
    result = {k: v for k, v in data.items() if k != "overlay"}
    if isinstance(settings := result.get("settings"), dict):
        result["settings"] = {k: v for k, v in settings.items() if k != "overlay"}
    return result


def bridge_sse(event, data):
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=True, allow_nan=False)}\n\n"


def bridge_event_line(event, user_id, shared):
    k = event["k"]
    try:
        data = {name: value for name, value in event.items() if name != "k"}
        if k == "done" and "unsent" in data:
            data["unsent"] = unsent_messages(data["unsent"], user_id)
        if shared and k in ("settings", "snapshot"):
            data = without_overlay(data)
        return bridge_sse(k, data)
    except (ValueError, RecursionError):
        return bridge_sse("done", {}) if k == "done" else None


def preview_directory(source, project_dir):
    source = source.replace('\\', '/')
    if source.startswith('/') or re.match(r'^[A-Za-z]:', source):
        root = project_dir.replace('\\', '/')
        flavor = PureWindowsPath if root.startswith('//') or re.match(r'^[A-Za-z]:', root) else PurePosixPath
        if not flavor(root).is_absolute():
            return None
        try:
            source = flavor(source).relative_to(flavor(root)).as_posix()
        except ValueError:
            return None
    if any(part in ('', '.', '..') for part in source.split('/')):
        return None
    return posixpath.dirname(source)


def preview_fragment(fragment, tags):
    chunks = []
    previous = line_start = 0
    line = 1
    for row, column, size, replacement in tags:
        for _ in range(row - line):
            line_start = fragment.index('\n', line_start) + 1
        line = row
        start = line_start + column
        chunks.extend((fragment[previous:start], replacement))
        previous = start + size
    chunks.append(fragment[previous:])
    return ''.join(chunks)


def preview_policy(external, cdns, fonts):
    libraries = " " + cdns if external else ""
    styles = libraries + " " + fonts if external else ""
    return (f"default-src 'none'; script-src 'unsafe-inline' 'unsafe-eval' 'self'{libraries}; "
            f"style-src 'unsafe-inline'{styles}; img-src data: blob:; "
            f"font-src data:{styles}; media-src data: blob:; connect-src data: blob:; "
            "worker-src blob:; frame-src 'none'; object-src 'none'; base-uri 'none'; "
            "form-action 'none'; frame-ancestors 'self'; sandbox allow-scripts")


def preview_document(header, fragment, images, lucide, image_script):
    icons = (f'\n<script src="{lucide}"></script>\n'
             '<script>globalThis.lucide?.createIcons({attrs:{width:16,height:16}});</script>'
             if re.search('lucide', fragment, re.IGNORECASE) else '')
    assets = ('<script type="application/json">' + json.dumps(images).replace('<', r'\u003c') + '</script>'
              + f'<script src="{image_script}"></script>' if images else '')
    return header + fragment + icons + assets + '\n</body></html>'
