"""Эталон библиотек навыков и файловых инструментов."""
import re
from pathlib import PurePosixPath

from .reference_document_input import file_source


def skill_reorder(uid, ids, rows):
    own = [r[0] for r in rows]
    if len(ids) != len(own) or set(ids) != set(own):
        return None
    return [(position, ident, uid) for position, ident in enumerate(ids)]


def skill_bindings(rows, ids, uid, position, now):
    return [(ids[i], uid, *row, position + i, now) for i, row in enumerate(rows)]


def role_bindings(copies, ids, uid, position, now):
    return [(ids[i], uid, row["name"], row["text"], position + i, row["id"], now, now)
            for i, row in enumerate(copies)]


def builtin_button_sets(builtin, original):
    sets = {tuple(b for b in items if b.key in original) for items in builtin.values()}
    titles = {lang: {b.name for b in items} for lang, items in builtin.items()}
    return sets, titles


def project_tool_children(uid, children, prefix):
    result = []
    for row in children:
        name = row["name"]
        if name.startswith(".") or name in {"__MACOSX", "__pycache__"}:
            continue
        path, mid = prefix + name, row["media_id"]
        if not mid:
            result.append((path + "/", row, mid))
        elif row["user_id"] == uid and row["size"] is not None:
            result.append((path, row, mid))
    return result


def project_command_file(action, args, normalize):
    suffix = ".zip" if action == "pack_archive" else ".txt"
    name = normalize(args["filename"])
    if PurePosixPath(name).suffix.lower() != suffix:
        name = normalize(name + suffix)
    paths = args["paths"] if action == "pack_archive" else ([args["append_to"]] if args.get("append_to") else [])
    return name, paths


def project_command_text(inputs, args, plain, limit):
    if inputs and (len(inputs) != 1 or not inputs[0][0].lower().endswith(".txt")):
        raise ValueError()
    prefix = plain(inputs[0][1]) if inputs else ""
    data = (prefix + args["text"]).encode()
    if len(data) > limit:
        raise ValueError()
    return data


def project_document_id(ident, request):
    return isinstance(ident, str) and bool(re.fullmatch("[a-f0-9]{32}", ident)) and ident in request


def isolated_python_command(image, ident, timeout, runner):
    if (not re.fullmatch(r"sha256:[0-9a-f]{64}", image)
            or type(timeout) is not int or not 10 <= timeout <= 600):
        raise ValueError()
    return ["/usr/bin/podman", "run", "--rm", "-i", "--name", ident, "--pull=never", "--network=none",
            "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges", "--user=65534:65534",
            "--memory=384m", "--memory-swap=384m", "--cpus=1", "--pids-limit=24", "--timeout", str(timeout),
            "--ulimit=fsize=33554432:33554432", "--tmpfs=/work:rw,noexec,nosuid,nodev,size=64m,mode=1777",
            "--workdir=/work", "--entrypoint=python3", image, "-I", "-B", "-c", runner]


def isolated_python_env(env):
    return {k: env[k] for k in ("PATH", "HOME", "XDG_RUNTIME_DIR") if k in env}


def file_preparations(action, data, opts, pairs, read_as, path_type):
    out = []
    if action in ("extract", "compare", "minutes", "slides", "merge", "inspect", "report", "sheets", "convert"):
        for i, (name, raw) in enumerate(data):
            if i and action not in ("compare", "merge"):
                continue
            ext = path_type(name.lower()).suffix
            out.append((i, name, *file_source(action, name, ext, opts, pairs, read_as)))
    return out


def file_conversion_target(action, opts, ocr):
    if action == "searchable":
        target = ".pdfa-" + opts.get("ocr_languages", "both")
        if target not in ocr:
            raise ValueError()
        return target
    target = "." + opts["target"]
    if target in ocr or target == ".images.pdf":
        raise ValueError()
    return target


def file_table_preview(rows):
    return {"columns": rows[0], "rows": len(rows) - 1, "preview": rows[1:11]}
