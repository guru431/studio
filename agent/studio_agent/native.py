"""Загрузка ядра Rust той же версии из комплекта или локальной сборки."""
import importlib.util
import platform
import struct
import sys
from pathlib import Path

from . import VERSION


def target():
    machine = platform.machine().lower()
    if sys.platform == "win32" and struct.calcsize("P") == 8:
        # Установщик Windows содержит интерпретатор x64 и работает также через эмуляцию на ARM64.
        machine = "x86_64"
    if machine in ("amd64", "x86_64", "x64"):
        machine = "x86_64"
    elif machine in ("arm64", "aarch64"):
        machine = "aarch64"
    else:
        raise ImportError("Неподдерживаемая архитектура Studio Agent")
    return sys.platform + "_" + machine


def load(directory):
    filename = "studio_core.pyd" if sys.platform == "win32" else "studio_core.so"
    path = directory / target() / filename
    if not path.is_file():
        raise ImportError("Нет ядра Studio Agent для этой платформы. В исходниках выполните python rust/build.py",
                          path=str(path))
    spec = importlib.util.spec_from_file_location("studio_core", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    if module.VERSION != VERSION:
        raise ImportError(f"Версия ядра Studio Agent {module.VERSION} отличается от версии адаптеров {VERSION}",
                          path=spec.origin)
    return module


core = load(Path(__file__).with_name("_native"))
