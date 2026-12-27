import hashlib
import os
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "agent"))
# Слова окна, трея и консоли тесты сверяют по-русски на любом языке системы; английский — `tests/test_i18n.py`.
os.environ.update(STUDIO_AGENT_LANG="ru")
from tools.pytest_support import check_pytest_paths, new_event_loop, strict_skip

# Осознанные пропуски: при STUDIO_TESTS_STRICT=1 остаются пропусками (`strict_skip`), остальные — отказ.
DELIBERATE_SKIPS = (
    "символические ссылки недоступны",
    "symlinks are not available",
    "нет свободной буквы диска",
    "нужен распакованный PKG",
    "Нужна собранная папка desktop",       # отдельная приёмка автономного установщика Windows
    "could not import 'winreg'",         # модуль только Windows
    "DSH_LIVE_BASE_URL, DSH_LIVE_MODEL и DSH_LIVE_API_KEY не заданы",  # живая проба DSH без провайдера
    "Нет npm-установки DeepSeek Harness для проверки js-yaml",
)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item, call):
    return strict_skip((yield), DELIBERATE_SKIPS, item)


@pytest.hookimpl(wrapper=True)
def pytest_make_collect_report(collector):
    return strict_skip((yield), DELIBERATE_SKIPS)       # importorskip на уровне модуля


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config):
    """Очистка pytest моста не затрагивает временные каталоги других проектов."""
    check_pytest_paths(config)
    try:
        from studio_agent import native
    except ImportError as exc:
        location = f" ({exc.path})" if exc.path else ""
        raise pytest.UsageError(f"{exc}{location}. Из agent/ выполните .venv/Scripts/python rust/build.py") from exc
    if config.option.basetemp is not None or os.environ.get("PYTEST_DEBUG_TEMPROOT"):
        return
    root = ROOT / ".tmp" / ".pytest_cache" / "agent"
    root.mkdir(parents=True, exist_ok=True)
    os.environ["PYTEST_DEBUG_TEMPROOT"] = str(root)


def pytest_asyncio_loop_factories(config, item):
    """Настоящий Windows Proactor с восстановлением чтения после WinError 995."""
    return {"studio": new_event_loop}


@pytest.fixture
def install_root(tmp_path_factory):
    """Короткая временная папка для полной вложенной структуры установки на Windows."""
    with tempfile.TemporaryDirectory(prefix='i-', dir=tmp_path_factory.getbasetemp()) as folder:
        yield Path(folder)


@pytest.fixture
def home(tmp_path, monkeypatch):
    """Каталог моста во временной папке теста."""
    monkeypatch.setenv("STUDIO_AGENT_HOME", str(tmp_path))
    return tmp_path


@pytest.fixture
def fast_scrypt(monkeypatch, request):
    """Счёт и сохранение PIN проверяем без стоимости рабочего scrypt."""
    if request.node.get_closest_marker("integration"):
        return
    from studio_agent import pin

    monkeypatch.setattr(pin, "_scrypt", lambda value, salt: hashlib.scrypt(
        value.encode(), salt=salt, n=16, r=8, p=1, dklen=32))


@pytest.fixture(scope='session')
def _appdata(tmp_path_factory):
    return tmp_path_factory.mktemp('appdata')


@pytest.fixture(autouse=True)
def start_menu(_appdata, monkeypatch):
    """`APPDATA` — временная папка: ярлык меню «Пуск» (`shortcut.path`) тесты, хелпер обновления и `install.ps1`
    в дочерних процессах пишут не в настоящий профиль."""
    monkeypatch.setenv('APPDATA', str(_appdata))
    menu = _appdata / 'Microsoft/Windows/Start Menu/Programs'
    yield menu
    (menu / 'Studio Agent.lnk').unlink(missing_ok=True)  # папка общая на прогон: следующий тест — без ярлыка


@pytest.fixture(autouse=True)
def macos_test_secrets(monkeypatch, request):
    """Быстрые тесты не открывают Keychain и не создают в нём сотни временных записей."""
    if (sys.platform == 'darwin' and request.node.get_closest_marker('integration') is None
            and request.module.__name__ != 'test_macos'):
        from cryptography.fernet import Fernet
        from studio_agent import macos_keychain
        key = Fernet.generate_key()
        monkeypatch.setattr(macos_keychain, '_key', lambda account: key)


@pytest.fixture(autouse=True)
def linux_test_secrets(monkeypatch, request):
    if sys.platform == 'linux' and request.node.get_closest_marker('manual') is None:
        folder = request.getfixturevalue('tmp_path')
        monkeypatch.setenv('XDG_CONFIG_HOME', str(folder / 'config'))
