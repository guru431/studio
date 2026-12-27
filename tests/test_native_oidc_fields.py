import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    result = getattr(core, name)(*args)
    assert result == getattr(reference, name)(*args), (name, args)
    return result


def test_oidc_rejects_repeated_parameters_and_checks_redirect_before_state():
    redirect = "https://example.org/cb"
    request = dict(client_id="app", redirect_uri=redirect, state="s"*16, response_type="code", scope="openid",
                   nonce="n"*128, code_challenge="a"*43, code_challenge_method="S256", prompt="none",
                   response_mode="query")
    pairs = list(request.items())
    assert same("oidc_request", pairs, "app", redirect) == (request["state"], None)
    for k in request:
        same("oidc_request", pairs + [(k, request[k])], "app", redirect)
        same("oidc_request", [(a, b) for a, b in pairs if a != k], "app", redirect)
    for nonce in ("", "b"*15, "a"*129, "а"*43, "x"*16+"\n"):
        same("oidc_request", list((request | {"nonce": nonce}).items()), "app", redirect)
    same("oidc_metadata", "https://example.org")


def test_oidc_grant_and_ticket_formats():
    redirect = "https://example.org/cb"
    token = "z"*43
    grant = dict(grant_type=["authorization_code"], redirect_uri=[redirect],
                 code=[token], code_verifier=["-_.~"*32])
    assert same("oidc_grant", grant, "app", redirect) is None
    for key in (*grant, "client_secret", "client_id"):
        for values in (["bad"], [token, token], []):
            same("oidc_grant", grant | {key: values}, "app", redirect)
    for value in (token, token[:-1], token+"\n", token+"x", "~"*43):
        for headers in ([], ["Bearer "+value], ["bEarer "+value], ["Bearer "+value]*2):
            same("oidc_bearer", headers)
        for payload in ({}, [], None, {"token": 4}, {"token": "sw1_"+value}, {"token": "sm1_"+value}):
            same("oidc_ticket", payload, "sw1_")
    for value in (None, token):
        same("oidc_profile", dict(subject="sub", login="name"), value)
