"""A local deployment profile must preserve code and reject unsafe SSH paths."""
import importlib.util
import io
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tarfile

import pytest
import config
from test_deploy import _bash


SPEC = importlib.util.spec_from_file_location(
    "deployment_profile", Path(__file__).parents[1] / "deploy/render-profile.py")
PROFILE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(PROFILE)


def test_profile_renders_only_deployment_templates():
    source, destination = io.BytesIO(), io.BytesIO()
    files = {
        "deploy/studio-web.service": b"WorkingDirectory=/opt/services/studio\nEnvironment=STUDIO_ORIGIN=https://studio.example.com\n",
        "deploy/install.sh": b"MEDIA=/mnt/storage/SharedData/studio\nR=/opt/services/studio\n",
        "app/example.py": b'origin = "https://studio.example.com"\n',
        "deploy/apache-vhost.conf": b"<VirtualHost *:8443>\nSSLCertificateFile /etc/letsencrypt/live/example.net/cert.pem\nCustomLog /var/log/studio.example.com(8443)-access.log combined\n",
    }
    with tarfile.open(fileobj=source, mode="w") as archive:
        for name, body in files.items():
            member = tarfile.TarInfo(name)
            member.mode = 0o755 if name.endswith(".sh") else 0o644
            member.size = len(body)
            archive.addfile(member, io.BytesIO(body))
    source.seek(0)
    PROFILE.render(source, destination, {
        "STUDIO_REMOTE_ROOT": "/srv/studio", "STUDIO_MEDIA_DIR": "/mnt/media/studio",
        "STUDIO_URL": "https://studio.example.net", "STUDIO_HAIRPIN_IP": "198.51.100.1",
        "STUDIO_CERT_DIR": "/etc/certs/studio", "STUDIO_APACHE_PORT": "9443",
        "STUDIO_SPARK_CHAT_URL": "http://10.77.1.30:8000/v1/",
    })
    destination.seek(0)
    with tarfile.open(fileobj=destination) as archive:
        unit = archive.extractfile("deploy/studio-web.service").read()
        assert b"WorkingDirectory=/srv/studio" in unit
        assert b"STUDIO_ORIGIN=https://studio.example.net" in unit
        assert b"STUDIO_HAIRPIN_IP=198.51.100.1" in unit
        assert b"STUDIO_SPARK_CHAT_URL=http://10.77.1.30:8000/v1\n" in unit
        assert archive.extractfile("app/example.py").read() == files["app/example.py"]
        assert archive.getmember("deploy/install.sh").mode == 0o755
        apache = archive.extractfile("deploy/apache-vhost.conf").read()
        assert b"/etc/certs/studio/cert.pem" in apache
        assert b"studio.example.net(9443)-access.log" in apache
        assert b"<VirtualHost *:9443>" in apache


@pytest.mark.parametrize("name,value", [
    ("STUDIO_REMOTE_ROOT", "/"), ("STUDIO_REMOTE_ROOT", "/opt"),
    ("STUDIO_REMOTE_ROOT", "/srv/studio/../other"),
    ("STUDIO_REMOTE_ROOT", "/srv/studio;echo unsafe"),
    ("STUDIO_MEDIA_DIR", "relative"), ("STUDIO_URL", "https://studio.example.net/\nunsafe"),
    ("STUDIO_URL", "https://studio.\nexample.net"),
    ("STUDIO_HAIRPIN_IP", "invalid"),
    ("STUDIO_PROXY_IP", "10.77.1.10;allow all"),
    ("STUDIO_BIND_IP", "0.0.0.0\nunsafe"),
    ("STUDIO_PROXY_IP", "::1"),
    ("STUDIO_BACKEND_URL", "http://10.77.1.15:8151/unsafe"),
    ("STUDIO_BACKEND_URL", "http://10.77.1.15:8151;unsafe"),
    ("STUDIO_BACKEND_URL", "http://10.77.1.14:8151"),
    ("STUDIO_PROXY_VHOST", "/srv/studio/../other.conf"),
    ("STUDIO_APACHE_PORT", "9443\nunsafe"),
    ("STUDIO_MEDIA_FSTYPE", "tmpfs"), ("STUDIO_MEDIA_FSTYPE", "ext4"),
    ("STUDIO_BUILD_NETWORK", "custom"),
    ("STUDIO_SPARK_CHAT_URL", "https://spark.example.net/v1"),
    ("STUDIO_SPARK_CHAT_URL", "http://8.8.8.8:8000/v1"),
    ("STUDIO_SPARK_CHAT_URL", "http://10.77.1.30:8000/v1\nunsafe"),
])
def test_profile_rejects_values_unsafe_for_commands_or_configuration(name, value):
    with pytest.raises(ValueError):
        PROFILE.settings({name: value})


