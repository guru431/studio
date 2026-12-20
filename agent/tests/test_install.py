"""Установка из архива студии (`install.cmd` → `install.ps1`) — `integration`: настоящий PowerShell и git.

«Архив» — рабочее дерево без того, что `.gitattributes` помечает `export-ignore` (как `git archive` выкладки после
коммита), в папке без `.git`; `LOCALAPPDATA` — временная. Среда и пакеты (`-NoVenv`) и запуск (`-NoStart`) не
делаются: тест не ходит в сеть."""

import os
import shutil
import subprocess
import sys
import zipfile

import pytest

winreg = pytest.importorskip('winreg')

from studio_agent import autostart, shortcut

pytestmark = pytest.mark.integration

REPO = autostart.REPO
TEST_ROOT = r"Software\studio-agent-test"
RUN_KEY = TEST_ROOT + r"\Run"  # настоящий Run установка в тестах не трогает
IGNORED = ["tests/test_app.py", ".claude/claude-switch.ps1", "CLAUDE.md", "AGENTS.md", "FINDINGS.md",
           "FINDINGS-archive.md", "IDEAS.md", "pytest.ini", "requirements-dev.txt", ".gitignore", ".gitattributes"]
SHIPPED = ["install.cmd", "install.ps1", "requirements.txt", "constraints.txt", "studio_agent.pyw", "README.md", "studio_agent/app.py",
           "studio_agent/theme.py", "studio_agent/studio-agent.ico"]


def git(*args: str, stdin: str | None = None) -> str:
    """Ввод — байтами: текстовый режим Windows превратил бы `
` в `
`, и git искал бы пути с `
`."""
    r = subprocess.run(["git", "-C", str(REPO), *args], input=stdin.encode("utf-8") if stdin is not None else None,
                       capture_output=True, check=True, timeout=60)
    return r.stdout.decode("utf-8")


def archive(dest):
    """Файлы будущего архива из рабочего дерева: отслеживаемые и новые, кроме `export-ignore`."""
    files = [f for f in git("ls-files", "-co", "--exclude-standard").splitlines() if f]
    marks = git("check-attr", "export-ignore", "--stdin", stdin="\n".join(files) + "\n").splitlines()
    ignored = {line.split(": ")[0] for line in marks if line.endswith(": set")}
    for f in files:
        if f in ignored or not (REPO / f).is_file():
            continue
        (dest / f).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(REPO / f, dest / f)
    return dest


def mark_of_the_web(path) -> None:
    with open(f"{path}:Zone.Identifier", "w", encoding="ascii") as f:
        f.write("[ZoneTransfer]\nZoneId=3\n")


def has_mark(path) -> bool:
    try:
        with open(f"{path}:Zone.Identifier", "rb"):
            return True
    except OSError:
        return False


@pytest.fixture(autouse=True)
def run_key():
    yield RUN_KEY
    for k in (RUN_KEY, TEST_ROOT):
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, k)
        except FileNotFoundError:
            pass


def install(src, local, *, success=True):
    env = {**os.environ, "LOCALAPPDATA": str(local)}
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File",
                        str(src / "install.ps1"), "-NoVenv", "-NoStart", "-RunKey", "HKCU:\\" + RUN_KEY], env=env,
                       capture_output=True, timeout=120)
    assert (r.returncode == 0) == success, (r.stdout + r.stderr).decode("cp866", "replace")


def test_install_cmd_is_ascii_crlf():
    data = (REPO / "install.cmd").read_bytes()
    data.decode("ascii")
    assert data.count(b"\n") == data.count(b"\r\n") > 0
    text = data.decode("ascii")
    assert 'powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1" %*' in text and "pause" in text


def test_archive_keeps_only_what_installs():
    marks = git("check-attr", "export-ignore", "--stdin", stdin="\n".join(IGNORED + SHIPPED) + "\n").splitlines()
    got = {line.split(": ")[0]: line.rsplit(": ", 1)[1] for line in marks}
    assert all(got[f] == "set" for f in IGNORED), got
    assert all(got[f] == "unspecified" for f in SHIPPED), got
    assert git("check-attr", "eol", "install.cmd", "install.ps1").split() == [
        "install.cmd:", "eol:", "crlf", "install.ps1:", "eol:", "crlf"]
    assert git("check-attr", "eol", "README.md").split()[-1] == "lf"


