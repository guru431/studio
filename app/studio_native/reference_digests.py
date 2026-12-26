"""Эталон SHA-256 для целых блоков и полных сообщений."""
import hashlib


def sha256_hex(data):
    return hashlib.sha256(data).hexdigest()


def sha256_bytes(data):
    return hashlib.sha256(data).digest()
