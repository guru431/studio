"""Переменные окружения службы → Config."""
import os
from base64 import b64decode
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey
from cryptography.hazmat.primitives.serialization import load_pem_private_key

from studio_native import core

REQUIRED = ("STUDIO_DATA_KEY", "STUDIO_DB", "STUDIO_MEDIA_DIR", "STUDIO_ORIGIN")
OIDC_ENV = ("STUDIO_CLEANER_OIDC_REDIRECT_URI", "STUDIO_CLEANER_OIDC_CLIENT_SECRET",
            "STUDIO_CLEANER_OIDC_SIGNING_KEY")


@dataclass(frozen=True)
class CleanerOidc:
    issuer: str
    redirect_uri: str
    secret: str = field(repr=False)
    signing_key: RSAPrivateKey = field(repr=False)


def _cleaner_oidc(origin: str) -> CleanerOidc | None:
    fields = core.service_oidc_fields(os.environ, OIDC_ENV, origin, urlsplit)
    if fields is None:
        return None
    issuer, redirect, secret, pem = fields
    try:
        key = load_pem_private_key(b64decode(pem, validate=True), password=None)
    except (ValueError, TypeError, UnsupportedAlgorithm):
        raise RuntimeError("STUDIO_CLEANER_OIDC_SIGNING_KEY — нужен PEM RSA в Base64") from None
    if not isinstance(key, RSAPrivateKey) or key.key_size not in (2048, 3072, 4096):
        raise RuntimeError("STUDIO_CLEANER_OIDC_SIGNING_KEY — нужен ключ RSA 2048, 3072 или 4096 бит")
    return CleanerOidc(issuer, redirect, secret, key)


@dataclass(frozen=True)
class Config:
    data_key: str = field(repr=False)
    db_path: Path
    media_dir: Path
    origin: str
    hairpin_ip: str = ""
    cleaner_ca: Path | None = None
    alternate_origin: str = ""
    spark_chat_url: str = ""
    managed_https: bool = False
    cleaner_oidc: CleanerOidc | None = None

    @property
    def tmp_dir(self) -> Path:
        """Временные файлы звука (ffmpeg) — на локальном диске рядом с базой, не на шаре."""
        return self.db_path.parent / "tmp"


def _validate_key(key: str) -> None:
    try:
        Fernet(key)
    except (ValueError, TypeError):
        raise RuntimeError("STUDIO_DATA_KEY — не ключ Fernet (32 байта в base64url)") from None


def load() -> Config:
    values = core.service_config_fields(os.environ, REQUIRED, _validate_key, Path, Config.hairpin_ip)
    return Config(**values, cleaner_oidc=_cleaner_oidc(values["origin"]))
