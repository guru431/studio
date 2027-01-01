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


_cleaner_oidc = core.studio_cleaner_oidc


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


_validate_key = core.studio_data_key_check
load = core.studio_configuration
