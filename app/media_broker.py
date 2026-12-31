"""Only the Studio process has network access. The media worker reaches this broker over a Unix socket."""
import asyncio
import hmac
from dataclasses import dataclass
import socket
import ssl

from cryptography import x509
from cryptography.hazmat.primitives import serialization

from public_address import public_ip
from studio_native import core, execute

HEADERS = 16384
DOWNLOAD_PORTS = {80, 443}


@dataclass(frozen=True)
class Proxy:
    url: str
    configured: bool = False
    relay: str = ""


async def relay(left, right):
    await execute(core.broker_transfer(left, right, None))


async def exchange(left, left_writer, right, right_writer):
    upload = asyncio.create_task(relay(left, right_writer))
    download = asyncio.create_task(relay(right, left_writer))
    await execute(core.broker_exchange(upload, download))


target = core.broker_target


async def addresses(host, port, *, public):
    result = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return core.broker_ips(result, public, public_ip)


async def connect(host, port, *, public, tls=False):
    return await execute(core.broker_connect(host, port, public, tls))


async def connect_proxy(proxy, parts, port):
    return await execute(core.broker_connect_proxy(proxy, parts, port))


async def via_proxy(proxy, host, port):
    return await execute(core.broker_via_proxy(proxy, host, port))


async def socks_proxy(reader, writer, proxy, host, port):
    await execute(core.broker_socks_proxy(reader, writer, proxy, host, port))


async def service_request(raw, service, reader, writer):
    """Передать один HTTP-запрос локального клиента на выбранный сервер с ключом этого задания."""
    await execute(core.broker_service_request(raw, service, reader, writer))


def _pinned_context():
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    tls.check_hostname = False
    tls.verify_mode = ssl.CERT_NONE  # Ядро проверяет SPKI до передачи заголовков и тела.
    return tls


def _peer_key(upstream):
    peer = upstream.get_extra_info("ssl_object").getpeercert(binary_form=True)
    return x509.load_der_x509_certificate(peer).public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)


class Broker:
    def __init__(self, socket, policy, *, job_allowed=None):
        self.socket, self.policy = socket, policy
        self.server = None
        self.clients = set()
        self.tunnels = {}
        self.job_allowed = job_allowed

    async def start(self):
        self.loop = asyncio.get_running_loop()
        self.server = await asyncio.start_unix_server(self.accept, path=self.socket, limit=HEADERS)
        self.socket.chmod(0o600)

    async def close(self):
        await execute(core.broker_shutdown(self))

    def cancel(self, token):
        self.loop.call_soon_threadsafe(self._cancel_tunnels, token)

    def _cancel_tunnels(self, token):
        for task in core.broker_tunnel_tasks(self.tunnels, token):
            task.cancel()

    async def accept(self, reader, writer):
        await execute(core.broker_admit_client(self, reader, writer))
