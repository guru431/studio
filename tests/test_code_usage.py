"""Контракт лимитов: владелец, PIN, совместимость и ограниченный ответ без лишних данных моста."""

import copy

import pytest

from conftest import make_user, signin
from test_code import setup, url
from test_codex import CATALOG

USAGE = {"engine": "codex", "available": True, "source": "Codex app-server", "checked_at": 1000,
         "cache_ttl": 60, "plan": "pro", "windows": [
             {"id": "five_hour", "label": "5 часов", "available": True, "used_percent": 20,
              "remaining_percent": 80, "window_minutes": 300, "resets_at": 2000},
             {"id": "monthly", "label": "Месяц", "available": False, "used_percent": None,
              "remaining_percent": None, "window_minutes": None, "resets_at": None}],
         "statistics": {"available": True, "source": "Аккаунт Codex", "summary": {"lifetime_tokens": 123},
                        "daily": [{"date": "2026-10-30", "tokens": 10}]}}

RESET_KEY = "8ae96ff3-3425-4f4c-8772-b6fd61502868"


@pytest.mark.parametrize("engine,capability", [("codex", "usage_reset"), ("claude", "claude_usage_reset")])
def test_reset_requires_owner_pin_csrf_and_capability(studio, engine, capability):
    aid, machine, link = prepare(studio, opened=False)
    if engine == "claude":
        link.hello.pop("codex")
    link.hello[capability] = True
    machine._op_usage_reset = lambda req, events: {"outcome": "reset", "private": "secret"}
    endpoint = url(aid, "usage/reset")
    body = {"idempotency_key": RESET_KEY}
    if engine == "claude":
        body["engine"] = engine
    assert studio.c.post(endpoint, json=body, headers={"x-studio-csrf": "invalid"}).status_code == 403
    assert studio.c.post(endpoint, json=body).json()["detail"]["code"] == "closed"
    assert studio.c.post(url(aid, "open"), json={"pin": None}).status_code == 204
    before = len(machine.requests)
    assert studio.c.post(endpoint, json={"idempotency_key": ""}).status_code == 422
    link.hello[capability] = False
    assert studio.c.post(endpoint, json=body).status_code == 409
    assert len(machine.requests) == before
    link.hello[capability] = True
    for _ in range(2):
        response = studio.c.post(endpoint, json=body)
        assert response.status_code == 200 and response.json() == {"outcome": "reset"}
        assert machine.requests[-1]["idempotency_key"] == RESET_KEY
        assert machine.requests[-1]["engine"] == engine
    make_user(studio, "friend")
    signin(studio, "friend")
    before = len(machine.requests)
    assert studio.c.post(endpoint, json=body).status_code == 404
    assert len(machine.requests) == before


@pytest.mark.parametrize("outcome", ["alreadyRedeemed", "nothingToReset", "noCredit", "unexpected"])
def test_reset_validates_provider_outcomes(studio, outcome):
    aid, machine, link = prepare(studio)
    link.hello["usage_reset"] = True
    machine._op_usage_reset = lambda req, events: {"outcome": outcome}
    response = studio.c.post(url(aid, "usage/reset"), json={"idempotency_key": RESET_KEY})
    assert response.status_code == (502 if outcome == "unexpected" else 200)


def prepare(studio, *, opened=True):
    aid, machine, link = setup(studio, opened=opened)
    link.hello.update(subscription_usage=True, codex=CATALOG)
    machine._op_usage = lambda req, events: copy.deepcopy(USAGE)
    return aid, machine, link


def test_usage_requires_own_agent_and_pin_session(studio):
    aid, machine, _ = prepare(studio, opened=False)
    r = studio.c.get(url(aid, "usage") + "?engine=codex")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "closed"
    make_user(studio, "friend")
    signin(studio, "friend")
    before = len(machine.requests)
    assert studio.c.get(url(aid, "usage") + "?engine=codex").status_code == 404
    assert len(machine.requests) == before


def test_antigravity_quota_requires_a_capable_bridge_and_owner_pin(studio):
    aid, machine, link = prepare(studio, opened=False)
    link.hello["antigravity"] = CATALOG
    machine._op_usage = lambda req, events: {**copy.deepcopy(USAGE), "engine": "antigravity"}
    endpoint = url(aid, "usage") + "?engine=antigravity"
    assert studio.c.get(endpoint).json()["detail"]["code"] == "unsupported"
    link.hello["antigravity_usage"] = True
    assert studio.c.get(endpoint).json()["detail"]["code"] == "closed"
    assert studio.c.post(url(aid, "open"), json={"pin": None}).status_code == 204
    response = studio.c.get(endpoint)
    assert response.status_code == 200 and response.json()["engine"] == "antigravity"
    assert machine.requests[-1]["engine"] == "antigravity"
    make_user(studio, "friend")
    signin(studio, "friend")
    assert studio.c.get(endpoint).status_code == 404


