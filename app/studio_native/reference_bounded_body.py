"""Входные потоки, сложные MIME-формы и план выборки файлов медиатеки."""
from .reference_multipart import history_fit
from .reference_uploads import thumbnail_size


class BoundedBody:
    def __init__(self, limit):
        self._data = bytearray()
        self._limit = limit

    def append(self, chunk):
        if len(self._data) + memoryview(chunk).nbytes > self._limit:
            return False
        self._data.extend(chunk)
        return True

    def take(self):
        data, self._data = self._data, bytearray()
        return bytes(data)


def mime_entry(part):
    key = part.get_param("name", header="content-disposition")
    data = part.get_payload(decode=True)
    if part.defects or not key or not isinstance(data, bytes):
        return None
    mime = part.get_content_type() if key == "audio" and part.get("content-type") else ""
    return key, data, part.get_filename(), mime


def picture_history(picture, maximum, history, transpose):
    width, height = picture.size
    if history_fit(picture.format, picture.size, maximum, history):
        picture.thumbnail(thumbnail_size(width, height))
        return transpose(picture).convert("RGB")


def picture_encoded(image, kind, options):
    from io import BytesIO
    output = BytesIO()
    image.save(output, format=kind, **options)
    return output.getvalue()


def media_references(references):
    def owned(table, columns):
        if table == "chat_share_files":
            return ("SELECT 1 FROM chat_share_files f JOIN chat_shares s ON s.id = f.share_id"
                    " WHERE s.user_id = ? AND f.media_id = ?")
        return f"SELECT 1 FROM {table} WHERE user_id = ? AND ? IN ({', '.join(columns)})"

    referenced = " UNION ALL ".join(owned(t, c) for t, c in references.items()) + " LIMIT 1"
    held = " UNION ".join(f"SELECT {c} AS ref FROM {t}" for t, cols in references.items() for c in cols)
    return referenced, ("SELECT id, user_id, rel_path FROM media WHERE created < ? AND id NOT IN"
                        f" (SELECT ref FROM ({held}) WHERE ref IS NOT NULL) ORDER BY created LIMIT ?")


def media_selected(uid, ids):
    marks = ",".join("?" * len(ids))
    return (f"SELECT id, rel_path, download_name, created FROM media WHERE user_id = ? AND id IN ({marks})",
            [uid, *ids])
