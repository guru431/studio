"""Команды изолированных помощников и сохранение проверок TLS."""
import asyncio
from contextlib import nullcontext
from io import BytesIO
import json
from pathlib import Path
import shutil
import sys
import tarfile
from types import SimpleNamespace
import zipfile

import pytest

import media_metadata
import media_options
import media_sandbox
import media_spool
import media_worker
from studio_native import core


def test_helper_refuses_an_empty_metadata_document():
    with pytest.raises(ValueError):
        media_metadata.summary(None)
    with pytest.raises(ValueError):
        media_metadata.summary([])


def test_metadata_file_matches_the_public_json_format(tmp_path, monkeypatch):
    source = {"title": "План 🙂", "formats": [{"height": 720, "url": "private"}]}
    response = BytesIO(json.dumps(source, ensure_ascii=False).encode())
    process = SimpleNamespace(stdout=response, wait=lambda: 0)
    monkeypatch.setattr(media_metadata.subprocess, "Popen", lambda *a, **kw: nullcontext(process))
    monkeypatch.chdir(tmp_path)
    (tmp_path / "source.url").write_text("https://example.test/a", encoding="utf-8")
    target = tmp_path / "info.json"
    media_metadata.run("downloader", "proxy", target)
    assert target.read_bytes() == json.dumps(media_metadata.summary(source)).encode()
    assert b"private" not in target.read_bytes()


def test_metadata_and_unpack_are_isolated_and_receive_only_expected_paths(tmp_path):
    output = tmp_path / "output"
    urls = ["https://example.test/a"]
    tools = None, shutil.copyfile
    commands, env = core.worker_download_plan(tmp_path, output, {"metadata_only": True, "urls": urls},
                                              "proxy", 100, "downloader", tools)
    assert commands == [["--metadata", "downloader", "proxy", str(output / "info.json")]]
    assert env == {}
    assert (tmp_path / "run/source.url").read_text(encoding="utf-8") == urls[0]
    tools = shutil.copyfile, lambda: (2, 8), 3
    commands, env = core.worker_track_plan(tmp_path / "run", output, [Path("book.zip")], {"operation": "unpack"},
                                            "ffmpeg", tools)
    assert commands == [["--unpack", "book.zip", str(output), "2", "8", "3"]]
    assert not list((tmp_path / "run").glob("*.py"))
    assert env == {}


@pytest.mark.parametrize("operation", ["--unpack", "--metadata"])
def test_internal_worker_enters_isolated_sandbox_from_writable_job_directory(tmp_path, monkeypatch, operation):
    observed = []

    async def before_start(*args, **kwargs):
        observed.append((args, kwargs["cwd"]))
        raise OSError("no process")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", before_start)
    with pytest.raises(OSError, match="no process"):
        asyncio.run(media_worker.Job.run(SimpleNamespace(path=tmp_path), [operation, "arg"], {}, None, 0, 1))
    expected = sys.executable, "-I", "-B", str(Path(media_sandbox.__file__)), str(tmp_path), operation, "arg"
    assert observed == [(expected, tmp_path / "run")]


def test_sandbox_does_not_read_an_archive_before_applying_both_limits(tmp_path, monkeypatch):
    trace = []
    resource = SimpleNamespace(RLIMIT_FSIZE=1, setrlimit=lambda *args: trace.append(args))
    out = tmp_path / "output"
    out.mkdir()
    archive = tmp_path / "files.zip"
    with zipfile.ZipFile(archive, "w") as data:
        data.writestr("a/file", b"test")
    args = ["sandbox", str(tmp_path), "--unpack", str(archive), str(out), "1", "4", "0"]

    def deny(*args, **kwargs):
        raise OSError()

    monkeypatch.setattr(media_sandbox, "restrict", deny)
    assert media_sandbox.main(args, resource) == 125
    assert trace == [] and not list(out.iterdir())
    monkeypatch.setattr(media_sandbox, "restrict", lambda work, **flags: trace.append((work, flags)))
    assert media_sandbox.main(args, resource) == 0
    assert trace == [(tmp_path, {"media_tools": True, "office": False}), (1, (media_spool.LIBRARY_MAX,) * 2)]
    assert (out / "a/file").read_bytes() == b"test"
    assert media_sandbox.main(args, resource) == 1
    assert (out / "a/file").read_bytes() == b"test"


def test_archive_rejects_casefold_collisions_links_and_budget_overruns(tmp_path):
    import media_unpack

    for index, (first, second, budget) in enumerate((
        ("Straße", "STRASSE", 8), ("dir/a", "dir/b", 7), ("a", "linked", 8),
    )):
        out = tmp_path / str(index)
        out.mkdir()
        archive = tmp_path / "archive.zip"
        with zipfile.ZipFile(archive, "w") as data:
            data.writestr(first, b"test")
            entry = zipfile.ZipInfo(second)
            if second == "linked":
                entry.external_attr = 0o120777 << 16
            data.writestr(entry, b"copy")
        with pytest.raises(ValueError):
            media_unpack.unpack(archive, out, max_files=2, budget=budget, reserve=0)
        assert [p.read_bytes() for p in out.rglob("*") if p.is_file()] == [b"test"]


def test_streaming_tar_limits_apply_across_blocks_and_reject_links(tmp_path):
    import media_unpack

    source = tmp_path / "input.tar"
    out = tmp_path / "files"
    out.mkdir()
    content = b"x" * ((1 << 20) + 1)
    with tarfile.open(source, "w") as archive:
        entry = tarfile.TarInfo("./sub/file.txt")
        entry.size = len(content)
        archive.addfile(entry, BytesIO(content))
        link = tarfile.TarInfo("copy")
        link.type = tarfile.LNKTYPE
        link.linkname = entry.name
        archive.addfile(link)
    with pytest.raises(ValueError):
        media_unpack.unpack(source, out, max_files=2, budget=len(content), reserve=0)
    assert (out / "sub/file.txt").read_bytes() == content
    assert not (out / "copy").exists()


def test_verified_download_script_and_no_unrequested_cookies(tmp_path):
    script = tmp_path / "runner"
    script.touch()
    opts = media_options.Download(urls=["https://example.test/video"], translate=True).model_dump()
    tools = script, shutil.copyfile
    commands, env = core.worker_download_plan(tmp_path, tmp_path / "output", opts, "", 10 ** 9, "downloader", tools)
    assert commands[0][-1] == opts["urls"][0]
    assert not (tmp_path / "run/cookies.txt").exists()
    assert b"NODE_TLS_REJECT_UNAUTHORIZED=1\n" in Path(env["VOT_BIN"]).read_bytes()