def test_docker_profile_renders_the_alternate_https_origin():
    source, destination = io.BytesIO(), io.BytesIO()
    root = Path(__file__).parents[1]
    names = ["deploy/docker/host.conf", "deploy/apache-vhost.conf"]
    with tarfile.open(fileobj=source, mode="w") as archive:
        for name in names:
            archive.add(root / name, arcname=name)
    source.seek(0)
    PROFILE.render(source, destination, {
        "STUDIO_RUNTIME": "docker", "STUDIO_URL": "https://192.0.2.14:8443",
        "STUDIO_ALTERNATE_ORIGIN": "https://192.0.2.101:8443/",
        "STUDIO_SPARK_CHAT_URL": "http://10.77.1.30:8000/v1",
    })
    destination.seek(0)
    with tarfile.open(fileobj=destination) as archive:
        host = archive.extractfile(names[0]).read().decode()
        assert "STUDIO_SPARK_CHAT_URL=http://10.77.1.30:8000/v1\n" in host
        apache = archive.extractfile(names[1]).read().decode()
    assert "STUDIO_URL=https://192.0.2.14:8443\n" in host
    assert "STUDIO_ALTERNATE_ORIGIN=https://192.0.2.101:8443\n" in host
    assert "ServerName 192.0.2.14\n    ServerAlias 192.0.2.101\n    ProxyPreserveHost On\n" in apache


def test_managed_https_reuses_the_rendered_proxy_routes_with_its_own_certificate():
    profile = {"STUDIO_RUNTIME": "docker", "STUDIO_MANAGED_HTTPS": "1",
               "STUDIO_SSH": "deploy@local", "STUDIO_PROXY_SSH": "deploy@local",
               "STUDIO_URL": "https://192.0.2.14:8443", "STUDIO_ALTERNATE_ORIGIN": "https://192.0.2.101:8443",
               "STUDIO_BIND_IP": "127.0.0.1", "STUDIO_BACKEND_URL": "http://127.0.0.1:8151"}
    root = Path(__file__).parents[1]
    source, destination = io.BytesIO(), io.BytesIO()
    with tarfile.open(fileobj=source, mode="w") as archive:
        for name in ("deploy/apache-vhost.conf", "deploy/docker/host.conf", PROFILE.HTTPS_POLICY):
            archive.add(root / name, arcname=name)
    source.seek(0)
    PROFILE.render(source, destination, profile)
    destination.seek(0)
    with tarfile.open(fileobj=destination) as archive:
        policy = json.load(archive.extractfile(PROFILE.HTTPS_POLICY))
        assert policy == {"probe_ip": "192.0.2.14", "port": 8443, "existing_hosts": ["192.0.2.14", "192.0.2.101"]}
        assert b"STUDIO_MANAGED_HTTPS=1\n" in archive.extractfile("deploy/docker/host.conf").read()
        apache = archive.extractfile("deploy/apache-vhost.conf").read().decode()
    primary, custom = apache.split("<IfDefine STUDIO_HTTPS_DOMAIN>")
    assert "ServerAlias 192.0.2.101" in primary and "ServerAlias" not in custom
    assert "SSLCertificateFile ${STUDIO_HTTPS_SLOT}/fullchain.pem" in custom
    assert "SSLCertificateKeyFile ${STUDIO_HTTPS_SLOT}/key.pem" in custom
    assert "ProxyPreserveHost On" in custom
    for config in (primary, custom):
        assert "http://127.0.0.1:8151/api/agent/link upgrade=websocket timeout=300" in config
    with pytest.raises(ValueError):
        PROFILE.managed_https({**profile, "STUDIO_PROXY_SSH": "deploy@remote"})


@pytest.mark.parametrize("alternate", [
    "http://192.0.2.101:8443", "https://192.0.2.101:8443/path",
    "https://192.0.2.101:65536", "https://192.0.2.101:8443\nListen 443",
    "https://studio.example.com:443/", "https://192.0.2.101:8443?",
])
def test_docker_profile_rejects_invalid_or_duplicate_alternate_origin(alternate):
    with pytest.raises(ValueError):
        PROFILE.settings({"STUDIO_RUNTIME": "docker", "STUDIO_ALTERNATE_ORIGIN": alternate})


