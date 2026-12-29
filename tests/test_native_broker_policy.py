"""Проверка владельца до подключения, разделение настроек и туннелей."""
import pytest

from studio_native import core


def test_admission_checks_owner_and_returns_no_key(golden):
    def simulate(lib, mode, count):
        calls = []

        def policy(token):
            calls.append(token)
            return set(), "", {"asr": "https://one.example https://two.example", "asr_key": "must-not-appear"}

        result = lib.broker_admission(mode + b"a"*32, lambda key: key == "a"*32, policy, count)
        return calls, result

    for mode in (b"A", b"C", b"P", b"S"):
        for count in (47, 48):
            calls, result = simulate(core, mode, count)
            golden.check("simulate", (calls, result))
            assert len(calls) == (mode != b"A")
            if mode == b"C":
                assert result[1] == b'{"asr": 2}'
    with pytest.raises(ValueError, match="mode"):
        simulate(core, b"?", 0)


def test_tunnel_headers_and_socks_steps(golden):
    for first, auth, connect in ((b"a", None, None), (b"\x05\x01\x00", None, b"connect"),
                                 (b"\x05\x01\x02", b"credentials", b"connect")):
        golden.check("broker_proxy_steps", core.broker_proxy_steps(first, auth, connect))
    for reply in (b"HTTP/1.1 200 OK\r\n", b"HTTP/1.0 200 ", b"HTTP/1.1 2000 ", b""):
        golden.check("broker_http_ok", core.broker_http_ok(reply))
    assert core.broker_worker_packet(b"P", "job", b"x\x00") == b"Pjobx\x00"
    assert core.broker_tunnel_tasks({1: "k", 2: "a", 3: "k"}, "k") == [1, 3]


def test_broker_service_and_proxy_selection(golden):
    env = {"STUDIO_MEDIA_ASR_URL": " https://ASR.example:8443/v1 https://speech.example ",
           "STUDIO_MEDIA_DOWNLOAD_PROXY": " http://proxy.example ",
           "STUDIO_MEDIA_DOWNLOAD_PROXY_RELAY": "http://relay.example "}
    settings = core.broker_settings(env)
    golden.check("broker_settings", settings)
    for edit in ({}, {"asr": True}, {"remote": True}):
        job = {"edit": edit}
        golden.check("broker_service_policy", core.broker_service_policy(job, settings))
    for row in (None, {"value": ""}, {"value": "http://second.example"}):
        args = row, env, str, lambda *a: a
        golden.check("broker_proxy_config", core.broker_proxy_config(*args))
        if row and row["value"]:
            assert not core.broker_proxy_config(*args)[1]


def test_cache_only_retains_policy_fields():
    cache = dict.fromkeys(range(256))
    job = {"kind": "download", "owner": 4, "download": {"urls": ["hidden"]}}
    saved = core.media_cache_policy(cache, 256, job)
    assert len(cache) == 256 and 0 not in cache and cache[256] is saved
    assert "urls" not in saved["download"]
