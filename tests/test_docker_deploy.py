"""Storage failures must stop the container before it can open a database or write media."""
import os
from pathlib import Path
import subprocess

from test_deploy import _bash
import pytest
import yaml


def test_worker_and_web_mount_the_same_dedicated_data_directory_beside_the_control_volume():
    config = Path(__file__).parents[1] / 'deploy/docker/compose.yaml'
    services = yaml.safe_load(config.read_text(encoding="utf-8"))["services"]
    for service in ("web", "media-worker"):
        settings = services[service]
        control = settings["environment"]["STUDIO_MEDIA_WORKBENCH"]
        payload = settings["environment"]["STUDIO_MEDIA_DATA"]
        assert f"media-workbench:{control}" in settings["volumes"]
        [mount] = [v for v in settings["volumes"] if isinstance(v, dict) and v["target"] == payload]
        assert mount["source"] == "${STUDIO_MEDIA_DIR:?Set STUDIO_MEDIA_DIR}/.studio-workbench"
        assert mount["bind"]["create_host_path"] is False
        assert payload != control
    assert len(services["media-worker"]["volumes"]) == 2


@pytest.mark.integration  # три запуска Bash под нагрузкой набора: > 1 с на Windows
def test_container_entrypoint_checks_storage_before_executing_the_application():
    bash = _bash()
    if not bash:
        pytest.skip('Bash unavailable')
    entry = Path(__file__).parents[1] / 'deploy/docker/entrypoint.sh'
    script = ('findmnt() { case "$*" in\n'
              '*"/var/lib/studio") printf "%s\\n" "$TEST_STATE_FS" ;;\n'
              '*) printf "%s\\n" "$TEST_MEDIA_FS" ;;\nesac; }\n. "$TEST_ENTRY"')
    env = {**os.environ, 'TEST_ENTRY': entry.as_posix(),
           'STUDIO_MEDIA_DIR': '/media'}
    for media_fs, state_fs, success in [('ext4', 'ext4', False), ('cifs', 'nfs4', False),
                                       ('cifs', 'ext4', True)]:
        result = subprocess.run([bash, '-c', script, 'entrypoint', 'printf', '%s', 'app started'],
                                env={**env, 'TEST_STATE_FS': state_fs, 'TEST_MEDIA_FS': media_fs},
                                capture_output=True, timeout=10)
        assert (result.returncode == 0) is success, result.stderr
        assert (b'app started' in result.stdout) is success