@pytest.mark.parametrize("media_fstype,build_network,backup_mount", [("cifs", "default", "0"), ("ext4", "host", "1")])
def test_docker_profile_preserves_trusted_proxy_and_storage_boundaries(media_fstype, build_network, backup_mount):
    source, destination = io.BytesIO(), io.BytesIO()
    root = Path(__file__).parents[1]
    names = ["deploy/docker/host.conf", "deploy/docker/nginx.conf",
             "deploy/docker/studio-docker.service", "deploy/docker/studio-backup.service"]
    with tarfile.open(fileobj=source, mode="w") as archive:
        for name in names:
            archive.add(root / name, arcname=name)
    source.seek(0)
    PROFILE.render(source, destination, {
        "STUDIO_RUNTIME": "docker", "STUDIO_MEDIA_FSTYPE": media_fstype, "STUDIO_BACKUP_MOUNT": backup_mount,
        "STUDIO_BUILD_NETWORK": build_network,
        "STUDIO_PROXY_IP": "198.51.100.10", "STUDIO_BIND_IP": "198.51.100.15",
        "STUDIO_MEDIA_DIR": "/mnt/media/studio", "STUDIO_REMOTE_ROOT": "/srv/studio",
        "STUDIO_URL": "https://studio.example.net", "STUDIO_HAIRPIN_IP": "198.51.100.1",
    })
    destination.seek(0)
    with tarfile.open(fileobj=destination) as archive:
        proxy = archive.extractfile(names[1]).read().decode()
        assert "allow 198.51.100.10;" in proxy and "deny all;" in proxy
        assert "proxy_set_header X-Forwarded-For $http_x_forwarded_for;" in proxy
        host = archive.extractfile(names[0]).read().decode()
        assert "STUDIO_BIND_IP=198.51.100.15" in host
        assert "STUDIO_HAIRPIN_IP=198.51.100.1" in host
        assert "STUDIO_MEDIA_DIR=/mnt/media/studio" in host
        assert f"STUDIO_MEDIA_FSTYPE={media_fstype}" in host
        assert f"STUDIO_BACKUP_MOUNT={backup_mount}" in host
        assert f"STUDIO_BUILD_NETWORK={build_network}" in host
        unit = archive.extractfile(names[2]).read().decode()
        mounts = "/mnt/media/studio"
        if backup_mount == "1":
            mounts += " /mnt/media/studio/backup"
        assert f"RequiresMountsFor={mounts} /var/lib/studio\n" in unit
        unit = archive.extractfile(names[3]).read().decode()
        assert f"RequiresMountsFor={mounts}\n" in unit
        assert "WorkingDirectory=/srv/studio" in unit


@pytest.mark.parametrize("profile", [
    {"STUDIO_PROXY_IP": "10.77.1.150", "STUDIO_BIND_IP": "192.0.2.20", "STUDIO_HAIRPIN_IP": "192.0.2.1"},
    {"STUDIO_PROXY_IP": "10.77.1.15", "STUDIO_BIND_IP": "192.0.2.20", "STUDIO_HAIRPIN_IP": "192.0.2.1"},
    {"STUDIO_PROXY_IP": "192.0.2.10", "STUDIO_BIND_IP": "192.0.2.20", "STUDIO_HAIRPIN_IP": "10.77.1.101"},
], ids=["proxy-contains-example", "proxy-is-bind-example", "hairpin-contains-example"])
def test_profile_values_that_contain_another_example_stay_intact(profile):
    """Подстановки шли цепочкой `text.replace`: результат одной попадал под следующую."""
    source, destination = io.BytesIO(), io.BytesIO()
    root = Path(__file__).parents[1]
    names = ["deploy/docker/host.conf", "deploy/docker/nginx.conf"]
    with tarfile.open(fileobj=source, mode="w") as archive:
        for name in names:
            archive.add(root / name, arcname=name)
    source.seek(0)
    PROFILE.render(source, destination, profile)
    destination.seek(0)
    with tarfile.open(fileobj=destination) as archive:
        host = archive.extractfile(names[0]).read().decode()
        proxy = archive.extractfile(names[1]).read().decode()
    assert f"allow {profile['STUDIO_PROXY_IP']};" in proxy
    assert f"STUDIO_HAIRPIN_IP={profile['STUDIO_HAIRPIN_IP']}\n" in host
    assert f"STUDIO_BIND_IP={profile['STUDIO_BIND_IP']}\n" in host


