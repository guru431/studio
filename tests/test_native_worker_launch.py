"""Команды изолированных помощников и сохранение проверок TLS."""
from pathlib import Path
import shutil

import pytest

import media_options
from studio_native import core, reference


@pytest.fixture(params=[reference, core])
def engine(request):
    return request.param


def test_metadata_and_unpack_are_isolated_and_receive_only_expected_paths(tmp_path, engine):
    helper = tmp_path / "helper.py"
    helper.touch()
    output = tmp_path / "output"
    urls = ["https://example.test/a"]
    tools = None, helper, "python", shutil.copyfile
    commands, env = engine.worker_download_plan(tmp_path, output, {"metadata_only": True, "urls": urls},
                                                "proxy", 100, "downloader", tools)
    assert commands == [["python", "-I", "-B", str(tmp_path / "run/metadata.py"),
                         "downloader", "proxy", str(output / "info.json")]]
    assert env == {}
    assert (tmp_path / "run/source.url").read_text(encoding="utf-8") == urls[0]
    tools = helper, "python", shutil.copyfile, lambda: (2, 8), 3
    commands, env = engine.worker_track_plan(tmp_path / "run", output, [Path("book.zip")], {"operation": "unpack"},
                                            "ffmpeg", tools)
    assert commands == [["python", "-I", "-B", str(tmp_path / "run/unpack.py"), "book.zip", str(output), "2", "8", "3"]]
    assert env == {}


def test_verified_download_script_and_no_unrequested_cookies(tmp_path, engine):
    script = tmp_path / "runner"
    script.touch()
    opts = media_options.Download(urls=["https://example.test/video"], translate=True).model_dump()
    tools = script, None, "python", shutil.copyfile
    commands, env = engine.worker_download_plan(tmp_path, tmp_path / "output", opts, "", 10 ** 9, "downloader", tools)
    assert commands[0][-1] == opts["urls"][0]
    assert not (tmp_path / "run/cookies.txt").exists()
    assert b"NODE_TLS_REJECT_UNAUTHORIZED=1\n" in Path(env["VOT_BIN"]).read_bytes()
