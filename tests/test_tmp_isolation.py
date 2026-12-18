"""Автоматическая изоляция временных каталогов сохраняет явный выбор владельца."""
import os
import shlex
from types import SimpleNamespace

import pytest

import conftest


def _config(basetemp=None, cache_dir=None):
    plugins = SimpleNamespace(hasplugin=lambda name: name == "cacheprovider" and cache_dir is not None)
    return SimpleNamespace(option=SimpleNamespace(basetemp=basetemp), pluginmanager=plugins,
                           getini={"cache_dir": cache_dir}.__getitem__)


@pytest.mark.parametrize("override", [None, "environment", "basetemp"])
def test_tmp_root_is_project_specific_unless_explicitly_selected(tmp_path, monkeypatch, override):
    monkeypatch.delenv("PYTEST_DEBUG_TEMPROOT", raising=False)
    selected = tmp_path / "selected"
    project = tmp_path / "project"
    monkeypatch.setattr(conftest, "ROOT", project)
    config = _config(basetemp=str(selected) if override == "basetemp" else None)
    if override == "environment":
        monkeypatch.setenv("PYTEST_DEBUG_TEMPROOT", str(selected))

    conftest.pytest_configure(config)
    expected = project / ".tmp" / ".pytest_cache" / "main"
    if override is None:
        assert os.environ["PYTEST_DEBUG_TEMPROOT"] == str(expected) and expected.is_dir()
    else:
        assert not expected.exists()
        assert os.environ.get("PYTEST_DEBUG_TEMPROOT") == (str(selected) if override == "environment" else None)
        assert config.option.basetemp == (str(selected) if override == "basetemp" else None)


@pytest.mark.parametrize("option", ["cache_dir", "--basetemp"])
def test_unquoted_windows_path_in_pytest_addopts_is_rejected_before_writes(monkeypatch, tmp_path, option):
    # pytest применяет shlex.split и получает путь относительно текущего каталога диска.
    raw = r"C:\project\.tmp\run\files"
    broken = shlex.split(raw)[0]
    assert broken == "C:project.tmprunfiles"
    monkeypatch.setattr(conftest, "ROOT", tmp_path)
    monkeypatch.delenv("PYTEST_DEBUG_TEMPROOT", raising=False)
    config = _config(cache_dir=broken) if option == "cache_dir" else _config(basetemp=broken)
    with pytest.raises(pytest.UsageError, match=option):
        conftest.pytest_configure(config)
    assert not (tmp_path / ".tmp").exists()
