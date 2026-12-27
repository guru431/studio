import ssl

import httpx
import pytest

from studio_native import core, reference


pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    expected = getattr(reference, name)(*args)
    result = getattr(core, name)(*args)
    assert result == expected, name
    return result


def test_link_fields_and_ids():
    ports = {"http": 80, "https": 443}
    for url in ("https://example.test/a///?x=y", "http://a:b@[::1]:8000/c/", "https://пример.test/%D1%8F"):
        parsed = httpx.URL(url)
        same("owui_base", parsed, ports)
        same("owui_host", parsed, ports)
    assert same("owui_base", httpx.URL("file:///example"), ports) is None
    for value in (None, "", "...", "All", "abc", "١", "a" * 129, "x\n", "a-b:c_d.1"):
        for path, upload in ((False, False), (True, False), (True, True)):
            same("owui_id_valid", value, path, upload)
    same("owui_label", "\nтест \u001c \t  2␠  ")
    same("owui_fingerprint", "0e ́?!12:ABC-DF:ю")
    error = ValueError()
    error.__cause__ = ssl.SSLCertVerificationError()
    assert same("owui_cert_error", error, ssl.SSLCertVerificationError)
    error.__cause__ = error
    assert not same("owui_cert_error", error, ssl.SSLCertVerificationError)
    error.__cause__ = None


def test_login_session_and_response_views():
    for version in (None, "0.12.2", "0.13", "1.0", "long" * 14):
        for supported in (True, False, 1):
            same("owui_server", 200, {"version": version, "features": {"auth_sessions": supported}}, (0, 13))
    data = {"token": "", "id": "sample"}
    for step in (None, "pending", "recover", "enroll", "verify", []):
        same("owui_signin", 200, data | {"next_step": step})
    assert "token" not in same("owui_identity", data)
    for new in (False, True):
        for response in (data, {**data, "refresh_token": ""}, {**data, "refresh_token": "", "session_id": "id"}):
            same("owui_session_valid", 200, response, new)
    for lang in ("en-US", None):
        same("owui_model_list", [{"id": "model"}], None, lang, [])
    same("owui_file_card", "id", "файл", False, True)


def test_open_webui_state_changes():
    def run(api):
        history = {7: [0., 1.]}
        assert api.owui_attempt(history, 7, 5., 5., 2)
        assert not api.owui_attempt(history, 7, 5., 5., 2)
        chats = {"a": {"id": "a"}}
        assert api.owui_merge_chats(chats, [{"id": "a", "n": -1}, {"id": "b"}, {"id": "b", "n": 2}])
        assert not api.owui_merge_chats(chats, [{"id": "b"}])
        turns, started, inactive = {"m": "", "n": "other"}, {"m": 10., "n": 8.}, {"chat": 10.}
        assert api.owui_rekey(turns, started, inactive, "m", "chat")
        assert not api.owui_rekey(turns, started, inactive, "n", "new")
        assert api.owui_pending_ids(turns, "new") == {"n"}
        waiting = {(1, "other"): (1, 0.)}
        for kind, chat in (("pending", "new"), ("pending", "new"), ("done", "other")):
            api.owui_waiting(waiting, {"type": kind, "chat_id": chat}, 1, 2, 20.)
        return history, chats, turns, inactive, waiting
    assert run(reference) == run(core)
    for state in ("up", "down", "unsupported", "connecting", "relogin"):
        same("owui_link_update", state, "down")
    for join in (True, False):
        same("owui_wire_token", 'вид "проба"', join)
    same("owui_wire_refusal", "001", "unsupported")
