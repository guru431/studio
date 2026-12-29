"""Сверка области параметров, результатов проб и видимости ошибок подключения."""
from contextlib import closing
from types import SimpleNamespace

import pytest

import capabilities
import checks
import connections
import db
import profiles
import upstream
from studio_native import core


def test_profile_reads_only_the_requested_data_and_removes_empty_profiles(golden):
    def run(module):
        with closing(db.connect(":memory:")) as conn:
            conn.execute("CREATE TABLE connection_profiles(connection_id INTEGER PRIMARY KEY, system_text TEXT,"
                         " params TEXT, suggestions TEXT, model_params TEXT, updated REAL)")
            provider = SimpleNamespace(id=1, cleaner=False)
            body = profiles.ProfileIn(system_text="  example  ", params={"max_tokens": 18, "top_k": 2},
                                      model_params={"fast": {"max_tokens": 25}},
                                      suggestions=[{"title": "Run", "text": "Demo"}])

            def save(body):
                return module.provider_profile_document(conn, provider, body, lambda: 10, lambda _: "openai")

            saved = save(body)
            assert module.provider_profile_field(conn, provider, "exists")
            assert module.provider_profile_field(conn, provider, "system_text") == "example"
            assert module.provider_profile_field(conn, provider, "suggestions") == saved["suggestions"]
            assert module.provider_profile_options(conn, provider, "fast", lambda _: "openai") == {
                "max_completion_tokens": 25}
            provider.cleaner = True
            assert not module.provider_profile_field(conn, provider, "exists")
            assert module.provider_profile_field(conn, provider, "system_text") == ""
            assert not module.provider_profile_options(conn, provider, "fast", None)
            provider.cleaner = False
            empty = save(profiles.ProfileIn())
            assert not conn.execute("SELECT 1 FROM connection_profiles").fetchall()
            return saved, empty

    golden.check("run", run(core))


def test_refusals_do_not_read_private_error_bodies():
    class Hidden:
        @property
        def content(self):
            pytest.fail("Запрещённое тело прочитано")

    response = Hidden()
    response.status_code = 401
    result = core.provider_key_state(response, checks.KEY_WORDS, 300, None)
    assert result["state"] == "refused"
    provider = SimpleNamespace(shared=False, user_id=1, name="demo")
    assert "401" in core.gateway_response_words(response, provider, upstream.KEY_PLACE, upstream.DEPLOYMENT_DOWN)
    response.status_code = 400
    provider.shared = True
    assert "400" in core.gateway_response_words(response, provider, upstream.KEY_PLACE, upstream.DEPLOYMENT_DOWN)


def test_browser_metadata_and_probe_only_update_keep_distinct_sources(golden):
    def run(module):
        provider = SimpleNamespace(model_options={})
        rules = capabilities.ID_MAX, connections.CONTEXT_FIELDS, capabilities.NAME_RULES, 10
        hooks = (lambda: 23), (lambda _: "compatible"), (lambda conn, slot, ids: {"chat": ids})
        body = checks.PassportIn(models=[{"id": "gpt-4o", "context_length": 9000}])
        first, found, result = module.provider_browser_report(provider, body, None, {}, rules, hooks)
        assert first["checked"] == 23 and found["chat"] == ["gpt-4o"] and result == "модели"
        probes = {"gpt-4o": {"at": 24, "ok": True, "source": "browser"}}
        updated, found, result = module.provider_browser_report(provider, checks.PassportIn(), first, probes, rules, hooks)
        assert first["probes"] == {} and updated["probes"] == probes and not found and result == "пробный-ответ"
        return first, updated

    golden.check("run", run(core))


def test_only_lost_cleaner_context_is_dropped_by_a_probe():
    forgotten = []
    cleaner = SimpleNamespace(refusal=lambda _: ("chat", "lost"), words=lambda _: "expired",
                              forget=lambda *args: forgotten.append(args))
    provider = SimpleNamespace(id=17, routed=True)
    args = provider, {}, 30, 5, (cleaner, None, None)
    result = core.provider_probe_answer(SimpleNamespace(status_code=404), *args)
    assert result == {"ok": False, "ms": 30, "words": "expir"}
    assert core.provider_probe_answer(SimpleNamespace(status_code=200), *args)["ok"]
    assert forgotten == [(provider, "probe", "17")]
