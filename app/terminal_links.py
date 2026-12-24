"""Build launch links only from the two bounded addresses a Linux agent can advertise."""
from studio_native import core


def clean(data):
    return core.terminal_links(data)
