"""Optional AD password verification and revocation for explicitly linked Studio accounts."""
import logging
import os
import ssl
from contextlib import ExitStack, contextmanager, suppress
from dataclasses import dataclass, field

from cryptography.fernet import InvalidToken
from ldap3 import BASE, NONE, NO_ATTRIBUTES, SIMPLE, Connection, Server, Tls
from ldap3.core.exceptions import LDAPException, LDAPInvalidCredentialsResult
from ldap3.protocol.controls import build_control
from pydantic import BaseModel, Field

import clock
import security
import state
from studio_native import core, execute

CHECK_SEC = 60
NETWORK_SEC = 5
DOMAIN_SCOPE = "1.2.840.113556.1.4.1339"
log = logging.getLogger("studio")


class Unavailable(Exception):
    """No authoritative LDAP answer. Never treat this as loss of membership."""


@dataclass(frozen=True)
class Settings:
    host: str
    port: int
    ldaps: bool
    base: str
    group: str
    bind_dn: str
    bind_password: str = field(repr=False)
    ca_pem: str | None = None


class SettingsIn(BaseModel):
    enabled: bool
    url: str = Field(max_length=512)
    base: str = Field(max_length=1024)
    group: str = Field(max_length=1024)
    bind_dn: str = Field(max_length=1024)
    bind_password: str | None = Field(default=None, max_length=8192, repr=False)
    ca_pem: str = Field(default="", max_length=65536)
    admin_password: str = Field(max_length=1024, repr=False)


def configuration() -> tuple[dict, bool]:
    return core.directory_config(state.DB, os.environ, security.decrypt, InvalidToken)


def public_settings() -> dict:
    return core.directory_view(*configuration())


prepare = core.directory_prepare


def _connection_settings(config: dict) -> Settings:
    return core.ldap_connection(config, Settings)


def settings() -> Settings:
    return core.directory_settings_active(configuration(), _connection_settings, Unavailable)


def configured() -> bool:
    try:
        settings()
    except Unavailable:
        return False
    return True


async def query(action, *args):
    return await execute(core.directory_query(action, args))


def check(config: dict) -> None:
    cfg = _connection_settings(config)
    with _service(cfg) as conn:
        if not core.directory_locations(conn, cfg, NETWORK_SEC, BASE, NO_ATTRIBUTES, (build_control, DOMAIN_SCOPE)):
            raise Unavailable()


@contextmanager
def _connection(cfg: Settings, dn: str, password: str):
    conn = core.directory_transport(cfg, dn, password, NETWORK_SEC, (ssl.CERT_REQUIRED, NONE, SIMPLE),
                                    (Tls, Server, Connection))
    try:
        if not core.directory_bind(conn, cfg.ldaps):
            raise Unavailable()
        yield conn
    finally:
        with suppress(LDAPException, OSError):
            conn.unbind()


@contextmanager
def _service(cfg: Settings):
    try:
        with _connection(cfg, cfg.bind_dn, cfg.bind_password) as conn:
            yield conn
    except (LDAPException, OSError, ValueError):
        raise Unavailable() from None


def _search(conn: Connection, cfg: Settings, selector: str, limit: int) -> set[str]:
    found = core.directory_find(conn, cfg, selector, limit, NETWORK_SEC, (build_control, DOMAIN_SCOPE))
    if found is None:
        raise Unavailable()
    return found


def find_user(cfg: Settings, login: str) -> str | None:
    """Resolve one eligible directory identity for an administrator's explicit binding."""
    with _service(cfg) as conn:
        return core.directory_identity_lookup(conn, cfg, login, _search)


def _find_guid(cfg: Settings, guid: str):
    with _service(cfg) as conn:
        return _search(conn, cfg, core.ldap_guid_filter(guid), 1)


def _verify_bind(cfg: Settings, identity: str, password: str):
    with _connection(cfg, identity, password):
        pass


def verify(cfg: Settings, guid: str, password: str) -> bool:
    return core.directory_verify(cfg, guid, password)


def eligible(cfg: Settings, guids: list[str]) -> set[str]:
    with _service(cfg) as conn:
        return core.directory_eligible(conn, cfg, guids, _search)


def linked_active():
    return core.directory_enabled_accounts(state.DB)

async def _apply_revocation(rows, saved: bytes | None = None) -> None:
    with ExitStack() as barriers:
        await execute(core.directory_revoke_users(rows, saved, barriers.enter_context))


async def sync_access() -> None:
    await execute(core.directory_sync_access())


async def save(config: dict) -> dict:
    revoked = [] if config["enabled"] else linked_active()
    await _apply_revocation(revoked, security.encrypt(core.json_encode(config)))
    return public_settings()


async def watch() -> None:
    await execute(core.directory_watch())
