"""Классификация адресов в значениях и ключах аргументов инструмента."""
import ipaddress


def argument_url(value, patterns, rules):
    direct, ipv6, host, idn = patterns
    zones, extensions, second = rules

    def host_like(text):
        for found in host.finditer(text):
            labels = found.group(1).lower().split(".")
            zone, tail = labels[-1], found.group(3)
            if (zone in zones or (tail and zone not in extensions)
                    or (len(labels) > 2 and labels[-2] in second)):
                return True
        return any(not found.group(1).isascii() for found in idn.finditer(text))

    def has_ipv6(text):
        for found in ipv6.finditer(text):
            try:
                ipaddress.IPv6Address(found.group(1).rstrip("."))
            except ValueError:
                continue
            return True
        return False

    pending = [value]
    while pending:
        current = pending.pop()
        if isinstance(current, str) and (direct.search(current) or has_ipv6(current) or host_like(current)):
            return True
        if isinstance(current, dict):
            pending.extend(current)
            pending.extend(current.values())
        elif isinstance(current, list):
            pending.extend(current)
    return False
