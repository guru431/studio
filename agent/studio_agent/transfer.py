"""Перенос моста на новый компьютер: `export-chats` / `import-chats` (IDEAS 09:I8).

Архив ZIP несёт только файлы соответствий «UUID студии → сессия помощника» и выбор модели по чатам (`FILES`) и
`manifest.json` (формат, платформа и папки проектов прежнего компьютера). Ключа устройства, PIN, `config.json` и
журнала в нём нет: ключ и PIN привязаны к учётке ОС, а новый компьютер получает свой ключ привязкой и наследует
id прежнего через «Заменить компьютер» в Студии. Импорт дополняет файлы нового компьютера (его записи сильнее);
путь проекта в соответствиях переводится на папку проектов нового компьютера, где есть тот же путь внутри корня.
Архив читается только по известным именам — распаковки в произвольные пути нет."""

import json
from pathlib import Path, PurePosixPath, PureWindowsPath
import zipfile
import zlib

from . import host, projects, store
from .atomic import write_atomic

FORMAT = 1
MANIFEST = "manifest.json"
#: соответствия UUID студии → сессия (`codex.Aliases`, `acp.Aliases`): в записи — настоящий путь проекта
ALIASES = ("codex-chats.json", "opencode-chats.json", "deepseek-chats.json", "antigravity-chats.json", "pi-chats.json")
#: выбор модели, усилия и доступа по чатам (`store.Choices`)
CHOICES = (store.CHOICES, *(f"{engine}/{store.CHOICES}" for engine in ("opencode", "deepseek", "antigravity", "pi", "studio-cli")))
FILES = ALIASES + CHOICES
FILE_MAX = 8 * 1024 * 1024
MANIFEST_MAX = 1024 * 1024  # формат, платформа и корни — заявленный размер больше значит чужой архив (zip-бомба)


class TransferError(Exception):
    """Не архив переноса этого формата или файл в нём — не JSON-объект."""


class CatalogError(TransferError):
    """Существующий локальный каталог нельзя прочитать целиком."""


