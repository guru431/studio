"""Проверить и упаковать уже подписанный APK. Закрытый ключ нужен только подписывающей стороне."""
import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent
NAME = "studio-agent-android"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("apk", type=Path)
    parser.add_argument("--signer", required=True, help="Ожидаемый SHA-256 сертификата выпуска")
    args = parser.parse_args()
    tools = Path(os.environ["ANDROID_HOME"]) / "build-tools" / "35.0.0"
    apk = args.apk.resolve(strict=True)
    windows = os.name == "nt"
    check = subprocess.check_output([tools / ("apksigner.bat" if windows else "apksigner"),
                                     "verify", "--print-certs", apk], encoding="utf-8")
    signers = re.findall(r"^Signer #\d+ certificate SHA-256 digest: ([0-9a-f]{64})$", check, re.M)
    if signers != [args.signer.lower()] or "Android Debug" in check:
        parser.error("Нужна подпись выпуска")
    info = subprocess.check_output([tools / ("aapt2.exe" if windows else "aapt2"), "dump", "badging", apk],
                                   encoding="utf-8")
    match = re.search(r"^package: name='studio\.agent\.android' versionCode='(\d+)' versionName='(\d+\.\d+\.\d+)'", info, re.M)
    if not match or not re.search(r"^(?:sdkVersion|minSdkVersion):'30'$", info, re.M) or "application-debuggable" in info:
        parser.error("Проверьте пакет, версию и минимальный API")
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    if subprocess.check_output(["git", "status", "--porcelain", "--", "."], cwd=ROOT):
        parser.error("Сначала зафиксируйте исходники Android")
    target = ROOT.parent / "dist" / (NAME + "-" + match[2])
    target.mkdir(parents=True, exist_ok=True)
    meta = {"version": match[2], "version_code": int(match[1]), "package": "studio.agent.android", "min_api": 30,
            "size": apk.stat().st_size, "certificate_sha256": signers[0], "revision": revision}
    with apk.open("rb") as stream:
        meta["sha256"] = hashlib.file_digest(stream, "sha256").hexdigest()
    shutil.copyfile(apk, target / (NAME + ".apk"))
    (target / (NAME + ".json")).write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    print(target)


if __name__ == "__main__":
    main()
