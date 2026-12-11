"""Address checks shared by external HTTP transports."""
import ipaddress

# NAT64 and SIIT can reach an embedded IPv4 address behind a translator.
TRANSLATION_PREFIXES = tuple(map(ipaddress.IPv6Network, ("64:ff9b::/96", "64:ff9b:1::/48", "::ffff:0:0:0/96")))


def public_ip(address):
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    return ip.is_global and not ip.is_multicast and not any(ip in prefix for prefix in TRANSLATION_PREFIXES)
