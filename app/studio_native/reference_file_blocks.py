"""Контрольные суммы блоков и путь скачивания внутри дерева проекта."""
import hashlib
import zlib


def zip_sums(blocks, sha):
    crc = size = 0
    digest = hashlib.sha256() if sha else None
    for block in blocks:
        crc = zlib.crc32(block, crc)
        if digest is not None:
            digest.update(block)
        size += len(block)
    return crc, size, digest.hexdigest() if digest is not None else None


def file_sha256(blocks):
    digest = hashlib.sha256()
    for block in blocks:
        digest.update(block)
    return digest.hexdigest()


class LinkDigest:
    def __init__(self, expected):
        self.digest = hashlib.sha256()
        self.expected, self.size = expected, 0

    def update(self, block):
        size = self.size + len(block)
        if self.expected is not None and size > self.expected:
            raise ValueError("size")
        self.digest.update(block)
        self.size = size

    def finish(self):
        if self.expected is not None and self.size != self.expected:
            raise ValueError("size")
        return self.digest.hexdigest(), self.size


def project_parent_path(node, root, entry, maximum):
    parts = [node["name"]]
    while node["id"] != root:
        if not node["parent_id"] or len(parts) > maximum:
            raise ValueError("path")
        node = entry(node["parent_id"])
        if node["media_id"] is not None:
            raise ValueError("path")
        if node["id"] != root:
            parts.append(node["name"])
    return "/".join(reversed(parts))