def test_remote_backend_changes_only_the_proxy_destination_and_retains_route_options():
    from media import LARGE_UPLOAD_MAX

    source, destination = io.BytesIO(), io.BytesIO()
    root = Path(__file__).parents[1]
    with tarfile.open(fileobj=source, mode="w") as archive:
        for name in ("deploy/apache-vhost.conf", "deploy/docker/host.conf"):
            archive.add(root / name, arcname=name)
    source.seek(0)
    PROFILE.render(source, destination, {"STUDIO_BACKEND_URL": "http://10.77.1.15:9123"})
    destination.seek(0)
    with tarfile.open(fileobj=destination) as archive:
        proxy = archive.extractfile("deploy/apache-vhost.conf").read().decode()
        assert "unix:/run/studio/web.sock" not in proxy
        assert "http://10.77.1.15:9123/api/agent/link upgrade=websocket timeout=300" in proxy
        assert "http://10.77.1.15:9123/api/code/ timeout=600 flushpackets=on" in proxy
        assert "http://10.77.1.15:9123/api/videos timeout=330" in proxy
        assert "http://10.77.1.15:9123/api/media-workbench/yandex-disk/upload timeout=660" in proxy
        assert proxy.count(f"LimitRequestBody {LARGE_UPLOAD_MAX}") == 4
        assert '<LocationMatch "^/api/media-workbench/jobs/[a-f0-9]{32}/input$">' in proxy
        assert "STUDIO_BACKEND_PORT=9123" in archive.extractfile("deploy/docker/host.conf").read().decode()


def test_hairpin_address_can_be_supplied_by_the_host(env, monkeypatch):
    monkeypatch.delenv("STUDIO_HAIRPIN_IP", raising=False)
    assert config.load().hairpin_ip == ""
    monkeypatch.setenv("STUDIO_HAIRPIN_IP", "198.51.100.1")
    assert config.load().hairpin_ip == "198.51.100.1"


@pytest.mark.integration
@pytest.mark.skipif(os.name != 'nt', reason='Git Bash native environment conversion is Windows-specific')
def test_git_bash_preserves_remote_profile_paths_for_native_python(tmp_path):
    bash = _bash()
    if not bash:
        pytest.skip('Git Bash is unavailable')
    root = Path(__file__).parents[1]
    profile = tmp_path / 'local-profile.sh'
    profile.write_text('STUDIO_REMOTE_ROOT=/srv/studio\nSTUDIO_MEDIA_DIR=/mnt/media/studio\n'
                       'STUDIO_CERT_DIR=/etc/certs/studio\n'
                       'STUDIO_MACOS_BUILD_ROOT=/Users/builder/projects/studio\n', encoding='utf-8', newline='\n')
    probe = tmp_path / 'check.py'
    probe.write_text('import os,runpy,sys\n'
                     'assert os.environ["STUDIO_TEST_PATH"] == "/srv/keep"\n'
                     'assert os.environ["STUDIO_MACOS_BUILD_ROOT"] == "/Users/builder/projects/studio"\n'
                     'sys.argv = [sys.argv[1], "--check"]\n'
                     'runpy.run_path(sys.argv[0], run_name="__main__")\n', encoding='utf-8')
    script = root / 'deploy/deploy.sh'
    prefix = script.read_text(encoding='utf-8').split('HOST=${STUDIO_SSH', 1)[0]
    command = prefix + '\nexec ' + shlex.join([Path(sys.executable).as_posix(), probe.as_posix(),
                                              (root/'deploy/render-profile.py').as_posix()])
    env = {key: value for key, value in os.environ.items()
           if key not in ('STUDIO_REMOTE_ROOT', 'STUDIO_MEDIA_DIR', 'STUDIO_CERT_DIR', 'STUDIO_MACOS_BUILD_ROOT')}
    env.update(STUDIO_DEPLOY_PROFILE=profile.as_posix(), STUDIO_TEST_PATH='/srv/keep',
               MSYS2_ENV_CONV_EXCL='STUDIO_TEST_PATH')
    result = subprocess.run([bash, '-c', command, script.as_posix()], env=env,
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr


def test_local_socket_managed_without_alternate():
    profile = {"STUDIO_RUNTIME": "docker", "STUDIO_MANAGED_HTTPS": "1", "STUDIO_LOCAL_SOCKET": "1",
               "STUDIO_SSH": "local", "STUDIO_PROXY_SSH": "local", "STUDIO_URL": "https://192.0.2.14:8443",
               "STUDIO_MANAGED_HTTPS_DOMAINS": "example.com"}
    root = Path(__file__).parents[1]
    source, destination = io.BytesIO(), io.BytesIO()
    with tarfile.open(fileobj=source, mode="w") as archive:
        for name in ("deploy/apache-vhost.conf", "deploy/docker/compose.yaml", PROFILE.HTTPS_POLICY):
            archive.add(root / name, arcname=name)
    source.seek(0)
    PROFILE.render(source, destination, profile)
    destination.seek(0)
    with tarfile.open(fileobj=destination) as archive:
        assert json.load(archive.extractfile(PROFILE.HTTPS_POLICY))["allowed_suffixes"] == ["example.com"]
        apache = archive.extractfile("deploy/apache-vhost.conf").read().decode()
        assert apache.count("ProxyPreserveHost On") == 2 and "unix:/run/studio-docker/web.sock" in apache
        assert b"ports:" not in archive.extractfile("deploy/docker/compose.yaml").read()
