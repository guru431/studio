"""Снимок версии, статические импорты и шаблоны из одного набора байтов."""
from functools import cache
from pathlib import PurePosixPath
import posixpath

from .reference_assets import module_graph
from .reference_http_views import static_entry, static_version
from .reference_prompt_rules import static_targets


def static_snapshot(entries, guess):
    assets = {}
    chunks = []
    for name, raw in entries:
        mime = "text/javascript" if name.endswith((".js", ".mjs")) else guess(name)[0]
        assets[name] = static_entry(raw, mime)
        chunks.append((name, raw))
    return static_version(chunks), assets


def snapshot_text(assets, name):
    return assets[name][0].decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")


def snapshot_preloads(assets, sections):
    @cache
    def dependencies(path):
        name = posixpath.normpath(path.as_posix())
        if name not in assets:
            raise ValueError("Invalid local module dependency")
        targets = static_targets(snapshot_text(assets, name))
        return name, [(PurePosixPath() if absolute else PurePosixPath(name).parent) / child
                      for absolute, child in targets]

    result = module_graph(PurePosixPath("js"), dependencies, sections)
    result["markdown"] = ["vendor/marked.min.js", "vendor/purify.min.js", "vendor/highlight.min.js"]
    return result