def test_install_ps1_installs_into_programs_from_archive(tmp_path):
    src = archive(tmp_path / "Downloads" / "studio-agent")
    assert not (src / ".git").exists() and not (src / "tests").exists() and (src / "install.cmd").is_file()
    for f in ("install.ps1", "studio_agent/app.py"):
        mark_of_the_web(src / f)
    local = tmp_path / "Local"
    target = local / "Programs" / "studio-agent"
    install(src, local)
    for f in SHIPPED:
        assert (target / f).read_bytes() == (src / f).read_bytes(), f
        assert not has_mark(target / f), f                              # «Mark of the Web» снят
    assert not (target / "tests").exists() and not (target / "CLAUDE.md").exists()

    venv = target / ".venv"                                             # среда прежней установки — остаётся
    (venv / "Scripts").mkdir(parents=True)
    (venv / "marker").write_text("среда", encoding="utf-8")
    running = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)",
                                str(target / "studio_agent.pyw")])      # «мост» этой копии
    try:
        (src / "README.md").write_text("новая версия\n", encoding="utf-8")
        (src / ".venv").mkdir()                                         # своя .venv архива не копируется
        (src / ".venv" / "foreign").write_text("x", encoding="utf-8")
        previous = (target / "README.md").read_bytes()
        install(src, local, success=False)
        assert running.poll() is None                                 # установка не прерывает задания
        assert (target / "README.md").read_bytes() == previous
        running.terminate()
        running.wait(timeout=10)
        install(src, local)                                            # обновление после явного выхода
    finally:
        if running.poll() is None:
            running.kill()
    assert (target / "README.md").read_text(encoding="utf-8") == "новая версия\n"
    assert (venv / "marker").read_text(encoding="utf-8") == "среда" and not (venv / "foreign").exists()
    r = subprocess.run([sys.executable, "-I", "-c", "import sys; sys.path.insert(0, sys.argv[1]); "
                        "from studio_agent import autostart; print(autostart.command())", str(target)],
                       capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert r.stdout.strip() == f'"{target}\\.venv\\Scripts\\pythonw.exe" "{target}\\studio_agent.pyw"'
    with pytest.raises(FileNotFoundError):                              # автозапуска не было — и не заведён
        winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY)
    # Ярлык меню «Пуск» (PowerShell WScript.Shell) — та же команда, что у моста (`shortcut.target`, IShellLinkW);
    # AppUserModelID WScript.Shell не пишет — его добавляет мост при запуске (`autostart.repair`).
    assert shortcut.read() == shortcut.target(target)[:4] + ('',)


def test_install_points_the_start_menu_shortcut_back_to_the_installed_copy(tmp_path):
    """Ярлык самообновлённого выпуска (или прежний) установка из архива переписывает на корень установки."""
    src = archive(tmp_path / "Downloads" / "studio-agent")
    local = tmp_path / "Local"
    target = local / "Programs" / "studio-agent"
    shortcut.write(target / "releases" / "release-abc")
    install(src, local)
    assert shortcut.read() == shortcut.target(target)


@pytest.mark.parametrize("subdir", ["releases/release-abc123", "desktop"])
def test_install_refuses_a_bridge_running_from_an_installed_release(tmp_path, subdir):
    """Мастер и автоматическое обновление используют разные подпапки установки."""
    src = archive(tmp_path / "Downloads" / "studio-agent")
    local = tmp_path / "Local"
    target = local / "Programs" / "studio-agent"
    release = target / subdir
    release.mkdir(parents=True)
    (release / "studio_agent.pyw").write_text("", encoding="utf-8")
    other = local / "Programs" / "studio-agent-old"                    # чужая папка с похожим именем — не мост
    other.mkdir(parents=True)
    neighbour = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)",
                                  str(other / "studio_agent.pyw")])
    running = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)",
                                str(release / "studio_agent.pyw")])
    try:
        install(src, local, success=False)
        assert running.poll() is None and not (target / "install.ps1").exists()
        running.terminate()
        running.wait(timeout=10)
        install(src, local)
        assert (target / "install.ps1").is_file()
    finally:
        for process in (running, neighbour):
            if process.poll() is None:
                process.kill()


def test_install_moves_an_enabled_autostart_to_the_installed_copy(tmp_path):
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        winreg.SetValueEx(k, autostart.VALUE, 0, winreg.REG_SZ, autostart.command())   # включён git-копией
    src = archive(tmp_path / "Downloads" / "studio-agent")
    local = tmp_path / "Local"
    target = local / "Programs" / "studio-agent"
    install(src, local)
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
        value, kind = winreg.QueryValueEx(k, autostart.VALUE)
    r = subprocess.run([sys.executable, "-I", "-c", "import sys; sys.path.insert(0, sys.argv[1]); "
                        "from studio_agent import autostart; print(autostart.command())", str(target)],
                       capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert (value, kind) == (r.stdout.strip(), winreg.REG_SZ)          # окно этой копии увидит галочку


def test_install_switches_autostart_and_shortcut_to_the_launcher_only_after_its_probe(tmp_path):
    """Пакет студии везёт «Studio Agent.exe»: без среды рядом проба отвечает 78 — автозапуск и ярлык остаются на
    pythonw.exe; со средой — переходят на запускатель (как `autostart.command`)."""
    src = archive(tmp_path / "Downloads" / "studio-agent")
    package = tmp_path / "launcher.zip"
    with zipfile.ZipFile(package, "w") as z:
        for name in ("studio_agent/__init__.py", shortcut.ICON):
            z.write(REPO / name, "studio-agent/" + name)
    result = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File",
                             str(REPO.parent / "deploy" / "build-agent-launcher.ps1"), "-Archive", str(package),
                             "-Output", str(src / "Studio Agent.exe")], capture_output=True, timeout=60)
    assert result.returncode == 0, (result.stdout + result.stderr).decode("utf-8", "replace")
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        winreg.SetValueEx(k, autostart.VALUE, 0, winreg.REG_SZ, autostart.command())
    local = tmp_path / "Local"
    target = local / "Programs" / "studio-agent"

    def value():
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            return winreg.QueryValueEx(k, autostart.VALUE)[0]

    install(src, local)                                                 # -NoVenv: среды нет — проба 78
    assert (target / "Studio Agent.exe").is_file()
    assert value() == f'"{target}\\.venv\\Scripts\\pythonw.exe" "{target}\\studio_agent.pyw"'
    assert shortcut.read()[:4] == shortcut.target(target)[:4]
    (target / ".venv" / "Scripts").mkdir(parents=True)
    (target / ".venv" / "Scripts" / "pythonw.exe").write_bytes(b"")
    install(src, local)
    assert value() == f'"{target}\\Studio Agent.exe"'
    assert shortcut.read()[:4] == shortcut.target(target, True)[:4]


