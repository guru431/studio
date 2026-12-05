"""Use the installed Studio image's offline PDF converter for an isolated Linux acceptance run."""

import os
from pathlib import Path
import subprocess
import sys


PRINT = """
import os
from pathlib import Path
import subprocess
import sys
import tempfile
with tempfile.TemporaryDirectory() as work:
    source, result = Path(work)/'input.md', Path(work)/'output.pdf'
    source.write_bytes(sys.stdin.buffer.read())
    env = dict(os.environ, HOME=work, TMPDIR=work, XDG_CONFIG_HOME=work+'/config',
               XDG_CACHE_HOME=work+'/cache', MD2PDF_BROWSER='/opt/studio/deploy/chromium-offline.sh',
               MD2PDF_TIMEOUT='60')
    subprocess.run([sys.executable,'/opt/studio/deploy/md2pdf.py',str(source),str(result)],
                   env=env,stdout=subprocess.DEVNULL,check=True,timeout=80)
    sys.stdout.buffer.write(result.read_bytes())
"""


def main(source, target):
    image = os.environ["STUDIO_EVAL_PDF_IMAGE"]
    if not image or image.startswith("-"):
        raise ValueError("invalid test image")
    seccomp = Path(__file__).resolve().parents[1] / "deploy/docker/chromium-seccomp.json"
    command = [
        "docker",
        "run",
        "--rm",
        "-i",
        "--pull",
        "never",
        "--network",
        "none",
        "--read-only",
        "--user",
        "10001:10001",
        "--cap-drop",
        "ALL",
        "--cap-add",
        "SYS_CHROOT",
        "--security-opt",
        "no-new-privileges=true",
        "--security-opt",
        f"seccomp={seccomp}",
        "--tmpfs",
        "/tmp:mode=1777,size=256m",
        "--shm-size",
        "256m",
        "--pids-limit",
        "256",
        "--memory",
        "2g",
        "--entrypoint",
        "python",
        image,
        "-I",
        "-c",
        PRINT,
    ]
    if os.environ.get("STUDIO_EVAL_PDF_SUDO") == "1":
        command = ["sudo", "-n", *command]
    # No provider environment, host mount, network or production data enters the container.
    result = subprocess.run(
        command,
        input=Path(source).read_bytes(),
        capture_output=True,
        timeout=100,
        env={"PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", "/tmp")},
    )
    if result.returncode or not result.stdout.startswith(b"%PDF-"):
        raise RuntimeError(f"offline Studio renderer failed (container exit {result.returncode})")
    Path(target).write_bytes(result.stdout)


if __name__ == "__main__":
    main(*sys.argv[1:])
