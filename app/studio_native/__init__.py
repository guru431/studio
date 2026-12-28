"""Библиотека сервера. Эталон Python есть только в дереве разработки."""
from importlib.util import find_spec

if find_spec(__name__ + "._core") is None:
    from . import reference as core
else:
    from . import _core as core
    if core.API != 12:
        raise ImportError("Пересоберите ядро Studio через app/studio_native/build.py")
