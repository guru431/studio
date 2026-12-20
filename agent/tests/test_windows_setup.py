"""Установка, обновление и удаление комплекта. Только тестовые каталог, Run и мьютекс."""
import os
import runpy
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from studio_agent import VERSION

pytestmark = [pytest.mark.integration, pytest.mark.skipif(sys.platform != "win32", reason="Windows")]


@pytest.mark.timeout(240)
def test_offline_setup_lifecycle(tmp_path, monkeypatch):
    if not (source := os.environ.get("STUDIO_TEST_WINDOWS_PAYLOAD")):
        pytest.skip("Нужна собранная папка desktop")
    import winreg
    from studio_agent import single

    deploy = Path(__file__).resolve().parents[2] / "deploy"
    monkeypatch.syspath_prepend(str(deploy))
    build = runpy.run_path(str(deploy / "build-agent-windows.py"))
    token = uuid.uuid4().hex
    root = tmp_path / "Новый профиль"
    app = root / "Programs/studio-agent/desktop"
    data = root / "studio-agent"
    data.mkdir(parents=True)
    config = data / "choices.json"
    config.write_text('{"saved":42}', encoding="ascii")
    exe = app / "Studio Agent.exe"
    setup = tmp_path / "setup.exe"
    build["installer"](Path(source), VERSION, setup, (root, token))
    key = "Software\\StudioAgentSetupTest." + token
    run = key + "\\Run"
    env = dict(os.environ, LOCALAPPDATA=str(root), APPDATA=str(root / "Roaming"),
               STUDIO_AGENT_HOME=str(data), PIP_NO_INDEX="1", PATH=os.environ["SystemRoot"] + "\\System32")
    flags = ["/VERYSILENT", "/NORESTART", "/SUPPRESSMSGBOXES"]

    def invoke(program):
        log = tmp_path / (program.stem + ".log")
        return subprocess.run([program, *flags, f"/LOG={log}"], env=env, timeout=90,
                              creationflags=subprocess.CREATE_NO_WINDOW).returncode

    try:
        assert invoke(setup) == 0
        assert exe.is_file() and (root / "Programs/Studio Agent.lnk").is_file()
        assert not (app / "studio_agent/reference.py").exists()
        assert (app / "studio_agent/_native/win32_x86_64/studio_core.pyd").is_file()
        assert not (app / "studio_agent/_native/linux_x86_64").exists()
        python = app / ".venv/Scripts/python.exe"
        assert not list((python.parent / "Scripts").glob("*.exe"))
        assert not list((python.parent / "Lib/site-packages").glob("*/direct_url.json"))
        subprocess.run([python, "-I", "-B", Path(__file__).with_name("installed_probe.py")],
                       cwd=app, env=env, check=True, timeout=30)
        # Автообновление создаёт новую venv от интерпретатора установленной копии.
        stage = tmp_path / "next"
        subprocess.run([python, "-I", "-B", "-m", "venv", "--without-pip", stage], env=env, check=True, timeout=30)
        subprocess.run([stage / "Scripts/python.exe", "-I", "-B", "-m", "ensurepip", "--version"],
                       env=env, check=True, timeout=30)
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, run) as registry:
            with pytest.raises(FileNotFoundError):
                winreg.QueryValueEx(registry, "StudioAgent")
            previous = root / "Programs/studio-agent/releases/release-old/Studio Agent.exe"
            winreg.SetValueEx(registry, "StudioAgent", 0, winreg.REG_SZ, f'"{previous}"')
            mutex = single.acquire("Local\\StudioAgentTest-" + token)
            try:
                assert mutex is not None
                assert invoke(setup) != 0
                assert invoke(app / "unins000.exe") != 0
                assert winreg.QueryValueEx(registry, "StudioAgent")[0] == f'"{previous}"'
                assert exe.is_file()
            finally:
                mutex.close()
            assert invoke(setup) == 0
            assert winreg.QueryValueEx(registry, "StudioAgent")[0] == f'"{exe}"'
            assert invoke(app / "unins000.exe") == 0
            with pytest.raises(FileNotFoundError):
                winreg.QueryValueEx(registry, "StudioAgent")
        assert not exe.exists() and not (root / "Programs/Studio Agent.lnk").exists()
        assert config.read_text(encoding="ascii") == '{"saved":42}'
    finally:
        for path in (run, key):
            try:
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER, path)
            except FileNotFoundError:
                pass
