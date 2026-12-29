"""Address checks shared by external HTTP transports."""
import ipaddress

from studio_native import core


def public_ip(address):
    return core.gateway_public_ip(address, ipaddress.ip_address)
