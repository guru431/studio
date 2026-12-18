"""User-facing contracts for local spreadsheet analysis and indexed workbooks."""
from io import BytesIO

from openpyxl import load_workbook

from conftest import make_user, signin
from test_knowledge import base, upload
from test_studio_tools import run, signin_as
import office_tools


def test_csv_and_json_analysis(studio):
    signin_as(studio)
    csv = ("costs.csv", "Team;Area;Cost\nRed;A;1,5\nRed;A;3\nBlue;Z;9\nRed;A;\nBlue;B;100".encode())
    report = run(studio, "inspect", csv).json()
    assert report["stats"][2]["missing"] == 1
    assert report["stats"][2]["max"] == "100"
    opts = dict(group=["Team", "Area"], metric="Cost", agg="median", chart="line", sort="Cost",
                filters=[{"column": 3, "op": "number_lte", "value": "10"}])
    preview = run(studio, "report", csv, **opts, preview=True).json()
    assert preview["preview"] == [["Blue", "Z", "9"], ["Red", "A", "2.25"]]
    book = load_workbook(BytesIO(run(studio, "report", csv, **opts).content))
    assert list(book.active.values)[2] == ("Red", "A", 2.25)
    assert book.active._charts[0].__class__.__name__ == "LineChart"
    assert len(book.worksheets) == 2
    data = b'[{"Name":"=B2","Count":1},{"Name":"x","Other":"ok"}]'
    made = run(studio, "table", ("input.txt", data), sheet="Data")
    tab = load_workbook(BytesIO(made.content))["Data"]
    assert tab["A2"].data_type == "s" and tab["C3"].value == "ok" and tab["B2"].value == 1
    assert run(studio, "report", csv, group="Area", filters=[{"column": 4, "op": "eq", "value": "x"}]).status_code == 422


def test_kb_excel_uses_masked_source_rows(studio):
    signin_as(studio)
    kb = base(studio)
    book = office_tools.spreadsheet([["Schedule"], ["Name", "Password", "May", "June", "Start"],
                                     [], ["Ira", "secret-value", "+", "✓", "2026-03-03"],
                                     ["Igor", "another-value", "", "+", "2025-03-03"]])
    doc = studio.c.post(f"/api/knowledge/{kb}/documents", content=book, headers={"x-studio-name": "team.xlsx"}).json()["id"]
    path = f"/api/knowledge/documents/{doc}/excel"
    opts = {"header_row": 2, "sheet": 1}
    schema = studio.c.post(path, json={**opts, "schema_only": True}).json()
    assert schema["columns"][:2] == ["Name", "Password"] and schema["sheets"] == ["Sheet"]
    result = studio.c.post(path, json={**opts, "filters": [
        {"column": 1, "op": "contains", "value": "i"},
        {"column": 5, "op": "date_from", "value": "2026-01-01"}]})
    assert "secret-value" not in result.text
    assert result.json()["total"] == 1 and result.json()["rows"][0]["number"] == 4
    result = studio.c.post(path, json={**opts, "checks_columns": "C:D"}).json()
    assert [r["checks"] for r in result["rows"]] == [2, 1]
    make_user(studio, "outside")
    signin(studio, "outside")
    assert studio.c.post(path, json=opts).status_code == 404


def test_mentions_and_overdue_exports_use_visible_filtered_records(studio, monkeypatch):
    import chat_exports
    import documents

    signin_as(studio)
    kb = base(studio)
    upload(studio, kb, "protocol-2026-01-02.txt",
           "Проект Север\nСрок 03.01.2026 Петров <b>проверка</b>\nСрок 05.01.2027 Иванов\nПароль: sample-value")
    path = "/api/knowledge/records"
    query = {"mode": "mentions", "query": "срок", "kind": "txt", "limit": 1}
    page = studio.c.post(path, json={**query, "offset": 1}).json()
    assert page["total"] == 2 and page["items"][0]["location"] == "3"
    assert studio.c.post(path, json={**query, "start": "2026-01-03"}).json()["total"] == 0
    query = {"mode": "deadlines", "status": "overdue", "subject": "Север", "who": "Петр"}
    row, = studio.c.post(path, json=query).json()["items"]
    table = studio.c.post(path, json={**query, "export": "xlsx"}).content
    text = documents.extract("deadlines.xlsx", table)
    assert "Петров" in text and "Иванов" not in text and "sample-value" not in text
    def render(html):
        assert "&lt;b&gt;" in html and "sample-value" not in html and "Петров" in html
        chat_exports._printable(html)
        return b"%PDF-"
    monkeypatch.setattr(chat_exports, "render_pdf", render)
    assert studio.c.post(path, json={**query, "export": "pdf"}).content == b"%PDF-"
    assert studio.c.put(f"/api/knowledge/documents/{row['id']}/deadline",
                        json={"key": row["key"], "done": True}).status_code == 200
    assert studio.c.post(path, json=query).json()["total"] == 0