def _read(path: Path) -> dict | None:
    """Только отсутствующий файл можно считать пустым."""
    try:
        data = json.loads(path.read_text("utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError, RecursionError):
        raise CatalogError(path.name) from None
    if not isinstance(data, dict):
        raise CatalogError(path.name)
    return data


def export(h: Path, target: Path) -> int:
    """Архив `target` из файлов каталога моста `h`; итог — сколько файлов в нём (без `manifest.json`)."""
    cfg = store.load_config(h)
    roots = [r for r in dict.fromkeys([*cfg.projects_roots, cfg.projects_legacy_root]) if r]
    files = {name: data for name in FILES if (data := _read(h / name)) is not None}
    spaces = {r: cfg.project_namespaces.get(projects._key(r), "" if r == cfg.projects_legacy_root else projects._key(r))
              for r in roots}
    manifest = {"format": FORMAT, "platform": host.platform_id(), "roots": roots, "namespaces": spaces}
    with host.temporary_dir(target.parent, "export-") as temp:
        candidate = Path(temp) / "transfer.zip"
        with zipfile.ZipFile(candidate, "w", zipfile.ZIP_DEFLATED) as archive:
            for name, value in [(MANIFEST, manifest), *files.items()]:
                encoded = json.dumps(value, ensure_ascii=True).encode("ascii")
                limit = MANIFEST_MAX if name == MANIFEST else FILE_MAX
                if len(encoded) > limit:
                    raise TransferError(f"{name}: {len(encoded)} > {limit}")
                archive.writestr(name, encoded)
        if _load(candidate) != (manifest, files):
            raise TransferError("verification")
        candidate.replace(target)
    return len(files)


def _json(archive: zipfile.ZipFile, info: zipfile.ZipInfo, limit: int):
    """Запись архива как JSON; больше `limit`, не JSON, слишком глубокая вложенность (`RecursionError`), шифр или
    неизвестное сжатие (`RuntimeError`, `NotImplementedError`), битый поток — `TransferError`, без трассировки."""
    if info.file_size > limit:
        raise TransferError(info.filename)
    try:
        with archive.open(info) as source:
            data = source.read(limit + 1)
        if len(data) > limit:
            raise TransferError(info.filename)
        return json.loads(data)
    except (ValueError, RuntimeError, zlib.error, EOFError):
        raise TransferError(info.filename) from None


def _load(source: Path) -> tuple[dict, dict[str, dict]]:
    with zipfile.ZipFile(source) as archive:
        try:
            info = archive.getinfo(MANIFEST)
        except KeyError:
            raise TransferError(MANIFEST) from None
        manifest = _json(archive, info, MANIFEST_MAX)
        if not isinstance(manifest, dict) or manifest.get("format") != FORMAT:
            raise TransferError(MANIFEST)
        found = {}
        for name in FILES:
            try:
                info = archive.getinfo(name)
            except KeyError:
                continue
            data = _json(archive, info, FILE_MAX)
            if not isinstance(data, dict):
                raise TransferError(name)
            found[name] = data
    return manifest, found


def _mover(manifest: dict, roots: list[str]):
    """Путь проекта прежнего компьютера → та же папка внутри одного из корней нового (если она есть)."""
    old_roots = [r for r in manifest.get("roots", []) if isinstance(r, str) and r] \
        if isinstance(manifest.get("roots"), list) else []
    flavour = PureWindowsPath if manifest.get("platform") == "win32" else PurePosixPath

    pairs = {}
    for root in old_roots:
        matches = [Path(r) for r in roots if Path(r).name.casefold() == flavour(root).name.casefold()]
        if len(roots) == len(old_roots) == 1:
            matches = [Path(roots[0])]
        if len(matches) == 1:
            pairs[root] = matches[0]
    pairs = {k: v for k, v in pairs.items() if list(pairs.values()).count(v) == 1}

    def move(value):
        if not isinstance(value, str):
            return None
        for root in sorted(old_roots, key=len, reverse=True):
            try:
                inner = flavour(value).relative_to(flavour(root))
            except ValueError:
                continue
            if ".." in inner.parts:
                return None
            options = [pairs[root]] if root in pairs else [Path(r) for r in roots]
            candidates = {c.resolve() for r in options if (c := r.joinpath(*inner.parts)).is_dir()
                          and c.resolve().is_relative_to(r.resolve())}
            if len(candidates) == 1:
                return str(candidates.pop())
            return None
        return None
    return move, pairs, len(old_roots)


def import_(h: Path, source: Path, *, preview=False, report=None, rebind=(), replacements=None) -> int:
    manifest, found = _load(source)
    cfg = store.load_config(h)
    move, pairs, count = _mover(manifest, cfg.projects_roots)
    spaces = manifest.get("namespaces", {})
    if not isinstance(spaces, dict):
        raise TransferError(MANIFEST)
    if report is None:
        report = {}
    report["roots"] = {"matched": len(pairs), "unresolved": count - len(pairs)}
    catalog = {name: _read(h / name) or {} for name in found}
    requested = set(rebind)
    added = 0
    for name, data in found.items():
        path = h / name
        current = catalog[name]
        engine = name.removesuffix("-chats.json") if name in ALIASES else name.removesuffix(store.CHOICES).rstrip("/")
        stats = report.setdefault(engine or "claude",
                                  dict(new=0, kept=0, skipped=0, missing=0, unknown=0, available=0))
        stats["kept"] += len(data.keys() & current.keys())
        fresh = {}
        rebound = {}
        for chat, item in data.items():
            if chat in current:
                previous = current[chat]
                session = "thread" if name == "codex-chats.json" else "session"
                if (name in ALIASES and isinstance(previous, dict) and isinstance(item, dict)
                        and isinstance(previous.get("project"), str) and previous.get(session)
                        and previous[session] == item.get(session) and not Path(previous["project"]).is_dir()
                        and (new := move(item.get("project")))):
                    if replacements is not None:
                        replacements.append((chat, name, previous["project"], new))
                    if chat in requested:
                        rebound[chat] = {**previous, "project": new}
                continue
            if isinstance(item, dict) and name in ALIASES:
                project = move(item.get("project"))
                if project:
                    item = {**item, "project": project}
                    if name == "pi-chats.json":
                        from .pi_agent import session_available
                        stats["available" if session_available(h, Path(project), item.get("session")) else "missing"] += 1
                    else:
                        stats["unknown"] += 1
                else:
                    stats["missing"] += 1
                    if count > 1 or len(cfg.projects_roots) > 1:
                        stats["skipped"] += 1
                        continue
            if isinstance(item, dict) and name in CHOICES and item.get("additional_directories"):
                dirs = item["additional_directories"]
                mapped = [move(v) for v in dirs] if isinstance(dirs, list) else [None]
                if None in mapped:
                    stats["skipped"] += 1
                    continue
                item = {**item, "additional_directories": mapped}
            fresh[chat] = item
        if name in CHOICES:
            room = max(0, store.CHOICES_MAX - len(current))
            stats["skipped"] += max(0, len(fresh) - room)
            fresh = dict(list(fresh.items())[-room:]) if room else {}
        stats["new"] += len(fresh)
        added += len(fresh)
        if (fresh or rebound) and not preview:
            host.private_dir(path.parent, parents=True, exist_ok=True)
            write_atomic(path, json.dumps({**fresh, **current, **rebound}, ensure_ascii=True).encode("ascii"))
    for old, new in pairs.items():
        if isinstance(spaces.get(old), str):
            cfg.project_namespaces.setdefault(projects._key(new), spaces[old])
    if not preview and cfg.project_namespaces != store.load_config(h).project_namespaces:
        store.save_config(h, cfg)
    return added
