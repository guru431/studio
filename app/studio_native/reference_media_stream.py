"""Эталон файловых планов, чтения блоков и запросов хранилища."""


class MediaBlocks:
    def __init__(self, stream, length, chunk, strict):
        self.read = stream.read
        self.left = length
        self.chunk = chunk
        self.strict = strict

    def __iter__(self):
        return self

    def __next__(self):
        if self.left <= 0:
            raise StopIteration
        data = self.read(min(self.chunk, self.left))
        if not data:
            self.left = 0
            if self.strict:
                raise OSError("файл стал короче")
            raise StopIteration
        self.left -= len(data)
        return data


def media_thumbnail_path(full, ident):
    return full.with_name(f"{ident}.thumb.webp")


def media_file(directory, row, thumb):
    full = directory / row["rel_path"]
    return media_thumbnail_path(full, row["id"]) if thumb and row["has_thumb"] else full


def media_temporary(target):
    return target.with_name(f".{target.name}.tmp")


def media_parts(full, ident, data, small):
    parts = [(full, data)]
    if small is not None:
        parts.append((media_thumbnail_path(full, ident), small))
    return [(media_temporary(target), target, body) for target, body in parts]


def media_cleanup_paths(directory, ident, rel_path):
    full = directory / rel_path
    thumb = media_thumbnail_path(full, ident)
    return full, thumb, media_temporary(full), media_temporary(thumb)


def media_remove_batch(rows, remove):
    failed = []
    for media_id, rel_path in rows:
        try:
            remove(media_id, rel_path)
        except OSError:
            failed.append((media_id, rel_path))
    return failed


def media_purge_query(uid):
    where, args = ("WHERE user_id = ?", (uid,)) if uid is not None else ("", ())
    return f"SELECT media_id, rel_path FROM purge {where}", args


def media_usage_query(uid, docx):
    return ("SELECT CASE WHEN mime LIKE 'image/%' THEN 'image' WHEN mime LIKE 'video/%' THEN 'video'"
            " WHEN mime LIKE 'audio/%' THEN 'audio'"
            " WHEN mime LIKE 'text/%' OR mime IN ('application/pdf', 'application/json', ?) THEN 'document'"
            " ELSE 'other' END AS kind, COUNT(*) AS files, SUM(size) AS bytes FROM media WHERE user_id = ?"
            " GROUP BY kind", (docx, uid))


def media_delivery_mime(row, name, attachment):
    if attachment:
        return "application/octet-stream"
    return "image/webp" if name.endswith(".thumb.webp") else row["mime"]
