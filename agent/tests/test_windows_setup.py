"""Установка, обновление и удаление комплекта. Только тестовые каталог, Run и мьютекс."""
import os
import runpy
import subprocess
import sys
import uuid
from contextlib import ExitStack
from pathlib import Path
from time import monotonic, sleep

import pytest

from studio_agent import VERSION

pytestmark = [pytest.mark.integration, pytest.mark.skipif(sys.platform != "win32", reason="Windows")]

SETUP_SECONDS = 180


def run_installer(argv, *, env, timeout):
    """Следит за всем деревом Inno Setup, в том числе после выхода загрузчика."""
    import pywintypes
    import win32api
    import win32event
    import win32job
    import win32process

    with ExitStack() as handles:
        job = win32job.CreateJobObject(None, str(uuid.uuid4()))
        handles.callback(job.Close)
        limits = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
        limits["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, limits)

        def active():
            return win32job.QueryInformationJobObject(job, win32job.JobObjectBasicAccountingInformation)["ActiveProcesses"]

        process, thread, _, _ = win32process.CreateProcess(
            str(argv[0]), subprocess.list2cmdline(argv), None, None, False,
            win32process.CREATE_SUSPENDED | subprocess.CREATE_NO_WINDOW, env, None, win32process.STARTUPINFO(),
        )
        handles.callback(process.Close)
        handles.callback(thread.Close)
        try:
            win32job.AssignProcessToJobObject(job, process)
        except Exception:
            win32process.TerminateProcess(process, 1)
            win32event.WaitForSingleObject(process, 30_000)
            raise
        try:
            deadline = monotonic() + timeout
            win32process.ResumeThread(thread)
            while active():
                if monotonic() >= deadline:
                    raise subprocess.TimeoutExpired(argv, timeout)
                sleep(0.05)
            return win32process.GetExitCodeProcess(process)
        finally:
            if active():
                members = []
                for pid in win32job.QueryInformationJobObject(job, win32job.JobObjectBasicProcessIdList):
                    try:
                        member = win32api.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
                    except pywintypes.error as error:
                        if error.winerror != 87:  # Процесс вышел между перечислением и открытием.
                            raise
                    else:
                        handles.callback(member.Close)
                        members.append(member)
                win32job.TerminateJobObject(job, 1)
                deadline = monotonic() + 30
                for member in members:
                    remaining = max(0, int((deadline - monotonic()) * 1000))
                    if win32event.WaitForSingleObject(member, remaining) != win32event.WAIT_OBJECT_0:
                        raise RuntimeError("Процесс установщика не завершился после остановки")
                while active():
                    if monotonic() >= deadline:
                        raise RuntimeError("Процессы установщика не завершились после остановки")
                    sleep(0.05)


def test_installer_timeout_waits_for_child_after_parent_exits(tmp_path):
    import pywintypes
    import win32api
    import win32event

    pid_file = tmp_path / "child.pid"
    script = ("import subprocess, sys; from pathlib import Path; "
              "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); "
              "Path(sys.argv[1]).write_text(str(child.pid), encoding='ascii')")
    with pytest.raises(subprocess.TimeoutExpired):
        run_installer([sys.executable, "-c", script, pid_file], env=dict(os.environ), timeout=5)
    pid = int(pid_file.read_text(encoding="ascii"))
    try:
        handle = win32api.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
    except pywintypes.error as error:
        assert error.winerror == 87  # Процесс уже удалён из таблицы Windows.
    else:
        try:
            assert win32event.WaitForSingleObject(handle, 0) == win32event.WAIT_OBJECT_0
        finally:
            handle.Close()


@pytest.mark.timeout(1800)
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
        return run_installer([program, *flags, f"/LOG={log}"], env=env, timeout=SETUP_SECONDS)

    try:
        assert invoke(setup) == 0
        assert exe.is_file() and (root / "Programs/Studio Agent.lnk").is_file()
        assert not (app / "studio_agent/reference.py").exists()
        assert (app / "studio_agent/_native/win32_x86_64/studio_core.pyd").is_file()
        from studio_agent import antigravity_cli
        assert antigravity_cli.find(data) == data / "antigravity-cli/agy.exe"
        assert not (app / "antigravity-cli/agy.exe").exists()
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
