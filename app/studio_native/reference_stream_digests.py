"""Подсчёт хешей на уже открытом потоке без закрытия и перемотки."""
from .reference_file_blocks import file_sha256, zip_sums


def stream_sha256(source, chunk):
    return file_sha256(iter(lambda: source.read(chunk), b""))


def stream_zip_sums(source, chunk, sha):
    return zip_sums(iter(lambda: source.read(chunk), b""), sha)