def test_install_from_the_installed_copy_stays_in_place(tmp_path):
    local = tmp_path / "Local"
    target = local / "Programs" / "studio-agent"
    archive(target)
    install(target, local)                                              # install.cmd из установленной папки
    assert sorted(p.name for p in (local / "Programs").iterdir()) == ["studio-agent"]
    assert (target / "install.ps1").is_file()


def test_install_from_studio_checkout_keeps_the_component_in_place(tmp_path):
    src = archive(tmp_path / "studio" / "agent")
    # Файл .git, как у worktree; отдельного .git у компонента нет.
    (src.parent / ".git").write_text("gitdir: elsewhere\n")
    local = tmp_path / "Local"
    install(src, local)
    assert not (local / "Programs").exists()
    assert shortcut.read() is None                                      # разработческая копия — без ярлыка
    assert (src / "studio_agent.pyw").is_file()

    running = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)",
                                str(src / "studio_agent.pyw")])
    try:
        install(src, local, success=False)
        assert running.poll() is None
        assert not (local / "Programs").exists()
    finally:
        running.terminate()
        running.wait(timeout=10)


def build_exe(tmp_path, *, unsafe=False):
    """Настоящий компилятор Windows и пакет из рабочего дерева, без сети."""
    src = archive(tmp_path / "source")
    package = tmp_path / "studio-agent.zip"
    with zipfile.ZipFile(package, "w", zipfile.ZIP_DEFLATED) as z:
        for path in src.rglob("*"):
            if path.is_file():
                z.write(path, "studio-agent/" + path.relative_to(src).as_posix())
        if unsafe:
            z.writestr("studio-agent/../../escaped.txt", "must not escape")
    exe = tmp_path / "Загрузки с пробелами & знаком" / "studio-agent-setup.exe"
    result = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                             "-File", str(REPO.parent / "deploy" / "build-agent-installer.ps1"),
                             "-Archive", str(package), "-Output", str(exe)], capture_output=True, timeout=30)
    assert result.returncode == 0, (result.stdout + result.stderr).decode("utf-8", "replace")
    assert exe.read_bytes().startswith(b"MZ")
    return exe


def run_exe(exe, local, temp):
    temp.mkdir(exist_ok=True)
    return subprocess.run([str(exe), "-NoVenv", "-NoStart", "-RunKey", "HKCU:\\" + RUN_KEY],
                          env={**os.environ, "LOCALAPPDATA": str(local), "TEMP": str(temp), "TMP": str(temp)},
                          input=b"", capture_output=True, timeout=30)


def test_single_exe_installs_and_refuses_a_running_bridge(tmp_path):
    exe = build_exe(tmp_path)
    local, temp = tmp_path / "Local с пробелами", tmp_path / "Временные & файлы"
    result = run_exe(exe, local, temp)
    assert result.returncode == 0, (result.stdout + result.stderr).decode("utf-8", "replace")
    target = local / "Programs" / "studio-agent"
    assert all((target / f).is_file() for f in SHIPPED)
    assert not list(temp.glob("studio-agent-setup-*"))
    previous = (target / "README.md").read_bytes()
    running = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)",
                                str(target / "studio_agent.pyw")])
    try:
        result = run_exe(exe, local, temp)
        assert result.returncode != 0
        assert running.poll() is None
        assert (target / "README.md").read_bytes() == previous
        assert not list(temp.glob("studio-agent-setup-*"))
    finally:
        running.terminate()
        running.wait(timeout=10)


def test_single_exe_rejects_paths_outside_its_temporary_directory(tmp_path):
    exe = build_exe(tmp_path, unsafe=True)
    local, temp = tmp_path / "Local", tmp_path / "Temp"
    result = run_exe(exe, local, temp)
    assert result.returncode != 0
    assert not (temp / "escaped.txt").exists()
    assert not (local / "Programs").exists()
    assert not list(temp.glob("studio-agent-setup-*"))
