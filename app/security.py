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
    salt = secrets.token_bytes(16)
    b64 = base64.b64encode
    return f"scrypt${_N}${_R}${_P}${b64(salt).decode()}${b64(_scrypt(pw, salt, _N, _R, _P)).decode()}"


def needs_rehash(stored: str) -> bool:
    algo, n, *_ = stored.split("$")
    return algo == "scrypt" and int(n) < _N


def verify_password(pw: str, stored: str) -> bool:
    try:
        algo, n, r, p, salt, want = stored.split("$")
        if algo != "scrypt":
            return False
        got = _scrypt(pw, base64.b64decode(salt), int(n), int(r), int(p))
        return hmac.compare_digest(got, base64.b64decode(want))
    except ValueError:
        return False


# Хеш неизвестного пароля: вход с несуществующим логином тратит то же время на проверку.
DUMMY_HASH = hash_password(secrets.token_urlsafe(32))


def encrypt(text: str) -> bytes:
    return Fernet(state.CFG.data_key).encrypt(text.encode("utf-8"))


def decrypt(blob: bytes) -> str:
    return Fernet(state.CFG.data_key).decrypt(blob).decode("utf-8")


def derivation_seed() -> str:
    """Keep durable identifiers and HMACs independent of later encryption-key rotations."""
    row = state.DB.execute("SELECT value FROM settings WHERE key = ?", (DERIVATION_SEED_KEY,)).fetchone()
    return decrypt(row[0]) if row is not None else state.CFG.data_key


def new_token() -> str:
    return secrets.token_urlsafe(32)


def digest(token: str) -> str:
    return core.sha256_hex(token.encode("utf-8"))
