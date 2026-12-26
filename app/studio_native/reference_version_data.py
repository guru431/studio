"""Эталон обработки метаданных сборок и адресов компьютера."""
import ipaddress
import re

from .reference_computers import computer_snapshot

VERSION = re.compile(r'[0-9]{1,5}\.[0-9]{1,5}\.[0-9]{1,5}')


def android_manifest(data, size):
    return (isinstance(data, dict) and set(data) == {"version", "version_code", "min_api", "package", "size",
                                                     "sha256", "certificate_sha256", "revision"}
            and data["package"] == "studio.agent.android" and data["size"] == size
            and isinstance(data["version"], str) and VERSION.fullmatch(data["version"]) is not None
            and type(data["version_code"]) is int and data["version_code"] >= 1
            and type(data["min_api"]) is int and data["min_api"] >= 30
            and isinstance(data["revision"], str) and re.fullmatch("[0-9a-f]{40}", data["revision"]) is not None
            and isinstance(data["certificate_sha256"], str)
            and re.fullmatch("[0-9a-f]{64}", data["certificate_sha256"]) is not None)


def agent_zip_release(source, digest, size):
    match = re.search(rb'^VERSION = "([0-9.]+)"\r?$', source, re.MULTILINE)
    if match is None or not VERSION.fullmatch(version := match[1].decode('ascii')):
        raise ValueError('version')
    return {'version': version, 'sha256': digest, 'size': size}


def approved_digest(source):
    digest = source.strip()
    if not re.fullmatch("[0-9a-f]{64}", digest):
        raise ValueError()
    return digest


def _ip(value, *, external=False):
    if not isinstance(value, str) or len(value) > 80:
        return None
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return None
    if external and not address.is_global:
        return None
    return str(address)


def computer_details(data, connection_ip):
    result = computer_snapshot(data)
    result["external_ip"] = _ip(data.get("external_ip"), external=True) or _ip(connection_ip, external=True)
    rows = data.get("internal_ips")
    result["internal_ips"] = list(dict.fromkeys(ip for v in (rows[:128] if isinstance(rows, list) else [])
                                               if (ip := _ip(v))))
    return result
