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


configuration = core.ldap_configuration
public_settings = core.ldap_public_settings
prepare = core.directory_prepare
_connection_settings = core.ldap_client_settings
settings = core.ldap_active_settings
configured = core.ldap_configured


async def query(action, *args):
    return await execute(core.directory_query(action, args))


check = core.ldap_check_service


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


_search = core.ldap_search

#: Resolve one eligible directory identity for an administrator's explicit binding.
find_user = core.ldap_find_user
_find_guid = core.ldap_find_guid
_verify_bind = core.ldap_verify_bind
verify = core.directory_verify
eligible = core.ldap_eligible
linked_active = core.ldap_linked_accounts

async def _apply_revocation(rows, saved: bytes | None = None) -> None:
    with ExitStack() as barriers:
        await execute(core.directory_revoke_users(rows, saved, barriers.enter_context))


async def sync_access() -> None:
    await execute(core.directory_sync_access())


async def save(config: dict) -> dict:
    return await execute(core.ldap_save_config(config))


async def watch() -> None:
    await execute(core.directory_watch())
