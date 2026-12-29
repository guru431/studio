"""Обязательное расширение Rust для сервера и воркеров Studio."""
from importlib.util import find_spec

if find_spec(__name__ + "._core") is None:
    raise ImportError("Нет ядра Studio. Выполните python app/studio_native/build.py")

from . import _core as core

if core.API != 14:
    raise ImportError("Пересоберите ядро Studio через app/studio_native/build.py")
