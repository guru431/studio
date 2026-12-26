"""Подготовка обработчика медиа, итоги и выдача архива."""


def service_urls(counts, proxy):
    services = {}
    for kind in ("asr", "remote"):
        count = counts.get(kind, 0)
        if type(count) is not int or not 0 <= count <= 100:
            raise ValueError("service count")
        if count:
            suffix = "/v1" if kind == "remote" else ""
            services[kind] = " ".join(f"{proxy}/studio-{kind}/{n}{suffix}" for n in range(count))
    return services


def finished_outputs(outputs, finished, interrupted):
    files, downloads = [], {}
    for file, name in outputs:
        if interrupted and file not in finished:
            continue
        files.append(name)
        if (archive := finished.get(file)) is not None:
            downloads[name] = archive
    return files, downloads


def finish_media(status, transfers, files, failed, reason, now):
    terminal = "cancelled" if reason == "cancelled" else "failed" if failed or reason else "done"
    status.pop("retry", None)
    if terminal == "done":
        for item in transfers:
            for key in item.keys() - {"name"}:
                item[key] = 100
        status.update(progress=100, file_progress=100)
    status.update(state=terminal, finished=now, reason=reason, file_count=len(files),
                  archive=len(files) > 1, files=files[:100])


def result_archive(names, changes, assets, indexed):
    selected = [name for i, name in enumerate(names) if i >= len(changes) or changes[i] != "inherited"]
    if not selected:
        return None
    if assets is None:
        return [(name, None) for name in selected]
    chosen = set(selected)
    return [(name, key) for name, key in zip(names, assets) if key in indexed and name in chosen]


def media_details(info):
    return dict(files=info["files"], log=info["log"].splitlines()[-20:],
                results=[{"name": name, "id": key} for name, key in
                         zip(info["files"], info.get("assets", ())) if key])
