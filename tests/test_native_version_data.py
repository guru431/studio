"""Контракт метаданных обновлений и адресов моста с ядром Studio."""
import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    result = getattr(core, name)(*args)
    assert result == getattr(reference, name)(*args)
    return result


def test_android_manifest_checks_exact_fields_size_and_integer_types():
    data = dict(version="0.2.0", version_code=1, min_api=30, package="studio.agent.android", size=125,
                sha256="d" * 64, certificate_sha256="b" * 64, revision="a" * 40)
    assert same("android_manifest", data, 125)
    assert not same("android_manifest", data, 124)
    for fields in (dict(version="1.2.333333"), dict(version_code=True), dict(min_api=30.0), dict(min_api=29),
                   dict(package="other"), dict(revision="A" * 40), dict(certificate_sha256=None), dict(extra=1)):
        assert not same("android_manifest", dict(data, **fields), 125)
    del data["sha256"]
    assert not same("android_manifest", dict(data, checksum="d" * 64), 125)
    assert not same("android_manifest", [], 125)


def test_zip_version_uses_first_candidate_even_when_invalid():
    line = b'VERSION = "1.02.33333"'
    assert same("agent_zip_release", b"\xff\n" + line + b"\r\n", "a", 9) == {
        "version": "1.02.33333", "sha256": "a", "size": 9}
    for source in (b" " + line, line + b" ", b'VERSION = "1.2"\n' + line):
        for impl in (core, reference):
            with pytest.raises(ValueError, match="^version$"):
                impl.agent_zip_release(source, "a", 9)


def test_approved_digest_accepts_only_lowercase_hex():
    digest = "a0" * 32
    assert same("approved_digest", "\x1c " + digest + "\r\n") == digest
    for value in (digest.upper(), digest[:-1], digest + "\x00", digest + " ../x"):
        for impl in (core, reference):
            with pytest.raises(ValueError):
                impl.approved_digest(value)


def test_computer_details_normalizes_ips_before_deduplication_and_prefers_global_report():
    rows = ["::1", "10.0.0.1", "0:0:0:0:0:0:0:1", "fe80::1%eth0", "bad", 1, None, "a" * 81]
    data = {"external_ip": "10.0.0.2", "internal_ips": rows + [None] * 120 + ["10.0.0.3"], "secret": "x"}
    result = same("computer_details", data, "8.8.8.8")
    assert result["internal_ips"] == ["::1", "10.0.0.1", "fe80::1%eth0"]
    assert result["external_ip"] == "8.8.8.8" and "secret" not in result
    assert same("computer_details", dict(data, external_ip="1.1.1.1"), "8.8.8.8")["external_ip"] == "1.1.1.1"
    assert same("computer_details", {"internal_ips": ("::1",)}, "127.0.0.1")["external_ip"] is None
