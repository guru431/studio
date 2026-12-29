"""Контракты подключений и профилей."""
from types import SimpleNamespace

from studio_native import core


def test_connection_card_and_section_order(golden):
    order = ("chat", "video", "translate")
    conn = SimpleNamespace(id=1, name="Модели", kind="openai", base_url="https://example.org",
                           sections=frozenset({"translate", "chat", "unknown"}), proxied=True,
                           cleaner=False, s06=False, via_cleaner=True, routed=True)
    accepts = ["chat", "translate"]
    card = golden(core.connection_view, conn, "", order, accepts, False, "", track=True)
    assert card["base_url"] == card["token_hint"] == ""
    assert card["sections"] == accepts
    assert golden(core.connection_sections, ["translate", "chat", "chat"], set(accepts), order, track=True) == accepts
    golden(core.connection_sections, ["video"], set(accepts), order)
    options = dict(chat={"я": dict(local=True, transcript=True, label="A")}, video={})
    assert golden(core.moved_options, options, track=True) == dict(chat={"я": dict(label="A")}, video={})
    assert "local" in options["chat"]["я"]


def test_gateway_metadata_first_eligible_match_and_limit(golden):
    def row(value):
        return dict(model_group="a", custom_metadata=dict(generation_parameters=value))

    def catalogue(value):
        if isinstance(value, list):
            raise RecursionError
        return {"temperature": value["t"]}

    good = row('{"t": 0.1}')
    rows = [None, dict(model_group="a"), dict(good, model_group="b"), row(3), row(" " * 4097), good]
    assert golden(core.gateway_parameters, rows, "a", catalogue, track=True) == {"temperature": 0.1}
    for data in (None, {}, [row("{"), good], [row("[]"), good], [row(" " * 4096), good]):
        assert golden(core.gateway_parameters, data, "a", catalogue, track=True) == {}


def test_profile_limits_serialization_and_model_overrides(golden):
    for names in ([""], ["abc"], ["a", "b", "c"], ["x\x00"], ["\ud800"]):
        golden(core.profile_models, dict.fromkeys(names), 2, 2)
    golden(core.profile_models, {"😀я": {}, "б": {}}, 2, 2, track=True)
    data = dict(system_text=" \x1c", params={}, suggestions=[], model_params={"пусто": {}})
    assert golden(core.profile_values, data, track=True) is None
    data.update(system_text="  Текст  ", params={"max_images": 1, "temperature": 1},
                suggestions=[dict(title="😀", text="Текст")])
    data["model_params"]["я"] = {"temperature": 0}
    row = dict(zip(data, golden(core.profile_values, data, track=True), strict=True))
    assert row["system_text"] == "Текст" and row["model_params"] == '{"я": {"temperature": 0}}'
    for source in (None, row):
        golden(core.profile_view, source, "openai", track=True)
        for model in (None, "я", "другая"):
            result = golden(core.saved_params, source, model, track=True)
            if source:
                assert result == {"max_images": 1, "temperature": int(model != "я")}
    for provider in ("openai", "openrouter"):
        golden(core.effort_params, provider, "high", track=True)
