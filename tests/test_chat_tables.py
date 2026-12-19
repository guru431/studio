import json
from types import SimpleNamespace

import pytest

import chat_tables
import state
from conftest import add_gateway
from test_chat import attach, new_chat, sse, turn
from test_chat_web import call


def test_model_can_verify_subtotals_on_the_uploaded_source(studio):
    add_gateway(studio)
    cid = new_chat(studio)
    rows = "site,status,qty\nN,ok,15\nS,ok,13\nW,ok,13\nN,return,3\nS,draft,70\nW,return,1\nN,ok,2"
    aid = attach(studio, "source.csv", rows.encode())["id"]
    calls = [
        call("sum_table", filename="source.csv", column="qty", group_by=["site"], where={"status": status})
        for status in ("ok", "return")
    ]
    calls.append(call("sum_table", filename="source.csv", column="qty", group_by=["site"],
                      where={"status": "ok"}, subtract={"status": "return"}))
    studio.gw.chat_script = [{"tool_calls": calls}, ["done"]]
    assert (
        sse(turn(studio, cid, "Check the approved rows and returns.", attachment_ids=[aid]))[-1][0] == "done"
    )
    assert any(t["function"]["name"] == "sum_table" for t in studio.gw.chat_requests[0]["tools"])
    accepted, returned, net = [
        json.loads(m["content"]) for m in studio.gw.chat_requests[-1]["messages"] if m["role"] == "tool"
    ]
    assert accepted["matched_rows"] == 4 and {"key": ["S"], "sum": "13"} in accepted["groups"]
    assert int(accepted["total"]) - int(returned["total"]) + 5 == 44
    assert net["groups"] == [{"key": ["N"], "sum": "14"}, {"key": ["S"], "sum": "13"},
                             {"key": ["W"], "sum": "12"}]
    assert net["total"] == "39" and net["matched_rows"] == 6

    uid = state.DB.execute("SELECT user_id FROM chats WHERE id=?", (cid,)).fetchone()[0]
    task = SimpleNamespace(user_id=uid, chat_id=cid, messages=[{"role": "user", "content": "unrelated text"}])
    assert not chat_tables.sources(task)
    task.messages[0]["content"] = f'<document name="source.csv">\n{rows}\n</document>'
    assert chat_tables.sources(task) == {"source.csv": rows}
    task.chat_id = new_chat(studio)
    assert not chat_tables.sources(task)
    task.chat_id, task.protected = cid, True
    assert not chat_tables.sources(task)


@pytest.mark.parametrize(("argument", "expected_keys"), [
    ("site", [["S"]]), ("['site', 'status']", [["S", "ok"]]),
])
def test_model_grouping_sent_as_a_string_uses_the_declared_columns(studio, argument, expected_keys):
    add_gateway(studio)
    cid = new_chat(studio)
    rows = b"site,status,qty\nS,ok,13\nS,draft,70"
    aid = attach(studio, "source.csv", rows)["id"]
    studio.gw.chat_script = [{"tool_calls": [
        call("sum_table", filename="source.csv", column="qty", group_by=argument, where={"status": "ok"})
    ]}, ["done"]]
    assert sse(turn(studio, cid, "Check the subtotals by status.", attachment_ids=[aid]))[-1][0] == "done"
    result = next(m["content"] for m in studio.gw.chat_requests[-1]["messages"] if m["role"] == "tool")
    parsed = json.loads(result)
    assert [group["key"] for group in parsed["groups"]] == expected_keys
    assert parsed["total"] == "13" and parsed["matched_rows"] == 1


def test_table_sums_are_decimal_and_reject_bad_source_values():
    data = "site\tvalue\nA\t0.10\nA\t0.20\nB\tunknown"
    assert chat_tables.subtotal(data, "\t", "value", [], {"site": "A"})["total"] == "0.30"
    assert chat_tables.subtotal(data, "\t", "value", [], {"site": "C"})["matched_rows"] == 0
    with pytest.raises(ValueError):
        chat_tables.subtotal(data, "\t", "value", [], {})
    with pytest.raises(ValueError):
        chat_tables.subtotal("value,value\n1,2", ",", "value", [], {})
    with pytest.raises(ValueError):
        chat_tables.subtotal(data, "\t", "value", [], {"site": "A"}, {"site": "A"})


def test_confirmed_corrections_move_one_row_and_check_each_group(studio):
    add_gateway(studio)
    body = dict(key="id", column="n", group="group", where={"state": "ok"},
                source="id,group,n,state\n1,A,6,ok\n2,B,11,ok\n3,A,9,hold\n4,B,13,void",
                corrections='{"id":1,"group":"B"}\n{"id":2,"n":9}\n{"id":3,"n":4,"state":"ok"}',
                model='{"A":6,"B":13}')
    result = studio.c.post("/api/chats/check-table", json=body).json()
    assert result["before"]["total"] == "17"
    assert result["after"] == {"groups": {"A": "4", "B": "15"}, "total": "19", "matched_rows": 3, "total_rows": 4}
    assert result["selection"] == {"added": ["3"], "removed": []}
    assert result["difference"] == {"A": "-2", "B": "2"}
    invalid = studio.c.post("/api/chats/check-table", json=body | {"model": '{"A":"six"}'})
    assert invalid.status_code == 422 and "числовые суммы" in invalid.json()["detail"]["message"]
    body["corrections"] += '\n{"id":1,"n":5}\n{"id":5,"n":0}'
    refused = studio.c.post("/api/chats/check-table", json=body).json()
    assert refused["unmatched"] == ["5"] and refused["duplicates"] == ["1"] and "after" not in refused
