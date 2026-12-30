"""Клиент пакетной генерации client/studio-batch.ps1 и его Python-версия studio-batch.py — без сети.

Скрипт ходит в API картинок шлюза. Его интерфейс зафиксирован спекой
2026-10-19-images-api-snofs-design.md (раздел 5) и описан в Manual: умолчания -Model и
-Url, имена моделей и размеры у шлюза расходиться с ним не должны. Ключ в репозитории
пустой, а локальная копия с ключом (studio-batch.local.ps1) — в .gitignore.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import base64
import struct
import zlib
import csv
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from email import policy
from email.parser import BytesParser
from types import SimpleNamespace

import pytest

from clients import RUNNERS, flat, run_client
from conftest import CLIENT, ROOT

SCRIPT = CLIENT / "studio-batch.ps1"
IMAGE_MODEL = "custom-image"
REPO = ROOT


def _png(label):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 0, 0, 0, 0))
            + chunk(b"tEXt", b"Comment\0" + label) + chunk(b"IDAT", zlib.compress(b"\0\x80")) + chunk(b"IEND", b""))


def test_script_is_utf8_with_bom():
    # Windows PowerShell 5.1 читает файл без BOM как CP1251 — кириллица ломает разбор строк
    assert SCRIPT.read_bytes().startswith(b"\xef\xbb\xbf")


def test_key_placeholder_is_empty_in_repo():
    text = SCRIPT.read_text(encoding="utf-8-sig")
    slots = re.findall(r"^\$EmbeddedKey = '(.*)'\s*$", text, re.M)
    assert slots == [""], "строка-заглушка ключа одна и пустая: ключ вписывает только -MakeLocal"


def test_models_and_sizes_match_the_gateway_contract():
    text = SCRIPT.read_text(encoding="utf-8-sig")
    assert "$Sizes = @{ portrait = '832x1216'; square = '1024x1024'; landscape = '1216x832' }" in text
    assert "'/images/generations'" in text and "'/images/release'" in text
    assert "$env:STUDIO_GATEWAY_VAULT_KEY" in text and "'studio-batch.local.ps1'" in text


def test_local_copy_is_gitignored():
    git = shutil.which("git")
    if not git:
        pytest.skip("нет git — проверка .gitignore пропущена")
    r = subprocess.run([git, "-C", str(REPO), "check-ignore", "-q", "client/studio-batch.local.ps1"],
                       capture_output=True, timeout=20)
    assert r.returncode == 0, "studio-batch.local.ps1 с ключом не покрыт .gitignore"


_PARSE = r"""
$e = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($args[0], [ref]$null, [ref]$e)
$defaults = @{}
foreach ($p in $ast.ParamBlock.Parameters) {
    if ($p.DefaultValue -is [System.Management.Automation.Language.StringConstantExpressionAst]) {
        $defaults[$p.Name.VariablePath.UserPath] = $p.DefaultValue.Value
    }
}
@{ errors = @($e | ForEach-Object { $_.Message }); defaults = $defaults } | ConvertTo-Json -Compress
"""


@pytest.mark.integration      # старт PowerShell — больше секунды
def test_powershell_parses_script_and_defaults_match_contract():
    ps = shutil.which("powershell") or shutil.which("pwsh")
    if not ps:
        pytest.skip("нет powershell — разбор скрипта парсером пропущен")
    r = subprocess.run([ps, "-NoProfile", "-NonInteractive", "-Command",
                        "& { " + _PARSE + " }", str(SCRIPT)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=25)
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout.strip().splitlines()[-1])
    assert out["errors"] == []
    d = out["defaults"]
    assert "Model" not in d and d["Url"] == ""
    assert d["Size"] == "portrait"
    assert "Token" not in d
    assert "VaultPath" not in d


@pytest.fixture
def images(monkeypatch):
    """Подставной API картинок на 127.0.0.1: журнал (путь, Authorization, поля или JSON).
    generations отдаёт «png-<номер>» без seed (так отвечает FLUX), на промпт «bad» — 400;
    edits — «result-png» и seed 7. files — (поле, имя файла, тип) файловых частей multipart.
    statuses — коды отказа очередных generations (429, 503) до обычного ответа."""
    monkeypatch.setenv("STUDIO_GATEWAY_TOKEN", "test-key")
    log = []
    files = []
    seeds = []
    statuses = []
    encoded = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            log.append((self.path, self.headers["Authorization"], None))
            assert self.path == "/slot/models"
            body = json.dumps({"data": [{"id": IMAGE_MODEL}]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            raw = self.rfile.read(int(self.headers["Content-Length"]))
            if self.headers["Content-Type"].startswith("multipart/form-data"):
                mime = BytesParser(policy=policy.default).parsebytes(
                    b"Content-Type: " + self.headers["Content-Type"].encode() + b"\r\n\r\n" + raw)
                payload = {p.get_param("name", header="content-disposition"): p.get_payload(decode=True)
                           for p in mime.iter_parts()}
                files.extend((p.get_param("name", header="content-disposition"), p.get_filename(),
                              p.get_content_type()) for p in mime.iter_parts() if p.get_filename())
            else:
                payload = json.loads(raw)
            log.append((self.path, self.headers["Authorization"], payload))
            code = 200
            if self.path == "/slot/images/generations" and payload.get("prompt") == "bad":
                code, reply = 400, {"error": {"message": "промпт не принят"}}
            elif self.path == "/slot/images/generations" and statuses:
                code, reply = statuses.pop(0), {"error": {"message": "карта занята"}}
            elif self.path == "/slot/images/edits":
                reply = {"data": [{"b64_json": base64.b64encode(_png(b"result-png")).decode(), "seed": 7}]}
            elif self.path == "/slot/images/generations":
                value = encoded.pop(0) if encoded else base64.b64encode(_png(b"png-%d" % len(log))).decode()
                reply = {"data": [{"b64_json": value}]}
                if seeds:
                    reply["data"][0]["seed"] = seeds.pop(0)
            else:
                reply = {"ok": True}
            body = json.dumps(reply).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()
    yield SimpleNamespace(log=log, files=files, seeds=seeds, statuses=statuses, encoded=encoded,
                          url=f"http://127.0.0.1:{server.server_port}/slot")
    server.shutdown()
    server.server_close()
    thread.join(1)


def run_script(runner, images, *args, code=0):
    """code — ожидаемый код выхода: 0 — все картинки готовы, 3 — хотя бы одна не вышла."""
    model = [] if "-Model" in args else ["-Model", IMAGE_MODEL]
    r = run_client(runner, SCRIPT, [*args, *model, "-Url", images.url])
    out = r.stdout.decode("utf-8", "replace") + r.stderr.decode("utf-8", "replace")
    assert r.returncode == code, out
    assert b"test-key" not in r.stdout + r.stderr, "ключ не печатается"
    return flat(out)


@pytest.mark.integration  # настоящий CLI и HTTP: > 1 с под нагрузкой Windows
def test_python_run_survives_a_pipe_in_a_non_utf8_encoding(images, tmp_path):
    """В трубу и файл Python пишет кодировкой локали (Windows — cp1251): «×» и «→» сообщений
    роняли пакет посреди работы."""
    prompts = tmp_path / "prompts.txt"
    prompts.write_text("first\n", encoding="utf-8")
    r = subprocess.run([sys.executable, str(SCRIPT.with_suffix(".py")), "--prompts-file", str(prompts),
                        "--model", IMAGE_MODEL, "--url", images.url,
                        "--out-dir", str(tmp_path / "out")],
                       capture_output=True, timeout=25, env={**os.environ, "PYTHONIOENCODING": "cp1251"})
    assert r.returncode == 0, r.stderr.decode("cp1251", "replace")


@pytest.mark.integration  # старт PowerShell и локальный HTTP
def test_relative_out_dir_is_taken_from_the_powershell_location(images, tmp_path):
    """Относительный -OutDir — от текущей папки PowerShell: .NET-вызовы ([IO.File]::Open) разрешают
    путь от каталога процесса, и картинки с журналом уходили бы туда (или запуск падал)."""
    ps = shutil.which("powershell") or shutil.which("pwsh")
    if not ps:
        pytest.skip("нет powershell — прогон скрипта пропущен")
    here, elsewhere = tmp_path / "here", tmp_path / "elsewhere"
    here.mkdir()
    elsewhere.mkdir()
    (here / "prompts.txt").write_text("first\n", encoding="utf-8")
    command = (f"Set-Location -LiteralPath '{here}'; & '{SCRIPT}' -PromptsFile prompts.txt -OutDir out "
               f"-Seed 5 -KeepCard -Model {IMAGE_MODEL} -Url '{images.url}'; if (-not $?) {{ exit 1 }}")
    r = subprocess.run([ps, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", command],
                       cwd=elsewhere, capture_output=True, timeout=25)
    assert r.returncode == 0, r.stdout.decode("utf-8", "replace") + r.stderr.decode("utf-8", "replace")
    assert [p.name for p in (here / "out").glob("*.png")] == ["001-01_first_s5.png"]
    assert (here / "out" / "manifest.tsv").is_file() and not list(elsewhere.iterdir())


@pytest.mark.parametrize("runner", RUNNERS)
def test_photo_upload_uses_multipart_and_writes_result(runner, images, tmp_path):
    prompts = tmp_path / "prompts.txt"
    prompts.write_text("change background\n", encoding="utf-8")
    photo = tmp_path / "photo.JPG"
    photo.write_bytes(b"source-photo")
    out = tmp_path / "out"

    run_script(runner, images, "-PromptsFile", str(prompts), "-ImagePath", str(photo), "-Strength", "0.4",
               "-Seed", "7", "-KeepCard", "-OutDir", str(out))

    assert len(images.log) == 1
    path, auth, fields = images.log[0]
    assert path == "/slot/images/edits" and auth == "Bearer test-key"
    assert fields["image"] == b"source-photo" and fields["strength"] == b"0.4"
    assert fields["model"] == IMAGE_MODEL.encode() and fields["seed"] == b"7"
    # Имя файла — своё (имя фото владельца в журналы службы не идёт), тип — по расширению
    assert images.files == [("image", "input.jpg", "image/jpeg")]
    assert [p.read_bytes() for p in out.glob("*.png")] == [_png(b"result-png")]


@pytest.mark.parametrize("runner", RUNNERS)
def test_edit_parameters_and_shared_release_target_are_explicit(runner, images, tmp_path):
    prompts = tmp_path / "prompts.txt"
    prompts.write_text("change background\n", encoding="utf-8")
    photo = tmp_path / "photo.png"
    photo.write_bytes(b"source-photo")
    for model, extra in (("image-a", ("-Strength", "0.3")), ("image-b", ())):
        run_script(runner, images, "-PromptsFile", str(prompts), "-ImagePath", str(photo), *extra,
                   "-ReleaseModel", "shared-slot", "-Model", model, "-Seed", "7", "-OutDir", str(tmp_path / model))

    edits = [fields for path, _, fields in images.log if path == "/slot/images/edits"]
    assert [(f["model"], f.get("strength")) for f in edits] == [(b"image-a", b"0.3"), (b"image-b", None)]
    releases = [body for path, _, body in images.log if path == "/slot/images/release"]
    assert releases == [{"model": "shared-slot"}] * 2


@pytest.mark.parametrize("runner", RUNNERS)
def test_resume_skips_recorded_pairs_with_the_file_in_place(runner, images, tmp_path):
    prompts = tmp_path / "prompts.txt"
    prompts.write_text("first\nsecond\nFirst\n", encoding="utf-8")
    out = tmp_path / "out"
    out.mkdir()
    (out / "a.png").write_bytes(_png(b"a"))
    (out / "b.png").write_bytes(_png(b"b"))
    (out / "c.png").write_bytes(_png(b"c"))
    rows = ["n\tfile\tseed\tsize\tmodel\tprompt",
            f"1-1\ta.png\t1\tportrait\t{IMAGE_MODEL}\tfirst",          # готово — пропуск
            f"2-1\tgone.png\t1\tportrait\t{IMAGE_MODEL}\tsecond",      # файла нет — заново
            f"2-1\tb.png\t1\tsquare\t{IMAGE_MODEL}\tsecond",           # другой размер — заново
            f"3-1\tc.png\t1\tportrait\t{IMAGE_MODEL}\tfirst"]          # «first» второй раз: «First» — другой промпт
    (out / "manifest.tsv").write_text("\n".join(rows), encoding="utf-8")

    text = run_script(runner, images, "-PromptsFile", str(prompts), "-Seed", "5", "-KeepCard", "-OutDir", str(out),
                      "-Resume")

    gens = [body["prompt"] for path, _, body in images.log if path == "/slot/images/generations"]
    assert gens == ["second", "First"]
    assert "пропущено: 1" in text and "2 готово, 0 не вышло" in text
    lines = ["\t".join(line.split("\t")[:6]) for line in (out / "manifest.tsv").read_text(encoding="utf-8").splitlines()]
    assert lines == [*rows, f"2-1\t002-01_second_s5.png\t5\tportrait\t{IMAGE_MODEL}\tsecond",
                     f"3-1\t003-01_First_s5.png\t5\tportrait\t{IMAGE_MODEL}\tFirst"]
    with (out / "manifest.tsv").open(encoding="utf-8-sig", newline="") as stream:
        named = list(csv.DictReader(stream, delimiter="\t"))
    assert [row["request_sha256"] for row in named[:4]] == [None] * 4
    assert all(len(row["request_sha256"]) == 64 for row in named[4:])


@pytest.mark.parametrize("runner", RUNNERS)
def test_bad_base64_and_supplementary_unicode_names(runner, images, tmp_path):
    prompts = tmp_path / "prompts.txt"
    prompts.write_text("bad response\n" + "a" * 39 + "😀b\n", encoding="utf-8")
    images.encoded[:] = ["%%%", base64.b64encode(_png(b"second")).decode()]
    out = tmp_path / "out"
    run_script(runner, images, "-PromptsFile", str(prompts), "-Seed", "5", "-KeepCard", "-OutDir", str(out), code=3)
    assert [item.name for item in out.glob("*.png")] == ["002-01_" + "a" * 39 + "😀_s5.png"]
    with (out / "manifest.tsv").open(encoding="utf-8", newline="") as stream:
        row, = csv.DictReader(stream, delimiter="\t")
    assert row["n"] == "2-1" and row["prompt"].endswith("😀b")


@pytest.mark.parametrize("runner", RUNNERS)
def test_busy_gateway_is_retried_up_to_three_times(runner, images, tmp_path):
    """429 и 503 — шлюз картинку не делал: повтор через 5 с, всего до трёх попыток (как у роликов)."""
    prompts = tmp_path / "prompts.txt"
    prompts.write_text("first\n", encoding="utf-8")
    images.statuses.extend([503, 429])
    out = tmp_path / "out"

    text = run_script(runner, images, "-PromptsFile", str(prompts), "-Seed", "5", "-KeepCard", "-OutDir", str(out))

    assert [path for path, _, _ in images.log] == ["/slot/images/generations"] * 3
    assert "(503): карта занята — повторю через 5 с" in text and "(429): карта занята — повторю через 5 с" in text
    assert [p.name for p in out.glob("*.png")] == ["001-01_first_s5.png"]


@pytest.mark.integration
@pytest.mark.parametrize("runner", RUNNERS)
def test_same_seed_keeps_the_image_from_an_earlier_run(runner, images, tmp_path):
    prompts = tmp_path / "prompts.txt"
    prompts.write_text("same prompt\n", encoding="utf-8")
    out = tmp_path / "out"
    args = ("-PromptsFile", str(prompts), "-Seed", "17", "-KeepCard", "-OutDir", str(out))
    run_script(runner, images, *args, "-Size", "portrait")
    run_script(runner, images, *args, "-Size", "square")

    rows = (out / "manifest.tsv").read_text(encoding="utf-8-sig").splitlines()[1:]
    assert len(rows) == 2
    paths = [out / row.split("\t")[1] for row in rows]
    assert paths[0] != paths[1]
    assert [path.read_bytes() for path in paths] == [_png(b"png-1"), _png(b"png-2")]


@pytest.mark.parametrize("runner", RUNNERS)
def test_prompts_file_run_names_files_writes_manifest_and_releases(runner, images, tmp_path):
    prompts = tmp_path / "prompts.txt"
    prompts.write_text("﻿# заметка\n\n  first prompt \nsecond: a/b\n", encoding="utf-8")
    out = tmp_path / "out"

    run_script(runner, images, "-PromptsFile", str(prompts), "-Model", "vendor/image-alias", "-Size", "square",
               "-Count", "2", "-Seed", "5", "-OutDir", str(out))

    gens = [body for path, _, body in images.log if path == "/slot/images/generations"]
    assert [(b["prompt"], b["seed"]) for b in gens] == [
        ("first prompt", 5), ("first prompt", 6), ("second: a/b", 5), ("second: a/b", 6)]
    assert all((b["model"], b["size"], b["n"], b["response_format"]) == ("vendor/image-alias", "1024x1024", 1, "b64_json")
               and "strength" not in b for b in gens)
    # Без seed в ответе (FLUX) — в имени и журнале запрошенный; из имени выпали «:» и «/»
    names = ["001-01_first_prompt_s5.png", "001-02_first_prompt_s6.png",
             "002-01_second_ab_s5.png", "002-02_second_ab_s6.png"]
    assert sorted(p.name for p in out.glob("*.png")) == names
    assert [(out / n).read_bytes() for n in names] == [_png(b"png-1"), _png(b"png-2"), _png(b"png-3"), _png(b"png-4")]
    rows = (out / "manifest.tsv").read_text(encoding="utf-8").splitlines()
    assert rows[0].endswith("\trequest_sha256")
    assert all(re.fullmatch(r"[0-9a-f]{64}", row.split("\t")[-1]) for row in rows[1:])
    assert ["\t".join(row.split("\t")[:6]) for row in rows] == [
        "n\tfile\tseed\tsize\tmodel\tprompt",
        f"1-1\t{names[0]}\t5\tsquare\tvendor/image-alias\tfirst prompt",
        f"1-2\t{names[1]}\t6\tsquare\tvendor/image-alias\tfirst prompt",
        f"2-1\t{names[2]}\t5\tsquare\tvendor/image-alias\tsecond: a/b",
        f"2-2\t{names[3]}\t6\tsquare\tvendor/image-alias\tsecond: a/b"]
    assert images.log[-1] == ("/slot/images/release", "Bearer test-key", {"model": "vendor/image-alias"})


@pytest.mark.parametrize("runner", RUNNERS)
def test_response_seed_is_normalized_before_naming_and_manifest(runner, images, tmp_path):
    prompts = tmp_path / "prompts.txt"
    prompts.write_text("first\n", encoding="utf-8")
    images.seeds.append("00042")
    out = tmp_path / "out"

    run_script(runner, images, "-PromptsFile", str(prompts), "-KeepCard", "-OutDir", str(out))

    assert [p.name for p in out.glob("*.png")] == ["001-01_first_s42.png"]
    assert ["\t".join(row.split("\t")[:6]) for row in (out / "manifest.tsv").read_text(encoding="utf-8").splitlines()] == [
        "n\tfile\tseed\tsize\tmodel\tprompt", f"1-1\t001-01_first_s42.png\t42\tportrait\t{IMAGE_MODEL}\tfirst"]


@pytest.mark.parametrize("runner", RUNNERS)
def test_empty_and_headerless_manifest_resume_without_contacting_gateway(runner, images, tmp_path):
    prompts = tmp_path / "prompts.txt"
    prompts.write_text("first\n", encoding="utf-8")
    out = tmp_path / "out"
    out.mkdir()
    manifest = out / "manifest.tsv"
    manifest.touch()
    args = ("-PromptsFile", str(prompts), "-OutDir", str(out), "-Resume")
    run_script(runner, images, *args)
    header, row = manifest.read_text(encoding="utf-8").splitlines()
    assert header.startswith("n\tfile\t")
    images.log.clear()
    run_script(runner, images, *args)
    manifest.write_text(row + "\n", encoding="utf-8")
    run_script(runner, images, *args)
    assert images.log == []


@pytest.mark.parametrize("runner", RUNNERS)
@pytest.mark.parametrize("changed", ["none", "photo", "strength", "seed"])
def test_exact_resume_checks_photo_strength_and_requested_seed(runner, images, tmp_path, changed):
    prompts, photo = tmp_path / "prompts.txt", tmp_path / "photo.png"
    prompts.write_text("first\n", encoding="utf-8")
    photo.write_bytes(b"initial")
    out = tmp_path / "out"
    other = "py" if runner == "ps" else "ps"
    args = ("-PromptsFile", str(prompts), "-OutDir", str(out), "-ImagePath", str(photo))
    run_script(other, images, *args, "-Strength", "0.4", "-Seed", "7")
    images.log.clear()
    if changed == "photo":
        photo.write_bytes(b"changed")
    strength = "0.5" if changed == "strength" else "0.4"
    seed = "8" if changed == "seed" else "7"
    run_script(runner, images, *args, "-Strength", strength, "-Seed", seed, "-ResumeExact")
    if changed == "none":
        assert images.log == []
    else:
        assert sum(path == "/slot/images/edits" for path, _, _ in images.log) == 1


@pytest.mark.parametrize("runner", RUNNERS)
def test_partly_failed_run_exits_with_failure_and_still_releases(runner, images, tmp_path):
    prompts = tmp_path / "prompts.txt"
    prompts.write_text("good\nbad\n", encoding="utf-8")
    out = tmp_path / "out"

    text = run_script(runner, images, "-PromptsFile", str(prompts), "-Seed", "1", "-OutDir", str(out), code=3)

    assert "промпт не принят" in text and "1 готово, 1 не вышло" in text
    assert [p.name for p in out.glob("*.png")] == ["001-01_good_s1.png"]
    assert images.log[-1][0] == "/slot/images/release"


@pytest.mark.parametrize("runner", RUNNERS)
def test_fully_failed_run_exits_with_failure(runner, images, tmp_path):
    prompts = tmp_path / "prompts.txt"
    prompts.write_text("bad\n", encoding="utf-8")
    out = tmp_path / "out"

    text = run_script(runner, images, "-PromptsFile", str(prompts), "-KeepCard", "-OutDir", str(out), code=3)

    assert "0 готово, 1 не вышло" in text and not list(out.glob("*.png"))


@pytest.mark.integration
def test_parallel_clients_upgrade_one_old_manifest_without_losing_rows(images, tmp_path):
    if not (shutil.which("powershell") or shutil.which("pwsh")):
        pytest.skip("PowerShell unavailable")
    from concurrent.futures import ThreadPoolExecutor
    output = tmp_path / "out"
    output.mkdir()
    manifest = output / "manifest.tsv"
    manifest.write_text("n\tfile\tseed\tsize\tmodel\tprompt\n1-1\told.png\t1\tportrait\tm\toriginal", encoding="utf-8")
    gate = threading.Barrier(2)
    def generate(runner):
        prompts = tmp_path / (runner + ".txt")
        prompts.write_text(runner, encoding="utf-8")
        gate.wait(5)
        return run_script(runner, images, "-PromptsFile", str(prompts), "-OutDir", str(output), "-KeepCard")
    with ThreadPoolExecutor(max_workers=2) as workers:
        list(workers.map(generate, ("ps", "py")))
    with manifest.open(encoding="utf-8-sig", newline="") as stream:
        assert sorted(row["prompt"] for row in csv.DictReader(stream, delimiter="\t")) == ["original", "ps", "py"]
