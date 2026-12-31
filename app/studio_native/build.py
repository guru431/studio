"""Сборка библиотеки сервера под текущую ОС для Python 3.11+."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent


def build():
    env = dict(os.environ, PYO3_BUILD_EXTENSION_MODULE="1", PYO3_PYTHON=sys.executable)
    if sys.platform == "darwin":
        env["RUSTFLAGS"] = env.get("RUSTFLAGS", "") + " -Clink-arg=-undefined -Clink-arg=dynamic_lookup"
    target = HERE.parents[1] / ".cache" / "server-rust"
    # При одновременной сборке нескольких платформ оптимизация ядра занимала почти 12 минут.
    subprocess.run(["cargo", "build", "--release", "--locked", "--target-dir", target],
                   env=env, cwd=HERE, check=True, timeout=15 * 60)
    name = {"win32": "_core.dll", "darwin": "lib_core.dylib", "linux": "lib_core.so"}[sys.platform]
    dest = HERE / ("_core.pyd" if sys.platform == "win32" else "_core.so")
    with tempfile.TemporaryDirectory(dir=HERE) as tmp:
        staged = Path(tmp) / dest.name
        shutil.copyfile(target / "release" / name, staged)
        staged.replace(dest)
    sys.path.insert(0, str(HERE.parent))
    from studio_native import core
    if Path(core.__file__).resolve() != dest:
        raise ImportError("Ядро сервера Studio не загрузилось")


if __name__ == "__main__":
    build()
