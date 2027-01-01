"""Версия приложения Studio; меняется при каждом выпуске сервера и интерфейса."""

from pathlib import Path

from studio_native import core

VERSION = "0.167.10"


def _revision():
    return core.studio_deployed_revision(Path(__file__).with_name(".revision"))


REVISION = _revision()


instance = core.studio_instance
