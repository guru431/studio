"""Хеш пароля (scrypt), шифрование токенов подключений (Fernet), случайные токены."""
import base64
import hashlib
import hmac
import secrets

from cryptography.fernet import Fernet

import state
from studio_native import core

DERIVATION_SEED_KEY = "data_derivation_seed"

PASSWORD_MIN = 8
PASSWORD_MAX = 1024
_N, _R, _P, _DKLEN = 32768, 8, 1, 32


def _scrypt(pw: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(pw.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=_DKLEN, maxmem=128 << 20)


def hash_password(pw: str) -> str:
    return core.service_password_record(pw, (_N, _R, _P), secrets.token_bytes(16), _scrypt)


def needs_rehash(stored: str) -> bool:
    return core.service_password_upgrade(stored, _N)


def verify_password(pw: str, stored: str) -> bool:
    return core.service_password_matches(pw, stored, _scrypt, hmac.compare_digest, base64.b64decode)


# Хеш неизвестного пароля: вход с несуществующим логином тратит то же время на проверку.
DUMMY_HASH = hash_password(secrets.token_urlsafe(32))


def encrypt(text: str) -> bytes:
    return Fernet(state.CFG.data_key).encrypt(text.encode("utf-8"))


def decrypt(blob: bytes) -> str:
    return Fernet(state.CFG.data_key).decrypt(blob).decode("utf-8")


def derivation_seed() -> str:
    """Keep durable identifiers and HMACs independent of later encryption-key rotations."""
    return core.service_identifier_seed(state.DB, DERIVATION_SEED_KEY, decrypt, state.CFG)


def new_token() -> str:
    return secrets.token_urlsafe(32)


def digest(token: str) -> str:
    return core.sha256_hex(token.encode("utf-8"))