def test_usage_forwards_engine_refresh_and_preserves_unknown_monthly(studio):
    aid, machine, _ = prepare(studio)
    r = studio.c.get(url(aid, "usage") + "?engine=codex&refresh=true")
    assert r.status_code == 200
    data = r.json()
    assert data["windows"][0]["remaining_percent"] == 80
    assert data["windows"][1]["remaining_percent"] is None
    assert data["statistics"]["summary"] == {"lifetime_tokens": 123}
    assert machine.requests[-1]["engine"] == "codex" and machine.requests[-1]["refresh"] is True
    assert data["links"][0]["url"].startswith("https://chatgpt.com/")


@pytest.mark.parametrize("modern", [True, False])
def test_opencode_usage_forwards_selected_model_only_to_capable_bridge(studio, modern):
    aid, machine, link = prepare(studio)
    link.hello.update(opencode=CATALOG, opencode_usage=modern)
    machine._op_usage = lambda req, events: {**copy.deepcopy(USAGE), "engine": "opencode"}
    response = studio.c.get(url(aid, "usage") + "?engine=opencode&model=gateway%2Freview-full")
    assert response.status_code == 200
    assert machine.requests[-1].get("model") == ("gateway/review-full" if modern else None)
    assert response.json().get("model_ignored", False) is not modern
    assert studio.c.get(url(aid, "usage") + "?engine=opencode&model=bad%20model").status_code == 422


@pytest.mark.parametrize("count", [0, 2, None])
def test_usage_preserves_codex_available_reset_count(studio, count):
    aid, machine, _ = prepare(studio)
    data = copy.deepcopy(USAGE)
    data["statistics"]["summary"]["available_resets"] = count
    machine._op_usage = lambda req, events: data
    response = studio.c.get(url(aid, "usage") + "?engine=codex")
    assert response.status_code == 200
    assert response.json()["statistics"]["summary"]["available_resets"] == count


@pytest.mark.parametrize("count", [-1, 1.5, True, "2"])
def test_usage_rejects_invalid_reset_count(studio, count):
    aid, machine, _ = prepare(studio)
    data = copy.deepcopy(USAGE)
    data["statistics"]["summary"]["available_resets"] = count
    machine._op_usage = lambda req, events: data
    assert studio.c.get(url(aid, "usage") + "?engine=codex").status_code == 502


def test_usage_preserves_reset_expiry_and_discards_private_credit_fields(studio):
    aid, machine, _ = prepare(studio)
    data = copy.deepcopy(USAGE)
    data["statistics"]["reset_credits"] = [{"expires_at": 2000, "id": "private-id"}, {"expires_at": None}]
    machine._op_usage = lambda req, events: data
    response = studio.c.get(url(aid, "usage") + "?engine=codex")
    assert response.status_code == 200
    assert response.json()["statistics"]["reset_credits"] == [{"expires_at": 2000}, {"expires_at": None}]
    assert "private-id" not in response.text


def test_claude_usage_exposes_only_public_grant_details(studio):
    aid, machine, _ = prepare(studio)
    grant = {"kind": "fable", "count": 2, "expires_at": 2000, "reset_key": RESET_KEY}
    machine._op_usage = lambda req, events: {**copy.deepcopy(USAGE), "engine": "claude",
        "claude_resets": [{**grant, "id": "private-id", "label": "private-label"}]}
    response = studio.c.get(url(aid, "usage") + "?engine=claude")
    assert response.status_code == 200
    assert response.json()["claude_resets"] == [grant]
    assert response.json()["links"][0]["url"] == "https://claude.ai/settings/usage"


@pytest.mark.parametrize("details", [[{"expires_at": -1}], [{"expires_at": True}],
    [{"expires_at": 253402300800}], [{"expires_at": 0}] * 101])
def test_usage_rejects_invalid_reset_expiry_or_oversized_details(studio, details):
    aid, machine, _ = prepare(studio)
    data = copy.deepcopy(USAGE)
    data["statistics"]["reset_credits"] = details
    machine._op_usage = lambda req, events: data
    assert studio.c.get(url(aid, "usage") + "?engine=codex").status_code == 502


def test_usage_old_bridge_and_invalid_engine_are_rejected_before_request(studio):
    aid, machine, link = prepare(studio)
    before = len(machine.requests)
    assert studio.c.get(url(aid, "usage") + "?engine=other").status_code == 422
    assert studio.c.get(url(aid, "usage") + "?refresh=bad").status_code == 422
    link.hello.pop("subscription_usage")
    assert studio.c.get(url(aid, "usage")).status_code == 409
    assert len(machine.requests) == before


@pytest.mark.parametrize("broken", [False, True])
def test_usage_discards_unexpected_fields_and_rejects_invalid_values(studio, broken):
    aid, machine, _ = prepare(studio)
    data = copy.deepcopy(USAGE)
    data.update(accessToken="secret", links=[{"url": "https://evil.test"}])
    data["statistics"]["summary"]["private"] = "secret"
    if broken:
        data["windows"][0]["used_percent"] = -1
    machine._op_usage = lambda req, events: data
    r = studio.c.get(url(aid, "usage") + "?engine=codex")
    assert r.status_code == (502 if broken else 200)
    assert "secret" not in r.text and "evil.test" not in r.text
