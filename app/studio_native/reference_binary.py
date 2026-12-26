"""Стандартный алфавит Base64 для двоичных полей API."""
import base64


def base64_text(raw):
    return base64.b64encode(raw).decode("ascii")


def base64_data(value):
    return base64.b64decode(value, validate=True)
