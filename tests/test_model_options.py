import json
from contextlib import closing

import httpx

import db
import state
from conftest import add_gateway, make_user, signin
from fakes import GATEWAY_URL, TOKEN


def new_connection(client, *, native=False, local=False):
    return client.post("/api/connections", json={
        "name": "Custom endpoint", "kind": "openai", "base_url": GATEWAY_URL if native else GATEWAY_URL + "/v1",
        "token": TOKEN, "s06": native, "local_models": local, "sections": ["chat"],
    })


def test_model_editor_controls_display_name_and_wire_id(studio):
    make_user(studio, "owner", is_admin=True)
    signin(studio, "owner")
    response = new_connection(studio.c, native=True)
    assert response.status_code == 201
    cid = response.json()["id"]
    route = f"/api/sections/chat/links/{cid}"
    catalog = ["custom/new-release", "custom/another-name"]
    async def list_models(_request):
        return httpx.Response(200, json={"data": [{"id": name} for name in catalog]})

    studio.gw.on["/v1/models"] = list_models
    assert studio.c.get(route + "/found").json() == {"items": catalog}
    response = studio.c.put(route + "/model-options", json={
        "model": "workspace-default",
        "options": {"api_id": catalog[0], "label": "Workspace model", "local": True, "capabilities": ["vision"]},
    })
    assert response.status_code == 200 and response.json()["links"][0]["models"] == []
    assert studio.c.get(route + "/found").json()["items"] == ["workspace-default", catalog[1]]
    response = studio.c.put(route, json={"models": ["workspace-default"]})
    assert response.status_code == 200
    link = response.json()["links"][0]
    assert link["model_labels"] == {"workspace-default": "Workspace model"}
    assert link["capabilities"] == {"workspace-default": ["vision"]}
    chat_id = studio.c.post("/api/chats", json={}).json()["id"]
    assert studio.c.post(f"/api/chats/{chat_id}/turns", json={"text": "hello"}).status_code == 200
    assert studio.gw.chat_requests[-1]["model"] == catalog[0]


def test_locality_and_transcript_trust_require_admin(studio):
    uid = make_user(studio, "member")
    signin(studio, "member")
    assert new_connection(studio.c, native=True, local=True).status_code == 403
    cid = new_connection(studio.c, native=True).json()["id"]
    route = f"/api/sections/chat/links/{cid}"
    for field in ("local", "transcript"):
        response = studio.c.put(route + "/model-options", json={"model": "alias", "options": {field: True}})
        assert response.status_code == 403
    state.DB.execute("UPDATE connections SET model_options=? WHERE id=? AND user_id=?",
                     (json.dumps({"chat": {"alias": {"local": True}}}), cid, uid))
    response = studio.c.put(route + "/model-options", json={
        "model": "alias", "options": {"local": True, "api_id": "untrusted"},
    })
    assert response.status_code == 403


def test_remapping_a_chat_alias_requires_fresh_transcript_consent(studio, fake_audio):
    from test_chat import done_transcript, from_transcript, turn

    add_gateway(studio)
    transcript = done_transcript(studio)
    cid = new_connection(studio.c).json()["id"]
    route = f"/api/sections/chat/links/{cid}"
    assert studio.c.put(route, json={"models": ["team-chat"]}).status_code == 200
    chat_id = studio.c.post("/api/chats", json={"connection_id": cid, "model": "team-chat"}).json()["id"]
    attachment = from_transcript(studio, transcript).json()
    assert turn(studio, chat_id, attachment_ids=[attachment["id"]], external_ok=True).status_code == 200
    assert studio.gw.chat_requests[-1]["model"] == "team-chat"
    assert studio.c.put(route + "/model-options", json={
        "model": "team-chat", "options": {"api_id": "another-recipient"},
    }).status_code == 200
    refused = turn(studio, chat_id, "continue")
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "external"
    assert turn(studio, chat_id, "continue", external_ok=True).status_code == 200
    assert studio.gw.chat_requests[-1]["model"] == "another-recipient"


def test_schema_upgrade_preserves_selections_and_moves_old_routes_into_data(env):
    with closing(db.connect(env.db_path)) as connection:
        connection.executescript(db.SCHEMA.removesuffix(
            db.MODEL_OPTIONS_93 + db.MCP_SECTION_MODELS_94 + db.MCP_MANUAL_95 + db.CHAT_PROJECT_PINS_95
            + db.THINKING_DEFAULT_96 + db.ARTIFACT_NAMES_96 + db.ROUTE_AND_FILE_VERSION_97)
            + "PRAGMA user_version=92;")
        connection.execute("INSERT INTO connections(id,name,kind,base_url,token_enc,sections,created,s06,server_only)"
                           " VALUES(1,'Existing API','openai',?,x'1234','[\"chat\"]',0,1,1)", (GATEWAY_URL,))
        connection.execute("INSERT INTO section_links(user_id,section,connection_id,models,created)"
                           " VALUES(NULL,'chat',1,?,0)", ('["qwen-27b"]',))
        db.migrate(connection)
        assert connection.execute("PRAGMA user_version").fetchone()[0] == db.VERSION
        assert connection.execute("SELECT models FROM section_links").fetchone()[0] == '["qwen-27b"]'
        options = json.loads(connection.execute("SELECT model_options FROM connections").fetchone()[0])
        assert options["chat"]["qwen-27b"]["local"] is True
        assert options["ocr"]["ocr-ru"]["capabilities"] == ["ocr"]
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
